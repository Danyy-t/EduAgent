"""PostgreSQL persistence for analytical records and versioned processing metadata."""
from __future__ import annotations

import json
import hashlib
import os
import re
import uuid
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import (
    JSON, Boolean, CheckConstraint, DateTime, Float, ForeignKey, ForeignKeyConstraint,
    Index, Integer, String, Text, UniqueConstraint, create_engine, event, inspect, select, text, func,
)
from sqlalchemy.schema import CreateSchema
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from ..analysis import AnalyticalRecord, MaterialAnalysisResult

SCHEMA_TOKEN = "eduagent_schema"
_SCHEMA_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
SCHEMA_VERSION = 1


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def safe_database_error(exc: BaseException, dsn: str | None = None) -> str:
    """Render exception chains while redacting the original DSN and URL password."""
    fragments=[];current:BaseException|None=exc;seen=set()
    while current is not None and id(current) not in seen:
        seen.add(id(current));fragments.append(f"{type(current).__name__}: {current}")
        current=current.__cause__ or current.__context__
    message=" <- ".join(fragments)
    candidates=[]
    if dsn:
        candidates.append(dsn)
        try:
            parsed=make_url(dsn)
            if parsed.password:candidates.append(parsed.password)
            candidates.append(parsed.render_as_string(hide_password=False))
        except Exception:
            pass
    for secret in sorted(set(candidates),key=len,reverse=True):
        if secret:message=message.replace(secret,"<redacted>")
    return message


class Base(DeclarativeBase):
    pass


class StorageSchemaError(RuntimeError):
    """The configured schema is absent, partial, or incompatible with EduAgent."""


class StorageBusyError(RuntimeError):
    """Another EduAgent writer currently owns the database sync lock."""


class _PostgresAdvisoryLock(AbstractContextManager):
    def __init__(self, connection, key: tuple[int, int]):
        self.connection=connection
        self.key=key
        self.released=False

    def release(self):
        if self.released:
            return
        try:
            unlocked=self.connection.scalar(text("SELECT pg_advisory_unlock(:k1, :k2)"),
                {"k1":self.key[0],"k2":self.key[1]})
            if not unlocked:
                # The session state is unexpected; discard it instead of pooling it.
                self.connection.invalidate()
        except BaseException:
            try:self.connection.invalidate()
            except Exception:pass
            raise
        finally:
            self.released=True
            self.connection.close()

    def __exit__(self, *_exc):
        self.release()
        return False


class _NoopLock(AbstractContextManager):
    def release(self):
        return None

    def __exit__(self, *_exc):
        return False


class SchemaVersionRow(Base):
    __tablename__ = "schema_versions"
    __table_args__ = ({"schema": SCHEMA_TOKEN},)

    component: Mapped[str] = mapped_column(String(80), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MaterialRow(Base):
    """The analytical table mirrors the current 16-field Pydantic record."""

    __tablename__ = "materials"
    __table_args__ = (
        CheckConstraint("moderation_status IN ('pending','approved','rejected','needs_review')",
                        name="ck_material_moderation_status"),
        CheckConstraint("difficulty IN ('basic','intermediate','advanced','unknown')",
                        name="ck_material_difficulty"),
        {"schema": SCHEMA_TOKEN},
    )

    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    annotation: Mapped[str] = mapped_column(Text, nullable=False)
    media_description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    lesson_type: Mapped[str] = mapped_column(String(80), nullable=False)
    key_concepts: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    prerequisites: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    learning_outcomes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    difficulty: Mapped[str] = mapped_column(String(24), nullable=False)
    moderation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    moderation_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    previous_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    next_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    is_generated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ProcessingRunRow(Base):
    __tablename__ = "processing_runs"
    __table_args__ = (
        CheckConstraint("status IN ('running','success','partial','failed','cancelled')",
                        name="ck_processing_run_status"),
        {"schema": SCHEMA_TOKEN},
    )

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)


class SourceIdentityRow(Base):
    __tablename__ = "source_identities"
    __table_args__ = ({"schema": SCHEMA_TOKEN},)

    source_identity_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    current_uri: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    last_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceAliasRow(Base):
    __tablename__ = "source_aliases"
    __table_args__ = ({"schema": SCHEMA_TOKEN},)

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_identity_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA_TOKEN}.source_identities.source_identity_id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    uri: Mapped[str] = mapped_column(Text, nullable=False)
    last_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MaterialIdentityRow(Base):
    __tablename__ = "material_identities"
    __table_args__ = (
        UniqueConstraint("grouping_mode", "group_key", name="uq_material_group_key"),
        {"schema": SCHEMA_TOKEN},
    )

    material_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    grouping_mode: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    group_key: Mapped[str] = mapped_column(String(256), nullable=False)
    source_identity_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MaterialSourceRow(Base):
    __tablename__ = "material_sources"
    __table_args__ = (
        ForeignKeyConstraint(["material_id"], [f"{SCHEMA_TOKEN}.materials.id"], ondelete="CASCADE"),
        {"schema": SCHEMA_TOKEN},
    )

    material_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_identity_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    uri: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MaterialVersionRow(Base):
    __tablename__ = "material_versions"
    __table_args__ = (
        ForeignKeyConstraint(["material_id"], [f"{SCHEMA_TOKEN}.materials.id"], ondelete="CASCADE"),
        UniqueConstraint("material_id", "content_digest", name="uq_material_content_version"),
        {"schema": SCHEMA_TOKEN},
    )

    version_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    material_id: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    analytical_record: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source_fingerprints: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)


class MaterialProcessingRow(Base):
    __tablename__ = "material_processing"
    __table_args__ = (
        ForeignKeyConstraint(["material_id"], [f"{SCHEMA_TOKEN}.materials.id"], ondelete="CASCADE"),
        {"schema": SCHEMA_TOKEN},
    )

    material_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    current_content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    pipeline_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    processing_status: Mapped[str] = mapped_column(String(24), nullable=False)
    source_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    stage_states: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    coverage: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    errors: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    current_policy_digest: Mapped[str | None] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    last_seen_run_id: Mapped[str | None] = mapped_column(
        ForeignKey(f"{SCHEMA_TOKEN}.processing_runs.run_id"), nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MaterialStageRow(Base):
    __tablename__ = "material_stage_runs"
    __table_args__ = (
        CheckConstraint("status IN ('pending','success','partial','failed','stale','skipped')",
                        name="ck_stage_status"),
        Index("ix_stage_material_latest", "material_id", "stage", "created_at"),
        {"schema": SCHEMA_TOKEN},
    )

    stage_run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA_TOKEN}.processing_runs.run_id", ondelete="CASCADE"), nullable=False,
    )
    material_id: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    output_digest: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MethodologyPolicyRow(Base):
    __tablename__ = "methodology_policies"
    __table_args__ = ({"schema": SCHEMA_TOKEN},)

    policy_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    policy_id: Mapped[str] = mapped_column(String(160), nullable=False)
    source_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(80), nullable=False)
    extraction_status: Mapped[str] = mapped_column(String(24), nullable=False)
    approval_eligibility_basis: Mapped[str] = mapped_column(String(40), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ModerationResultRow(Base):
    __tablename__ = "moderation_results"
    __table_args__ = (
        CheckConstraint("decision IN ('approved','rejected','needs_review')", name="ck_moderation_decision"),
        ForeignKeyConstraint(["material_id"], [f"{SCHEMA_TOKEN}.materials.id"], ondelete="CASCADE"),
        {"schema": SCHEMA_TOKEN},
    )

    result_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    material_id: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_digest: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    operation_status: Mapped[str] = mapped_column(String(24), nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    score: Mapped[float | None] = mapped_column(Float)
    score_summary: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    full_result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CriterionEvaluationRow(Base):
    __tablename__ = "criterion_evaluations"
    __table_args__ = (
        ForeignKeyConstraint(["result_id"], [f"{SCHEMA_TOKEN}.moderation_results.result_id"], ondelete="CASCADE"),
        {"schema": SCHEMA_TOKEN},
    )

    result_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    criterion_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    criterion_kind: Mapped[str | None] = mapped_column(String(32))
    mandatory: Mapped[bool | None] = mapped_column(Boolean)
    applicability: Mapped[str] = mapped_column(String(24), nullable=False)
    evaluation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    full_evaluation: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class PostgresRepository:
    """Short-transaction repository; no DB transaction surrounds model inference."""

    def __init__(self, dsn: str, *, schema: str = "eduagent", connect_timeout_seconds: int = 5):
        if not dsn:
            raise ValueError("PostgreSQL DSN is missing")
        if not _SCHEMA_NAME.fullmatch(schema):
            raise ValueError("storage.schema must be a simple SQL identifier")
        try:
            url = make_url(dsn)
        except Exception:
            # Do not echo a malformed DSN: it may contain a password/token.
            raise ValueError("Invalid storage DSN format; the DSN value was not logged") from None
        is_sqlite = url.get_backend_name() == "sqlite"
        self.schema = None if is_sqlite else schema
        connect_args = {"connect_timeout": connect_timeout_seconds} if url.get_backend_name() == "postgresql" else {}
        self.engine: Engine = create_engine(dsn, pool_pre_ping=True, hide_parameters=True,
            connect_args=connect_args)
        if is_sqlite:
            @event.listens_for(self.engine,"connect")
            def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
                cursor=dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()
        self.engine = self.engine.execution_options(
            schema_translate_map={SCHEMA_TOKEN: self.schema}
        )

    @classmethod
    def from_env(cls, config) -> "PostgresRepository":
        dsn = os.environ.get(config.dsn_env, "").strip()
        if not dsn:
            raise ValueError(f"Environment variable {config.dsn_env} is not set")
        return cls(dsn, schema=config.schema_name,connect_timeout_seconds=config.connect_timeout_seconds)

    @property
    def expected_tables(self) -> set[str]:
        return {table.name for table in Base.metadata.tables.values()}

    def _schema_exists(self, connection=None) -> bool:
        if self.schema is None:
            return True
        if connection is None:
            connection=self.engine.connect()
            try:
                return self._schema_exists(connection)
            finally:
                connection.close()
        if self.engine.dialect.name == "postgresql":
            return bool(connection.scalar(text(
                "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = :schema)"),
                {"schema":self.schema}))
        return inspect(connection).has_schema(self.schema)

    def _table_names(self, connection) -> set[str]:
        return set(inspect(connection).get_table_names(schema=self.schema))

    def schema_state(self) -> dict[str, Any]:
        """Read-only schema compatibility check. It never issues DDL or DML."""
        with self.engine.connect() as connection:
            schema_exists=self._schema_exists(connection)
            if not schema_exists:
                return {"state":"missing_schema","schema":self.schema,"missing_tables":sorted(self.expected_tables)}
            tables=self._table_names(connection)
            owned=tables & self.expected_tables
            if not owned:
                if tables:
                    return {"state":"incompatible","schema":self.schema,
                        "reason":"target schema contains unrelated tables","unrelated_tables":sorted(tables)}
                return {"state":"empty","schema":self.schema,"missing_tables":sorted(self.expected_tables)}
            missing_tables=self.expected_tables-tables
            if missing_tables:
                return {"state":"incompatible","schema":self.schema,
                    "reason":"incomplete EduAgent table set","missing_tables":sorted(missing_tables)}
            # Validate required columns before trusting an existing version row.
            missing_columns={}
            inspector=inspect(connection)
            for table in Base.metadata.tables.values():
                reflected={column["name"]:column for column in inspector.get_columns(table.name,schema=self.schema)}
                missing={column.name for column in table.columns}-set(reflected)
                incompatible=[]
                for column in table.columns:
                    actual=reflected.get(column.name)
                    if actual is None:continue
                    if actual["type"]._type_affinity is not column.type._type_affinity:
                        incompatible.append(f"{column.name}: type family mismatch")
                    expected_length=getattr(column.type,"length",None)
                    actual_length=getattr(actual["type"],"length",None)
                    if expected_length!=actual_length:
                        incompatible.append(f"{column.name}: length mismatch")
                    if bool(actual["nullable"])!=bool(column.nullable):
                        incompatible.append(f"{column.name}: nullability mismatch")
                expected_pk={column.name for column in table.primary_key.columns}
                actual_pk=set(inspector.get_pk_constraint(table.name,schema=self.schema).get("constrained_columns") or [])
                if expected_pk!=actual_pk:
                    incompatible.append("primary key mismatch")
                expected_fks=set()
                for constraint in table.foreign_key_constraints:
                    expected_fks.add((tuple(element.parent.name for element in constraint.elements),
                        tuple(element.column.table.name for element in constraint.elements),
                        tuple(element.column.name for element in constraint.elements),
                        (constraint.ondelete or "").upper()))
                actual_fks=set()
                for fk in inspector.get_foreign_keys(table.name,schema=self.schema):
                    actual_fks.add((tuple(fk.get("constrained_columns") or ()),
                        tuple([fk.get("referred_table") or ""]*len(fk.get("referred_columns") or ())),
                        tuple(fk.get("referred_columns") or ()),
                        str((fk.get("options") or {}).get("ondelete") or "").upper()))
                if not expected_fks.issubset(actual_fks):
                    incompatible.append("foreign key mismatch")
                expected_unique={tuple(constraint.columns.keys()) for constraint in table.constraints
                    if isinstance(constraint,UniqueConstraint)}
                for column in table.columns:
                    if column.unique:expected_unique.add((column.name,))
                actual_unique={tuple(item.get("column_names") or ())
                    for item in inspector.get_unique_constraints(table.name,schema=self.schema)}
                actual_unique.update(tuple(item.get("column_names") or ()) for item in
                    inspector.get_indexes(table.name,schema=self.schema) if item.get("unique"))
                if not expected_unique.issubset(actual_unique):
                    incompatible.append("unique constraint mismatch")
                expected_checks={constraint.name for constraint in table.constraints
                    if isinstance(constraint,CheckConstraint) and constraint.name}
                actual_checks={item.get("name") for item in inspector.get_check_constraints(table.name,schema=self.schema)}
                if not expected_checks.issubset(actual_checks):
                    incompatible.append("check constraint mismatch")
                if missing or incompatible:
                    missing_columns[table.name]={"missing":sorted(missing),"incompatible":incompatible}
            if missing_columns:
                return {"state":"incompatible","schema":self.schema,
                    "reason":"required columns are missing","missing_columns":missing_columns}
            version_row=connection.execute(select(SchemaVersionRow.version).where(
                SchemaVersionRow.component=="eduagent")).first()
            # Use explicit SQL to avoid assuming a schema translation context on
            # manually supplied connections in a non-default schema.
            if version_row is None:
                return {"state":"incompatible","schema":self.schema,
                    "reason":"EduAgent schema version marker is missing"}
            version=int(version_row[0])
            if version!=SCHEMA_VERSION:
                return {"state":"incompatible","schema":self.schema,"version":version,
                    "reason":f"unsupported schema version {version}; expected {SCHEMA_VERSION}"}
            return {"state":"compatible","schema":self.schema,"version":version,
                "tables":sorted(self.expected_tables)}

    def require_initialized(self) -> None:
        state=self.schema_state()
        if state["state"]!="compatible":
            raise StorageSchemaError(
                f"EduAgent storage is not initialized or is incompatible: {state.get('reason',state['state'])}; "
                "run `eduagent db init` only after confirming the target schema is intended for EduAgent"
            )

    def initialize(self, *, create_missing_schema: bool = False) -> dict[str, Any]:
        """Idempotently initialize an empty existing schema; never migrate unknown tables."""
        if self.schema is not None and not self._schema_exists():
            if not create_missing_schema:
                raise StorageSchemaError(
                    f"Schema {self.schema!r} does not exist. Schema creation is disabled by default; "
                    "request it explicitly only when the database administrator permits it."
                )
            # SQLAlchemy quotes the identifier through the active dialect.
            with self.engine.begin() as connection:
                connection.execute(CreateSchema(self.schema,if_not_exists=True))

        state=self.schema_state()
        if state["state"]=="compatible":
            return state
        if state["state"]=="incompatible":
            raise StorageSchemaError(f"Refusing to alter an incompatible schema: {state.get('reason')}")
        if state["state"] not in {"empty"}:
            raise StorageSchemaError(f"Cannot initialize schema in state {state['state']}")

        Base.metadata.create_all(self.engine)
        # Schema marker is written only after create_all completes. Re-running
        # initialize is safe; concurrent initialization is guarded by db init's
        # advisory lock on PostgreSQL.
        with Session(self.engine) as session, session.begin():
            existing=session.get(SchemaVersionRow,"eduagent")
            if existing is None:
                session.add(SchemaVersionRow(component="eduagent",version=SCHEMA_VERSION,updated_at=_now()))
        return self.schema_state()

    def acquire_sync_lock(self):
        """Acquire a session advisory lock without leaving a transaction open."""
        if self.engine.dialect.name!="postgresql":
            return _NoopLock()
        digest=hashlib.sha256(f"eduagent-sync:{self.schema}".encode("utf-8")).digest()
        key=tuple(int.from_bytes(digest[offset:offset+4],"big",signed=True) for offset in (0,4))
        connection=self.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            acquired=bool(connection.scalar(text("SELECT pg_try_advisory_lock(:k1, :k2)"),
                {"k1":key[0],"k2":key[1]}))
        except BaseException:
            try:connection.invalidate()
            except Exception:pass
            connection.close()
            raise
        if not acquired:
            connection.close()
            raise StorageBusyError("Another EduAgent writer is using this schema; retry after it finishes")
        return _PostgresAdvisoryLock(connection,key)

    def diagnose(self) -> dict[str, Any]:
        """Read-only PostgreSQL connection, privilege, and schema diagnostics."""
        if self.engine.dialect.name!="postgresql":
            return {"connected":False,"dialect":self.engine.dialect.name,
                "error":"db doctor requires a PostgreSQL DSN"}
        with self.engine.connect() as connection:
            row=connection.execute(text("""
                SELECT current_database() AS database_name,
                       current_user AS user_name,
                       current_setting('server_version') AS server_version,
                       current_setting('server_version_num') AS server_version_num,
                       (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) AS role_superuser,
                       (SELECT rolcreatedb FROM pg_roles WHERE rolname=current_user) AS role_createdb,
                       (SELECT rolcreaterole FROM pg_roles WHERE rolname=current_user) AS role_createrole,
                       (SELECT rolreplication FROM pg_roles WHERE rolname=current_user) AS role_replication,
                       (SELECT rolbypassrls FROM pg_roles WHERE rolname=current_user) AS role_bypassrls,
                       (SELECT COALESCE(array_agg(rolname ORDER BY rolname),'{}') FROM pg_roles
                         WHERE oid <> (SELECT oid FROM pg_roles WHERE rolname=current_user)
                           AND pg_has_role(current_user,oid,'MEMBER')) AS role_memberships,
                       has_database_privilege(current_user,current_database(),'CONNECT') AS can_connect,
                       has_database_privilege(current_user,current_database(),'CREATE') AS can_create_schema
            """)).mappings().one()
            schema_exists=self._schema_exists(connection)
            schema_usage=False
            schema_create=False
            tables=set()
            table_privileges={}
            if schema_exists:
                rights=connection.execute(text("""
                    SELECT has_schema_privilege(current_user,:schema,'USAGE') AS can_use_schema,
                           has_schema_privilege(current_user,:schema,'CREATE') AS can_create_tables
                """),{"schema":self.schema}).mappings().one()
                schema_usage=bool(rights["can_use_schema"])
                schema_create=bool(rights["can_create_tables"])
                tables=self._table_names(connection)
                for table_name in sorted(self.expected_tables & tables):
                    qualified=f'"{self.schema}"."{table_name}"'
                    table_privileges[table_name]=connection.execute(text("""
                        SELECT has_table_privilege(current_user,:relation,'SELECT') AS can_select,
                               has_table_privilege(current_user,:relation,'INSERT') AS can_insert,
                               has_table_privilege(current_user,:relation,'UPDATE') AS can_update,
                               has_table_privilege(current_user,:relation,'DELETE') AS can_delete
                    """),{"relation":qualified}).mappings().one()
                    table_privileges[table_name]={key:bool(value)
                        for key,value in table_privileges[table_name].items()}
            try:
                state=self.schema_state()
            except SQLAlchemyError as exc:
                state={"state":"unreadable","reason":type(exc).__name__}
            required_dml=all(priv.get("can_select") and priv.get("can_insert") and priv.get("can_update")
                for name,priv in table_privileges.items() if name in self.expected_tables)
            has_all_tables=self.expected_tables.issubset(tables)
            ready=bool(row["can_connect"] and schema_exists and schema_usage and
                ((state["state"]=="compatible" and required_dml and has_all_tables) or
                 (state["state"]=="empty" and schema_create)))
            return {"connected":True,"dialect":"postgresql","database":row["database_name"],
                "user":row["user_name"],"server_version":row["server_version"],
                "server_version_num":int(row["server_version_num"]),"schema":self.schema,
                "role_attributes":{"superuser":bool(row["role_superuser"]),
                    "createdb":bool(row["role_createdb"]),"createrole":bool(row["role_createrole"]),
                    "replication":bool(row["role_replication"]),"bypassrls":bool(row["role_bypassrls"])},
                # Effective direct/transitive memberships only; PostgreSQL also
                # reports the current role itself as a member of itself.
                "role_memberships":list(row["role_memberships"] or []),
                "schema_exists":schema_exists,"schema_usage":schema_usage,
                "schema_create":schema_create,"database_connect":bool(row["can_connect"]),
                "database_create_schema":bool(row["can_create_schema"]),"tables":sorted(tables),
                "table_privileges":table_privileges,"schema_state":state,
                "can_use_existing":state["state"]=="compatible" and schema_usage and required_dml and has_all_tables,
                "required_dml_privileges":required_dml,
                "can_initialize_existing_schema":state["state"]=="empty" and schema_create,
                "can_create_schema":not schema_exists and bool(row["can_create_schema"]),
                "ready":ready}

    def table_counts(self) -> dict[str, int]:
        self.require_initialized()
        with Session(self.engine) as session:
            return {table: int(session.scalar(select(func.count()).select_from(model)) or 0)
                for table,model in (("materials",MaterialRow),("material_versions",MaterialVersionRow),
                    ("source_identities",SourceIdentityRow),("material_sources",MaterialSourceRow),
                    ("moderation_results",ModerationResultRow),("processing_runs",ProcessingRunRow))}

    def export_snapshot(self) -> dict[str, Any]:
        """Export a versioned technical snapshot without inventing provenance."""
        self.require_initialized()
        models={model.__tablename__:model for model in Base.registry.mappers
            for model in [model.class_]}
        with Session(self.engine) as session:
            tables={}
            for table in Base.metadata.sorted_tables:
                model=models[table.name]
                rows=session.scalars(select(model)).all()
                tables[table.name]=[{column.name:_jsonable(getattr(row,column.name))
                    for column in table.columns} for row in rows]
        return {"format":"eduagent-postgres-snapshot","schema_version":SCHEMA_VERSION,
            "exported_at":_now().isoformat(),"tables":tables}

    def import_snapshot(self, snapshot: dict[str, Any]) -> dict[str, int]:
        """Idempotently merge a complete EduAgent technical snapshot; no inference is run."""
        self.require_initialized()
        if snapshot.get("format")!="eduagent-postgres-snapshot" or snapshot.get("schema_version")!=SCHEMA_VERSION:
            raise ValueError("Unsupported snapshot format or schema version")
        tables=snapshot.get("tables")
        expected={table.name for table in Base.metadata.tables.values()}
        if not isinstance(tables,dict) or set(tables)!=expected:
            raise ValueError("Snapshot must contain every versioned EduAgent table")
        models={mapper.class_.__tablename__:mapper.class_ for mapper in Base.registry.mappers}
        counts={}
        with Session(self.engine) as session, session.begin():
            for table in Base.metadata.sorted_tables:
                model=models[table.name]; imported=0
                for values in tables[table.name]:
                    if not isinstance(values,dict) or set(values)!={column.name for column in table.columns}:
                        raise ValueError(f"Snapshot row shape is invalid for table {table.name}")
                    normalized=dict(values)
                    for column in table.columns:
                        if isinstance(column.type,DateTime) and isinstance(normalized[column.name],str):
                            normalized[column.name]=datetime.fromisoformat(normalized[column.name])
                    session.merge(model(**normalized));imported+=1
                counts[table.name]=imported
        return counts

    def close(self) -> None:
        self.engine.dispose()

    def start_run(self, *, deadline_at: datetime | None = None) -> str:
        run_id = str(uuid.uuid4())
        with Session(self.engine) as session, session.begin():
            session.add(ProcessingRunRow(run_id=run_id, status="running", started_at=_now(),
                deadline_at=deadline_at, summary={}, errors=[]))
        return run_id

    def finish_run(self, run_id: str, status: str, summary: dict[str, Any],
                   errors: list[dict[str, Any]] | None = None) -> None:
        with Session(self.engine) as session, session.begin():
            row = session.get(ProcessingRunRow, run_id)
            if row is None:
                raise KeyError(f"unknown processing run {run_id}")
            row.status = status
            row.finished_at = _now()
            row.summary = {**(row.summary or {}), **_jsonable(summary)}
            row.errors = _jsonable(errors or [])

    @staticmethod
    def _record_values(record: AnalyticalRecord) -> dict[str, Any]:
        values = record.model_dump(mode="python")
        for field in ("key_concepts", "prerequisites", "learning_outcomes", "previous_ids", "next_ids"):
            values[field] = list(values[field])
        return values

    def store_analysis(self, result: MaterialAnalysisResult, *, content_digest: str, pipeline_digest: str,
                       source_fingerprints: list[dict[str, Any]], run_id: str,
                       stage_states: dict[str, Any], coverage: dict[str, Any],
                       provenance: dict[str, Any], policy_digest: str | None = None,
                       stage_fingerprints: dict[str, str] | None = None) -> bool:
        """Atomically store current row, version and technical processing metadata."""
        record = result.record
        values = self._record_values(record)
        now = _now()
        with Session(self.engine) as session, session.begin():
            current = session.get(MaterialRow, record.id)
            metadata = session.get(MaterialProcessingRow, record.id)
            if metadata is not None and (
                metadata.current_content_digest != content_digest
                or metadata.pipeline_digest != pipeline_digest
            ):
                raise RuntimeError(
                    f"Refusing stale analysis write for {record.id}: expected content/pipeline "
                    f"{metadata.current_content_digest}/{metadata.pipeline_digest}, received "
                    f"{content_digest}/{pipeline_digest}"
                )
            if metadata is not None and policy_digest is not None and metadata.current_policy_digest != policy_digest:
                raise RuntimeError(
                    f"Refusing analysis computed under stale policy for {record.id}: "
                    f"expected policy {metadata.current_policy_digest}, received {policy_digest}"
                )
            active_policy = self._active_policy_digest(session)
            if policy_digest is not None and active_policy != policy_digest:
                raise RuntimeError(
                    f"Refusing analysis write for {record.id}: active dataset policy "
                    f"{active_policy!r} differs from inference policy {policy_digest!r}"
                )
            changed = metadata is None or metadata.current_content_digest != content_digest
            if current is None:
                session.add(MaterialRow(**values))
            else:
                for key, value in values.items():
                    setattr(current, key, value)
            # prepare_material may already have advanced the expected digest
            # while invalidating stale approvals. Clear every other version
            # explicitly instead of inferring currentness from that digest.
            session.query(MaterialVersionRow).filter(
                MaterialVersionRow.material_id == record.id,
                MaterialVersionRow.content_digest != content_digest,
            ).update({"is_current": False})
            if changed:
                session.query(ModerationResultRow).filter_by(material_id=record.id).update({"current": False})
            version = session.scalar(select(MaterialVersionRow).where(
                MaterialVersionRow.material_id == record.id,
                MaterialVersionRow.content_digest == content_digest,
            ))
            if version is None:
                session.add(MaterialVersionRow(version_id=str(uuid.uuid4()), material_id=record.id,
                    content_digest=content_digest, analytical_record=record.model_dump(mode="json"),
                    source_fingerprints=_jsonable(source_fingerprints), created_at=now, is_current=True))
            else:
                version.analytical_record = record.model_dump(mode="json")
                version.source_fingerprints = _jsonable(source_fingerprints)
                version.is_current = True
            if metadata is None:
                metadata = MaterialProcessingRow(material_id=record.id, current_content_digest=content_digest,
                    pipeline_digest=pipeline_digest,
                    current_policy_digest=policy_digest,
                    processing_status=result.metadata.status, source_ids=list(result.metadata.source_ids),
                    stage_states={}, coverage={}, provenance={}, errors=[], warnings=[], updated_at=now)
                session.add(metadata)
            metadata.current_content_digest = content_digest
            metadata.pipeline_digest = pipeline_digest
            if policy_digest is not None:
                metadata.current_policy_digest = policy_digest
            metadata.processing_status = result.metadata.status
            metadata.source_ids = list(result.metadata.source_ids)
            metadata.stage_states = {**(metadata.stage_states or {}), **_jsonable(stage_states),
                "fingerprints":_jsonable(stage_fingerprints or (metadata.stage_states or {}).get("fingerprints", {}))}
            metadata.coverage = _jsonable(coverage)
            metadata.provenance = _jsonable(provenance)
            metadata.errors = list(result.metadata.errors)
            metadata.warnings = list(result.metadata.warnings)
            metadata.last_seen_run_id = run_id
            metadata.active = True
            metadata.updated_at = now
        return changed

    def add_stage(self, *, run_id: str, material_id: str, stage: str,
                  input_digest: str, status: str, output_digest: str | None = None,
                  details: dict[str, Any] | None = None) -> None:
        with Session(self.engine) as session, session.begin():
            session.add(MaterialStageRow(stage_run_id=str(uuid.uuid4()), run_id=run_id,
                material_id=material_id, stage=stage, input_digest=input_digest,
                output_digest=output_digest, status=status, details=_jsonable(details or {}), created_at=_now()))

    @staticmethod
    def _active_policy_digest(session: Session) -> str | None:
        """Read the explicit policy pointer recorded in this database/schema run history."""
        for run in session.scalars(select(ProcessingRunRow).order_by(
                ProcessingRunRow.started_at.desc(), ProcessingRunRow.run_id.desc())).all():
            summary = run.summary if isinstance(run.summary, dict) else {}
            if "active_policy_digest" in summary:
                value = summary["active_policy_digest"]
                return value if isinstance(value, str) else None
        return None

    def activate_policy(self, *, policy_digest: str | None, run_id: str) -> int:
        """Set this schema's active policy and invalidate every prior decision atomically."""
        now = _now()
        with Session(self.engine) as session, session.begin():
            run = session.get(ProcessingRunRow, run_id)
            if run is None:
                raise KeyError(f"unknown processing run {run_id}")
            old_digest = self._active_policy_digest(session)
            run.summary = {**(run.summary or {}), "active_policy_digest": policy_digest}
            states = session.scalars(select(MaterialProcessingRow).where(
                MaterialProcessingRow.active.is_(True))).all()
            invalidated = 0
            for state in states:
                if old_digest == policy_digest and state.current_policy_digest == policy_digest:
                    continue
                # Keep the material's last evaluated policy digest until the
                # sync planner observes it. The active pointer changes now, so
                # approved selection fails closed; prepare_materials() can then
                # classify this as moderation-only stale and reuse analysis.
                state.stage_states = {**(state.stage_states or {}), "moderation": "stale"}
                state.updated_at = now
                row = session.get(MaterialRow, state.material_id)
                if row is not None:
                    row.moderation_status = "needs_review"
                    row.moderation_score = None
                    session.query(ModerationResultRow).filter_by(
                        material_id=state.material_id, current=True).update({"current": False})
                invalidated += 1
            return invalidated

    def store_policy(self, policy, *, policy_digest: str, run_id: str | None = None) -> None:
        payload = policy.model_dump(mode="json")
        with Session(self.engine) as session, session.begin():
            row = session.get(MethodologyPolicyRow, policy_digest)
            values = dict(policy_digest=policy_digest, policy_id=policy.policy_id,
                source_digest=policy.source_digest, schema_version=policy.schema_version,
                extraction_status=policy.extraction_status,
                approval_eligibility_basis=policy.approval_eligibility_basis,
                details=payload, created_at=policy.created_at)
            if row is None:
                session.add(MethodologyPolicyRow(**values))
            else:
                row.details = payload
                row.extraction_status = policy.extraction_status
                row.approval_eligibility_basis = policy.approval_eligibility_basis
            if run_id is not None:
                run = session.get(ProcessingRunRow, run_id)
                if run is None:
                    raise KeyError(f"unknown processing run {run_id}")
                old_digest = self._active_policy_digest(session)
                run.summary = {**(run.summary or {}), "active_policy_digest": policy_digest}
                states = session.scalars(select(MaterialProcessingRow).where(
                    MaterialProcessingRow.active.is_(True))).all()
                for state in states:
                    if old_digest == policy_digest and state.current_policy_digest == policy_digest:
                        continue
                    # Preserve the last evaluated policy digest. The planner
                    # must see a digest mismatch to rerun only moderation.
                    state.stage_states = {**(state.stage_states or {}), "moderation": "stale"}
                    state.updated_at = _now()
                    material = session.get(MaterialRow, state.material_id)
                    if material is not None:
                        material.moderation_status = "needs_review"
                        material.moderation_score = None
                        session.query(ModerationResultRow).filter_by(
                            material_id=state.material_id, current=True).update({"current": False})

    def store_moderation(self, result, *, content_digest: str, policy_digest: str, policy) -> None:
        now = _now()
        payload = result.model_dump(mode="json")
        evaluations = [item.model_dump(mode="json") for item in result.evaluations]
        criteria_by_id = {item.criterion_id:item.model_dump(mode="json") for item in policy.criteria}
        with Session(self.engine) as session, session.begin():
            row = session.get(MaterialRow, result.material_id)
            if row is None:
                raise KeyError(f"analysis must be stored before moderation: {result.material_id}")
            processing = session.get(MaterialProcessingRow, result.material_id)
            if (processing is None or processing.current_content_digest != content_digest
                    or processing.current_policy_digest != policy_digest):
                raise RuntimeError(
                    f"Refusing stale moderation write for {result.material_id}: current material/policy "
                    "digest differs from the inference input"
                )
            if self._active_policy_digest(session) != policy_digest:
                raise RuntimeError(
                    f"Refusing moderation write for {result.material_id}: policy is no longer active "
                    "in this dataset"
                )
            session.query(ModerationResultRow).filter_by(material_id=result.material_id).update({"current": False})
            result_id = result.moderation_id
            session.add(ModerationResultRow(result_id=result_id, material_id=result.material_id,
                content_digest=content_digest, policy_digest=policy_digest,
                operation_status=result.status, decision=result.decision, score=result.score,
                score_summary=result.score_summary.model_dump(mode="json"), current=True,
                full_result=payload, created_at=now))
            # Flush the parent before inserting criterion rows that reference it.
            session.flush()
            for evaluation in evaluations:
                criterion_id=evaluation["criterion_id"]
                criterion=criteria_by_id.get(criterion_id,{})
                evidence=[*evaluation.get("evidence",[]),*evaluation.get("applicability_evidence",[]),
                    *evaluation.get("violation_evidence",[])]
                session.add(CriterionEvaluationRow(result_id=result_id,criterion_id=criterion_id,
                    criterion_kind=criterion.get("kind"),mandatory=criterion.get("mandatory"),
                    applicability=evaluation.get("applicability","unknown"),
                    evaluation_status=evaluation.get("status","insufficient_evidence"),
                    evidence=_jsonable(evidence),full_evaluation=evaluation))
            row.moderation_status = result.decision
            row.moderation_score = result.score
            processing.updated_at = now

    def invalidate_moderation(self, *, reason: str, run_id: str | None = None) -> int:
        """Fail closed when the active policy cannot be established."""
        now = _now()
        with Session(self.engine) as session, session.begin():
            if run_id is not None:
                run = session.get(ProcessingRunRow, run_id)
                if run is None:
                    raise KeyError(f"unknown processing run {run_id}")
                run.summary = {**(run.summary or {}), "active_policy_digest": None,
                    "policy_invalidation_reason": reason}
            states = session.scalars(select(MaterialProcessingRow).where(
                MaterialProcessingRow.active.is_(True))).all()
            invalidated = 0
            for state in states:
                row = session.get(MaterialRow, state.material_id)
                state.current_policy_digest = None
                state.stage_states = {**(state.stage_states or {}), "moderation": "stale"}
                state.updated_at = now
                if row is not None:
                    row.moderation_status = "needs_review"
                    row.moderation_score = None
                    session.query(ModerationResultRow).filter_by(
                        material_id=state.material_id, current=True).update({"current": False})
                invalidated += 1
            return invalidated

    def current_record(self, material_id: str) -> dict[str, Any] | None:
        with Session(self.engine) as session:
            row=session.get(MaterialRow,material_id)
            return self._record_values_from_row(row) if row else None

    def current_records(self, *, active_only: bool = True) -> list[dict[str, Any]]:
        """Return the research corpus with actual moderation states, including rejected/review rows."""
        with Session(self.engine) as session:
            query=select(MaterialRow).join(MaterialProcessingRow,
                MaterialProcessingRow.material_id==MaterialRow.id)
            if active_only:query=query.where(MaterialProcessingRow.active.is_(True))
            rows=session.scalars(query.order_by(MaterialRow.id)).all()
            return [self._record_values_from_row(row) for row in rows]

    def mark_material_stale(self, material_id: str, *, run_id: str, reason: str) -> None:
        """Fail closed if a source changes after inventory, retaining prior versions as history."""
        now=_now()
        with Session(self.engine) as session,session.begin():
            state=session.get(MaterialProcessingRow,material_id)
            row=session.get(MaterialRow,material_id)
            if state is None or row is None:
                raise KeyError(f"unknown material {material_id}")
            if session.get(ProcessingRunRow,run_id) is None:
                raise KeyError(f"unknown processing run {run_id}")
            state.processing_status="stale"
            state.stage_states={**(state.stage_states or {}),"source_snapshot":"stale",
                "source_snapshot_reason":reason,"moderation":"stale"}
            state.updated_at=now;state.last_seen_run_id=run_id
            session.query(MaterialVersionRow).filter_by(material_id=material_id,
                content_digest=state.current_content_digest).update({"is_current":False})
            row.moderation_status="needs_review";row.moderation_score=None
            session.query(ModerationResultRow).filter_by(material_id=material_id,current=True).update({"current":False})
            session.add(MaterialStageRow(stage_run_id=str(uuid.uuid4()),run_id=run_id,
                material_id=material_id,stage="source_snapshot",input_digest=state.current_content_digest,
                output_digest=None,status="stale",details={"reason":reason},created_at=now))

    def invalidate_observed_source_drift(self, sources, scan_errors: list[dict[str,Any]], *, run_id: str) -> int:
        """Fail closed only for materials whose observed source changed or lies under a failed path.

        This preserves approvals from healthy roots when an unrelated root is unavailable,
        while preventing stale source bytes from remaining in the approved-use view.
        No source/material identity is deactivated and no history is deleted.
        """
        from urllib.parse import unquote,urlsplit
        def local_path(uri: str) -> Path | None:
            parsed=urlsplit(uri)
            if parsed.scheme!="file":return None
            value=unquote(parsed.path)
            if os.name=="nt" and len(value)>=3 and value[0]=="/" and value[2]==":":value=value[1:]
            try:return Path(value).resolve()
            except OSError:return None
        now=_now();reasons:dict[str,list[str]]={}
        with Session(self.engine) as session,session.begin():
            if session.get(ProcessingRunRow,run_id) is None:raise KeyError(f"unknown processing run {run_id}")
            failed_paths=[]
            for error in scan_errors:
                try:failed_paths.append(Path(error["path"]).resolve())
                except (KeyError,OSError):continue
            aliases=session.scalars(select(SourceAliasRow)).all()
            by_source={item.source_id:item for item in aliases}
            for source in sources:
                alias=by_source.get(source.source_id)
                if alias is not None and alias.last_sha256!=source.sha256:
                    reason=f"observed_source_digest_changed:{source.source_id}"
                    for link in session.scalars(select(MaterialSourceRow).where(
                            MaterialSourceRow.source_id==source.source_id,MaterialSourceRow.active.is_(True))).all():
                        reasons.setdefault(link.material_id,[]).append(reason)
            for alias in aliases:
                path=local_path(alias.uri)
                if path is None:continue
                for failed in failed_paths:
                    try:matched=path==failed or path.is_relative_to(failed)
                    except (OSError,ValueError):matched=False
                    if matched:
                        for link in session.scalars(select(MaterialSourceRow).where(
                                MaterialSourceRow.source_id==alias.source_id,MaterialSourceRow.active.is_(True))).all():
                            reasons.setdefault(link.material_id,[]).append(f"source_path_unavailable:{failed}")
            for material_id,material_reasons in reasons.items():
                state=session.get(MaterialProcessingRow,material_id);row=session.get(MaterialRow,material_id)
                if state is None or row is None:continue
                reason=";".join(sorted(set(material_reasons)))
                state.processing_status="stale"
                state.stage_states={**(state.stage_states or {}),"source_snapshot":"stale",
                    "source_snapshot_reason":reason,"moderation":"stale"}
                state.updated_at=now;state.last_seen_run_id=run_id
                session.query(MaterialVersionRow).filter_by(material_id=material_id,
                    content_digest=state.current_content_digest).update({"is_current":False})
                row.moderation_status="needs_review";row.moderation_score=None
                session.query(ModerationResultRow).filter_by(material_id=material_id,current=True).update({"current":False})
                session.add(MaterialStageRow(stage_run_id=str(uuid.uuid4()),run_id=run_id,
                    material_id=material_id,stage="source_observability",input_digest=state.current_content_digest,
                    output_digest=None,status="stale",details={"reason":reason},created_at=now))
        return len(reasons)

    @staticmethod
    def _record_values_from_row(row: MaterialRow) -> dict[str, Any]:
        return {name:getattr(row,name) for name in AnalyticalRecord.model_fields}

    def approved_records(self) -> list[dict[str, Any]]:
        """Return only currently approved rows for downstream educational use."""
        with Session(self.engine) as session:
            active_policy_digest = self._active_policy_digest(session)
            if not active_policy_digest:
                return []
            rows=session.scalars(select(MaterialRow).join(MaterialProcessingRow,
                MaterialProcessingRow.material_id==MaterialRow.id).join(ModerationResultRow,
                ModerationResultRow.material_id==MaterialRow.id).where(
                    MaterialRow.moderation_status=="approved",MaterialProcessingRow.active.is_(True),
                    MaterialProcessingRow.processing_status=="success",
                    ModerationResultRow.current.is_(True),ModerationResultRow.operation_status=="success",
                    ModerationResultRow.decision=="approved",
                    ModerationResultRow.policy_digest==active_policy_digest,
                    ModerationResultRow.content_digest==MaterialProcessingRow.current_content_digest,
                    ModerationResultRow.policy_digest==MaterialProcessingRow.current_policy_digest,
                ).order_by(MaterialRow.id)).all()
            return [self._record_values_from_row(row) for row in rows]

    def persist_educational_graph(self, *, graph: dict[str, Any], material_ids: list[str],
                                  run_id: str, input_digest: str, output_digest: str) -> int:
        """Store directed edges as stage evidence and materialize their previous/next projections.

        The graph's edge list is the source of truth. Current analytical fields and the current
        content-version projection are updated together from that edge list; no schema migration
        or separately maintained previous/next edge set is introduced.
        """
        nodes = graph.get("nodes")
        edges = graph.get("edges")
        if not isinstance(nodes, list) or not isinstance(edges, list):
            raise ValueError("Educational graph must contain node and edge lists")
        scope=graph.get("graph_scope")
        if scope not in {"research","recommended"}:
            raise ValueError("Educational graph scope must be research or recommended")
        node_ids = {item.get("material_id") for item in nodes if isinstance(item, dict)}
        expected = set(material_ids)
        if node_ids != expected or len(node_ids) != len(nodes):
            raise ValueError("Educational graph nodes do not exactly match the requested material set")
        previous = {item: set() for item in expected}
        following = {item: set() for item in expected}
        seen_edges=set()
        for edge in edges:
            if not isinstance(edge, dict):
                raise ValueError("Educational graph edge must be a mapping")
            source, target = edge.get("previous_id"), edge.get("next_id")
            if source not in expected or target not in expected or source == target:
                raise ValueError("Educational graph edge has invalid or self-referential material IDs")
            if (source,target) in seen_edges:
                raise ValueError("Educational graph contains a duplicate directed edge")
            seen_edges.add((source,target))
            following[source].add(target); previous[target].add(source)
        for node in nodes:
            material_id=node["material_id"]
            if set(node.get("previous_ids") or [])!=previous[material_id] or set(node.get("next_ids") or [])!=following[material_id]:
                raise ValueError("Educational graph node projections disagree with its directed edges")
        if scope=="recommended" and graph.get("recommended_sequence_acyclic") is not True:
            raise ValueError("Recommended educational graph must declare an acyclic sequence")
        if scope=="recommended":
            indegree={item:len(previous[item]) for item in expected}
            ready=[item for item,value in indegree.items() if value==0]
            visited=0
            while ready:
                current=ready.pop();visited+=1
                for following_id in following[current]:
                    indegree[following_id]-=1
                    if indegree[following_id]==0:ready.append(following_id)
            if visited!=len(expected):
                raise ValueError("Recommended educational graph contains a directed cycle")
        edges_by_source = {item: [] for item in expected}
        for edge in edges:
            edges_by_source[edge["previous_id"]].append(_jsonable(edge))
        now = _now()
        with Session(self.engine) as session, session.begin():
            run = session.get(ProcessingRunRow, run_id)
            if run is None:
                raise KeyError(f"unknown processing run {run_id}")
            # Recheck the selected graph corpus inside the write transaction.
            # The research graph covers every active row; the recommended graph
            # is restricted to the currently approved selection.
            query=select(MaterialRow).join(MaterialProcessingRow,
                MaterialProcessingRow.material_id==MaterialRow.id).where(MaterialProcessingRow.active.is_(True))
            if scope=="recommended":
                active_policy_digest=self._active_policy_digest(session)
                if not active_policy_digest:
                    raise ValueError("No active methodology policy; recommended graph cannot be persisted")
                query=query.join(ModerationResultRow,ModerationResultRow.material_id==MaterialRow.id).where(
                    MaterialRow.moderation_status=="approved",MaterialProcessingRow.processing_status=="success",
                    ModerationResultRow.current.is_(True),ModerationResultRow.operation_status=="success",
                    ModerationResultRow.decision=="approved",ModerationResultRow.policy_digest==active_policy_digest,
                    ModerationResultRow.content_digest==MaterialProcessingRow.current_content_digest,
                    ModerationResultRow.policy_digest==MaterialProcessingRow.current_policy_digest)
            current_ids={item.id for item in session.scalars(query).all()}
            if current_ids != expected:
                raise ValueError(f"{scope.title()} material selection changed during graph computation")
            current_records=[self._record_values_from_row(session.get(MaterialRow,item)) for item in sorted(expected)]
            semantic_input=[{key:value for key,value in row.items() if key not in {"previous_ids","next_ids"}}
                for row in current_records]
            actual_input_digest=hashlib.sha256(json.dumps(semantic_input,ensure_ascii=False,sort_keys=True,
                separators=(",",":"),default=str).encode("utf-8")).hexdigest()
            if actual_input_digest!=input_digest:
                raise ValueError("Educational graph input changed after graph computation")
            for material_id in sorted(expected):
                row = session.get(MaterialRow, material_id)
                state = session.get(MaterialProcessingRow, material_id)
                if row is None or state is None:
                    raise ValueError(f"Current record/processing row is missing for graph node {material_id}")
                version = session.scalar(select(MaterialVersionRow).where(
                    MaterialVersionRow.material_id == material_id,
                    MaterialVersionRow.content_digest == state.current_content_digest,
                    MaterialVersionRow.is_current.is_(True)))
                if version is None:
                    raise ValueError(f"Current record/version is missing for graph node {material_id}")
                row.previous_ids = sorted(previous[material_id])
                row.next_ids = sorted(following[material_id])
                versioned = dict(version.analytical_record)
                versioned["previous_ids"] = sorted(previous[material_id])
                versioned["next_ids"] = sorted(following[material_id])
                version.analytical_record = versioned
                session.add(MaterialStageRow(stage_run_id=str(uuid.uuid4()), run_id=run_id,
                    material_id=material_id, stage=f"education_graph_{scope}", input_digest=input_digest,
                    output_digest=output_digest, status="success", details={
                        "schema_version": graph.get("schema_version"),
                        "method": graph.get("method"), "graph_id": output_digest,
                        "outgoing_edges": edges_by_source[material_id]}, created_at=now))
        return len(expected)

    def set_active_materials(self, material_ids: list[str]) -> int:
        """Mark vanished logical materials inactive without deleting history."""
        active=set(material_ids)
        with Session(self.engine) as session, session.begin():
            rows=session.scalars(select(MaterialProcessingRow)).all()
            deactivated=0
            for row in rows:
                material=session.get(MaterialRow,row.material_id)
                if material is not None and material.is_generated:
                    continue
                value=row.material_id in active
                if row.active and not value:
                    row.active=False;row.processing_status="stale";row.updated_at=_now()
                    session.query(MaterialSourceRow).filter_by(material_id=row.material_id).update({"active":False})
                    if material is not None:
                        # The analytical row remains historical, but it no longer
                        # appears in the active approved-use selection.
                        session.query(ModerationResultRow).filter_by(material_id=row.material_id).update({"current":False})
                    deactivated+=1
                elif value:
                    row.active=True
            return deactivated

    def prepare_material(self, material_id: str, *, content_digest: str,
                         pipeline_digest: str, policy_digest: str | None, run_id: str,
                         stage_fingerprints: dict[str, str] | None = None) -> str:
        """Single-material wrapper around the atomic batch planning transaction."""
        return self.prepare_materials([{"material_id":material_id,"content_digest":content_digest,
            "pipeline_digest":pipeline_digest,"policy_digest":policy_digest,
            "stage_fingerprints":stage_fingerprints or {}}],run_id=run_id)[material_id]

    def prepare_materials(self, plans: list[dict[str, Any]], *, run_id: str) -> dict[str, str]:
        """Invalidate all discovered stale results in one short transaction before inference."""
        now = _now()
        outcomes: dict[str, str] = {}
        with Session(self.engine) as session, session.begin():
            if session.get(ProcessingRunRow,run_id) is None:
                raise KeyError(f"unknown processing run {run_id}")
            for item in plans:
                material_id=item["material_id"]
                content_digest=item["content_digest"]
                pipeline_digest=item["pipeline_digest"]
                policy_digest=item.get("policy_digest")
                stage_fingerprints=item.get("stage_fingerprints") or {}
                metadata=session.get(MaterialProcessingRow,material_id)
                row=session.get(MaterialRow,material_id)
                if metadata is None or row is None:
                    outcomes[material_id]="new"
                    continue
                content_changed=(metadata.current_content_digest!=content_digest
                    or metadata.pipeline_digest!=pipeline_digest)
                old_fingerprints=(metadata.stage_states or {}).get("fingerprints",{})
                moderation_changed=(old_fingerprints.get("moderation")!=stage_fingerprints.get("moderation"))
                policy_digest_changed=metadata.current_policy_digest!=policy_digest
                policy_changed=policy_digest_changed or moderation_changed
                if content_changed:
                    row.moderation_status="pending";row.moderation_score=None
                    session.query(ModerationResultRow).filter_by(material_id=material_id).update({"current":False})
                    metadata.stage_states={**metadata.stage_states,"analysis":"stale","moderation":"stale",
                        "fingerprints":stage_fingerprints}
                    metadata.processing_status="stale"
                    metadata.current_content_digest=content_digest
                    metadata.pipeline_digest=pipeline_digest
                    metadata.current_policy_digest=policy_digest
                    metadata.active=True
                    metadata.last_seen_run_id=run_id
                    metadata.updated_at=now
                    outcomes[material_id]="changed"
                    continue
                if policy_changed:
                    row.moderation_status="needs_review";row.moderation_score=None
                    session.query(ModerationResultRow).filter_by(material_id=material_id).update({"current":False})
                    metadata.stage_states={**metadata.stage_states,"moderation":"stale",
                        "fingerprints":stage_fingerprints}
                    metadata.current_policy_digest=policy_digest
                    metadata.last_seen_run_id=run_id
                    metadata.updated_at=now
                    outcomes[material_id]=("policy_changed" if policy_digest_changed
                        else "moderation_changed")
                    continue
                if (metadata.processing_status!="success"
                        or (metadata.stage_states or {}).get("analysis")!="success"):
                    # A prior run may have advanced the expected source digest
                    # and then failed before committing a complete analysis.
                    # Matching digests alone do not make that checkpoint a hit.
                    outcomes[material_id]="changed"
                    continue
                metadata.stage_states={**(metadata.stage_states or {}),"fingerprints":stage_fingerprints}
                metadata.last_seen_run_id=run_id
                metadata.active=True
                outcomes[material_id]="unchanged"
        return outcomes

    def get_material_identity_rows(self) -> list[dict[str, Any]]:
        with Session(self.engine) as session:
            rows=session.scalars(select(MaterialIdentityRow)).all()
            return [{"material_id":row.material_id,"grouping_mode":row.grouping_mode,
                "group_key":row.group_key,"source_identity_ids":list(row.source_identity_ids),
                "active":row.active} for row in rows]

    def resolve_source_identities(self, sources, *, complete_scan: bool = True) -> dict[str, str]:
        """Resolve canonical URIs first, then only unique digest moves on complete scans."""
        now=_now();resolved={}; sources=list(sources)
        with Session(self.engine) as session, session.begin():
            old_rows=session.scalars(select(SourceIdentityRow)).all()
            by_uri={row.current_uri:row for row in old_rows}
            if complete_scan:
                for row in old_rows:row.active=False
            assignments={}; used=set()
            # Claim all exact paths before resolving any move.
            for source in sources:
                row=by_uri.get(source.uri)
                if row is not None and row.source_identity_id not in used:
                    assignments[source.source_id]=row;used.add(row.source_identity_id)
            if complete_scan:
                new_by_digest={}
                for source in sources:
                    if source.source_id not in assignments:
                        new_by_digest.setdefault(source.sha256,[]).append(source)
                old_by_digest={}
                for row in old_rows:
                    if row.source_identity_id not in used:
                        old_by_digest.setdefault(row.last_sha256,[]).append(row)
                for digest,new_sources in new_by_digest.items():
                    old_candidates=old_by_digest.get(digest,[])
                    if len(new_sources)==1 and len(old_candidates)==1:
                        assignments[new_sources[0].source_id]=old_candidates[0]
                        used.add(old_candidates[0].source_identity_id)
            for source in sources:
                row=assignments.get(source.source_id)
                if row is not None and row.current_uri!=source.uri:
                    row.current_uri=source.uri
                if row is None:
                    row=SourceIdentityRow(source_identity_id=str(uuid.uuid4()),current_uri=source.uri,
                        last_sha256=source.sha256,active=True,first_seen_at=now,last_seen_at=now)
                    session.add(row)
                row.last_sha256=source.sha256;row.active=True;row.last_seen_at=now
                resolved[source.source_id]=row.source_identity_id
                alias=session.get(SourceAliasRow,source.source_id)
                if alias is None:
                    session.add(SourceAliasRow(source_id=source.source_id,
                        source_identity_id=row.source_identity_id,uri=source.uri,last_sha256=source.sha256,
                        first_seen_at=now,last_seen_at=now))
                else:
                    alias.source_identity_id=row.source_identity_id;alias.uri=source.uri
                    alias.last_sha256=source.sha256;alias.last_seen_at=now
        return resolved

    def resolve_material_identities(self, materials, source_identity_by_id: dict[str,str], *, complete_scan: bool = True):
        """Reuse a logical ID only for a unique grouping key or exact moved membership."""
        now=_now();result=[]
        with Session(self.engine) as session, session.begin():
            old_rows=session.scalars(select(MaterialIdentityRow)).all()
            if complete_scan:
                for row in old_rows:row.active=False
            for material in materials:
                member_ids=sorted({source_identity_by_id[source_id] for source_id in material.source_file_ids
                    if source_id in source_identity_by_id})
                if not member_ids:
                    raise ValueError(f"material {material.material_id} has no stable source identities")
                explicit_key=material.title if material.grouping_mode=="manifest" else None
                if explicit_key is not None:
                    key=f"manifest:{explicit_key}"
                elif material.grouping_mode=="file":
                    key=f"source:{member_ids[0]}"
                else:
                    key=str(material.provenance.get("logical_group_key") or f"group:{material.title}")
                row=session.scalar(select(MaterialIdentityRow).where(
                    MaterialIdentityRow.grouping_mode==material.grouping_mode,
                    MaterialIdentityRow.group_key==key))
                if row is None and complete_scan:
                    # A moved/renamed group follows identity only when its complete
                    # membership matches exactly. No fuzzy or text-based merging.
                    candidates=[candidate for candidate in old_rows
                        if candidate.grouping_mode==material.grouping_mode
                        and sorted(candidate.source_identity_ids)==member_ids
                        and candidate.group_key!=key]
                    if len(candidates)==1:row=candidates[0]
                if row is None:
                    material_id=(f"manifest-{__import__('hashlib').sha256(key.encode()).hexdigest()[:28]}"
                        if explicit_key is not None else str(uuid.uuid4()))
                    row=MaterialIdentityRow(material_id=material_id,grouping_mode=material.grouping_mode,
                        group_key=key,source_identity_ids=member_ids,active=True,created_at=now,updated_at=now)
                    session.add(row)
                row.grouping_mode=material.grouping_mode;row.group_key=key
                if complete_scan or row.source_identity_ids==[]:
                    row.source_identity_ids=member_ids
                row.active=True;row.updated_at=now
                result.append(material.model_copy(update={"material_id":row.material_id}))
        return result

    def attach_sources(self, material_id: str, sources, source_identity_by_id: dict[str,str]) -> None:
        now=_now()
        with Session(self.engine) as session, session.begin():
            session.query(MaterialSourceRow).filter_by(material_id=material_id).update({"active":False})
            for source in sources:
                row=session.get(MaterialSourceRow,(material_id,source.source_id))
                if row is None:
                    row=MaterialSourceRow(material_id=material_id,source_id=source.source_id,
                        source_identity_id=source_identity_by_id[source.source_id],uri=source.uri,
                        sha256=source.sha256,active=True,last_seen_at=now)
                    session.add(row)
                else:
                    row.source_identity_id=source_identity_by_id[source.source_id];row.uri=source.uri
                    row.sha256=source.sha256;row.active=True;row.last_seen_at=now

    def has_current(self, material_id: str, *, content_digest: str, pipeline_digest: str,
                    policy_digest: str | None = None,
                    stage_fingerprints: dict[str, str] | None = None) -> bool:
        with Session(self.engine) as session:
            metadata=session.get(MaterialProcessingRow,material_id)
            if metadata is None or metadata.current_content_digest!=content_digest or metadata.pipeline_digest!=pipeline_digest:return False
            # Partial results remain persisted for resume and reporting, but are
            # not a complete synchronization hit.
            if metadata.processing_status!="success":return False
            if policy_digest is not None:
                if metadata.current_policy_digest!=policy_digest:return False
                stored=(metadata.stage_states or {}).get("fingerprints",{})
                if stage_fingerprints is not None and stored.get("moderation")!=stage_fingerprints.get("moderation"):
                    return False
                if self._active_policy_digest(session)!=policy_digest:return False
                moderation=session.scalar(select(ModerationResultRow).where(
                    ModerationResultRow.material_id==material_id,ModerationResultRow.current.is_(True)))
                if moderation is None or moderation.policy_digest!=policy_digest or moderation.operation_status!="success":return False
            return True
