"""Opt-in real PostgreSQL checks; never read the application's storage DSN."""
from __future__ import annotations

import os
import multiprocessing
import time
import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, MaterialAnalysisResult
from eduagent.storage.postgres import (MaterialVersionRow, PostgresRepository, ProcessingRunRow,
    StorageBusyError)


def _hold_advisory_lock(status_pipe, release):
    """Spawn-safe worker that reports stage and failures to its parent."""
    repo=None;lock=None
    try:
        from eduagent.storage.postgres import PostgresRepository
        status_pipe.send({"stage":"connecting"})
        repo=PostgresRepository(os.environ["EDUAGENT_TEST_POSTGRES_DSN"],
            schema=os.environ.get("EDUAGENT_TEST_POSTGRES_SCHEMA","eduagent"))
        lock=repo.acquire_sync_lock()
        # SQLAlchemy's logical autobegin state is not server transaction state
        # under DBAPI AUTOCOMMIT. Let the parent inspect pg_stat_activity.
        backend_pid=int(lock.connection.scalar(text("SELECT pg_backend_pid()")))
        status_pipe.send({"stage":"ready","backend_pid":backend_pid})
        if not release.wait(15):
            raise TimeoutError("parent did not release lock worker within bound")
    except BaseException as exc:
        try:
            from eduagent.storage.postgres import safe_database_error
            status_pipe.send({"stage":"error","error_type":type(exc).__name__,
                "error":safe_database_error(exc,os.environ.get("EDUAGENT_TEST_POSTGRES_DSN"))})
        except Exception:
            pass
        raise
    finally:
        if lock is not None:lock.release()
        if repo is not None:repo.close()
        status_pipe.close()


def _wait_for_lock_worker(pipe, process, timeout_seconds: float) -> dict:
    deadline=time.monotonic()+timeout_seconds
    last_stage="not_started"
    while time.monotonic()<deadline:
        if not pipe.poll(min(0.25,max(0,deadline-time.monotonic()))):
            if process.exitcode is not None:
                pytest.fail(f"lock worker exited before ready; exitcode={process.exitcode}; last_stage={last_stage}")
            continue
        message=pipe.recv();last_stage=message.get("stage","unknown")
        if last_stage=="error":
            pytest.fail(f"lock worker failed at {message.get('stage')}: "
                f"{message.get('error_type')}: {message.get('error')}")
        if last_stage=="ready":
            return message
    process.join(0.2)
    pytest.fail(f"lock worker did not report ready within {timeout_seconds}s; "
        f"exitcode={process.exitcode}; last_stage={last_stage}")


@pytest.fixture(scope="session")
def pg_repo():
    dsn=os.environ.get("EDUAGENT_TEST_POSTGRES_DSN","").strip()
    if not dsn:
        pytest.skip("EDUAGENT_TEST_POSTGRES_DSN is unset; real PostgreSQL acceptance was not run")
    url=make_url(dsn)
    if url.get_backend_name()!="postgresql":
        pytest.fail("Safety guard: integration tests require a real PostgreSQL dialect")
    if url.database!="eduagent_test":
        pytest.fail("Safety guard: integration tests only connect to database eduagent_test")
    if (url.host or "").lower() not in {"localhost","127.0.0.1","::1"}:
        pytest.fail("Safety guard: integration tests only connect to loopback PostgreSQL")
    if url.username!="eduagent_participant":
        pytest.fail("Safety guard: integration tests require the restricted eduagent_participant role")
    schema=os.environ.get("EDUAGENT_TEST_POSTGRES_SCHEMA","eduagent")
    incremental=os.environ.get("EDUAGENT_INCREMENTAL_ACCEPTANCE") == "1"
    if schema!="eduagent" and not (incremental and schema.startswith("eduagent_inc_") and len(schema)<=63):
        pytest.fail("Safety guard: non-default schema requires explicit incremental acceptance opt-in and eduagent_inc_ prefix")
    repo=PostgresRepository(dsn,schema=schema)
    state=repo.schema_state()
    if state["state"]=="missing_schema":
        pytest.fail("Test schema eduagent must be provisioned by the administrator; tests never create schemas")
    if state["state"]=="empty":
        repo.initialize()
    repo.require_initialized()
    yield repo
    repo.close()


def test_postgres_schema_privileges_and_read_only_diagnostics(pg_repo):
    report=pg_repo.diagnose()
    assert report["database"]=="eduagent_test"
    assert report["user"]=="eduagent_participant"
    assert report["schema"]==os.environ.get("EDUAGENT_TEST_POSTGRES_SCHEMA","eduagent")
    assert report["schema_exists"] and report["schema_usage"]
    assert report["schema_state"]["state"]=="compatible"
    assert report["database_connect"] is True
    assert report["database_create_schema"] is False
    assert not any(report["role_attributes"].values())
    # role_memberships means effective memberships in *other* roles. The
    # current role is excluded; otherwise pg_has_role(..., 'MEMBER') includes
    # the current role itself and falsely reports an extra membership.
    assert "eduagent_participant" not in report["role_memberships"]
    assert report["role_memberships"] == []
    assert report["table_privileges"] and all(
        value["can_select"] and value["can_insert"] and value["can_update"]
        for value in report["table_privileges"].values())
    expected=os.environ.get("EDUAGENT_TEST_SCHEMA_CREATE_EXPECTED")
    if expected is not None:
        assert report["schema_create"] is (expected.strip().lower()=="true")
    # On a compatible schema initialize is a read/check-only no-op, even when
    # the current role lacks CREATE inside the schema.
    assert pg_repo.initialize()["state"]=="compatible"


def test_postgres_unicode_all_analytical_fields_versions_and_reconnect(pg_repo):
    material_id=f"host-test-{uuid.uuid4()}"
    run_id=pg_repo.start_run()
    record=AnalyticalRecord(id=material_id,subject="Математика",topic="Проверка PostgreSQL",
        content="Русский Unicode-текст; списки и NULL сохраняются отдельно.",
        annotation="Тестовая техническая запись.",media_description="",lesson_type="theory",
        key_concepts=["линейная регрессия"],prerequisites=[],learning_outcomes=["проверить хранение"],
        difficulty="basic",moderation_status="pending",moderation_score=None,
        previous_ids=[],next_ids=[],is_generated=False)
    from datetime import datetime, timezone
    now=datetime.now(timezone.utc)
    result=MaterialAnalysisResult(record=record,metadata=AnalysisMetadata(material_id=material_id,
        source_ids=["host-test-source"],input_digest="1"*64,model="host-test-no-llm",
        status="success",started_at=now,finished_at=now,duration_seconds=0))
    pg_repo.store_analysis(result,content_digest="2"*64,pipeline_digest="host-test",
        source_fingerprints=[{"source_id":"host-test-source","sha256":"3"*64}],run_id=run_id,
        stage_states={"analysis":"success"},coverage={"text":"complete"},
        provenance={"test_fixture":True})
    # A duplicate content version violates the real PostgreSQL unique constraint;
    # rollback leaves the already committed material/version untouched.
    with Session(pg_repo.engine) as session:
        session.add(MaterialVersionRow(version_id=str(uuid.uuid4()),material_id=material_id,
            content_digest="2"*64,analytical_record=record.model_dump(mode="json"),
            source_fingerprints=[],created_at=now,is_current=False))
        with pytest.raises(IntegrityError) as exc_info:
            session.flush()
        assert exc_info.value.orig.sqlstate == "23505"
        assert exc_info.value.orig.diag.constraint_name == "uq_material_content_version"
        session.rollback()
    assert pg_repo.current_record(material_id)["content"]==record.content
    with Session(pg_repo.engine) as session:
        assert session.scalar(select(func.count()).select_from(MaterialVersionRow).where(
            MaterialVersionRow.material_id==material_id,
            MaterialVersionRow.content_digest=="2"*64))==1
    # A CHECK-constraint violation rolls back the whole transaction.
    # Keep the identifier within processing_runs.run_id VARCHAR(36), so the
    # only intentional violation is ck_processing_run_status.
    bad_run=str(uuid.uuid4())
    with Session(pg_repo.engine) as session:
        session.add(ProcessingRunRow(run_id=bad_run,status="invalid",started_at=now,
            summary={},errors=[]))
        with pytest.raises(IntegrityError) as exc_info:
            session.flush()
        assert exc_info.value.orig.sqlstate == "23514"
        assert exc_info.value.orig.diag.constraint_name == "ck_processing_run_status"
        session.rollback()
    with Session(pg_repo.engine) as session:
        assert session.scalar(select(func.count()).select_from(ProcessingRunRow).where(
            ProcessingRunRow.run_id==bad_run))==0
    assert pg_repo.current_record(material_id)["content"]==record.content
    # An edit creates a second version on the same logical material ID; replaying
    # that digest updates the existing version instead of duplicating it.
    edited=record.model_copy(update={"content":"Обновлённая версия текста."})
    edited_result=MaterialAnalysisResult(record=edited,metadata=result.metadata)
    assert pg_repo.store_analysis(edited_result,content_digest="4"*64,pipeline_digest="host-test",
        source_fingerprints=[{"source_id":"host-test-source","sha256":"5"*64}],run_id=run_id,
        stage_states={"analysis":"success"},coverage={"text":"complete"},
        provenance={"test_fixture":True}) is True
    assert pg_repo.store_analysis(edited_result,content_digest="4"*64,pipeline_digest="host-test",
        source_fingerprints=[{"source_id":"host-test-source","sha256":"5"*64}],run_id=run_id,
        stage_states={"analysis":"success"},coverage={"text":"complete"},
        provenance={"test_fixture":True}) is False
    # A new repository instance proves persistence is not a session-local result.
    check=PostgresRepository(os.environ["EDUAGENT_TEST_POSTGRES_DSN"],
        schema=os.environ.get("EDUAGENT_TEST_POSTGRES_SCHEMA","eduagent"))
    try:
        saved=check.current_record(material_id)
        assert saved is not None and saved["subject"]=="Математика"
        assert saved["content"]=="Обновлённая версия текста."
        assert saved["key_concepts"]==["линейная регрессия"]
        assert saved["moderation_score"] is None and saved["is_generated"] is False
        assert len(check.export_snapshot()["tables"]["material_versions"])>=1
    finally:check.close()


def test_postgres_sync_lock_rejects_second_writer_and_releases(pg_repo):
    lock=pg_repo.acquire_sync_lock()
    try:
        with pytest.raises(StorageBusyError):
            pg_repo.acquire_sync_lock()
    finally:
        lock.release()
    second=pg_repo.acquire_sync_lock();second.release()


def test_postgres_diagnostic_does_not_expose_dsn_password(pg_repo):
    report=str(pg_repo.diagnose())
    password=make_url(os.environ["EDUAGENT_TEST_POSTGRES_DSN"]).password
    assert not password or password not in report


def test_postgres_foreign_key_violation_rolls_back(pg_repo):
    from datetime import datetime, timezone
    version_id=str(uuid.uuid4())
    material_id=f"fk-missing-{uuid.uuid4()}"
    row=MaterialVersionRow(version_id=version_id,material_id=material_id,
        content_digest="a"*64,analytical_record={"test":True},source_fingerprints=[],
        created_at=datetime.now(timezone.utc),is_current=False)
    with Session(pg_repo.engine) as session:
        session.add(row)
        with pytest.raises(IntegrityError) as exc_info:
            session.flush()
        assert exc_info.value.orig.sqlstate=="23503"
        assert exc_info.value.orig.diag.constraint_name=="material_versions_material_id_fkey"
        session.rollback()
    with Session(pg_repo.engine) as session:
        assert session.get(MaterialVersionRow,version_id) is None
        # The deliberately missing parent remains absent; the failed child did
        # not disturb previously committed material/version rows.
        assert session.scalar(select(func.count()).select_from(MaterialVersionRow).where(
            MaterialVersionRow.material_id==material_id))==0
    valid_run=pg_repo.start_run()
    pg_repo.finish_run(valid_run,"success",{"after_fk_rollback":True})


def test_postgres_advisory_lock_is_shared_across_processes(pg_repo):
    context=multiprocessing.get_context("spawn")
    parent_pipe,worker_pipe=context.Pipe(duplex=False);release=context.Event()
    process=context.Process(target=_hold_advisory_lock,args=(worker_pipe,release))
    process.start()
    worker_pipe.close()
    try:
        message=_wait_for_lock_worker(parent_pipe,process,15)
        with pg_repo.engine.connect() as observer:
            state=observer.execute(text("SELECT state, xact_start FROM pg_stat_activity WHERE pid=:pid"),
                {"pid":message["backend_pid"]}).mappings().one()
        assert state["state"]=="idle" and state["xact_start"] is None, state
        with pytest.raises(StorageBusyError):
            pg_repo.acquire_sync_lock()
        release.set();process.join(15)
        assert process.exitcode==0
        lock=pg_repo.acquire_sync_lock();lock.release()
    finally:
        release.set()
        if process.is_alive():process.terminate();process.join(5)
        parent_pipe.close()

    crashed_parent,crashed_worker=context.Pipe(duplex=False);never_release=context.Event()
    crashed=context.Process(target=_hold_advisory_lock,args=(crashed_worker,never_release))
    crashed.start()
    crashed_worker.close()
    try:
        message=_wait_for_lock_worker(crashed_parent,crashed,15)
        crashed.terminate();crashed.join(10)
        assert not crashed.is_alive()
        deadline=time.monotonic()+10
        acquired=None
        while time.monotonic()<deadline:
            try:
                acquired=pg_repo.acquire_sync_lock();break
            except StorageBusyError:
                # Bounded event wait provides a deterministic poll cadence; no
                # unbounded/synchronization-by-sleep behavior.
                never_release.wait(0.1)
        assert acquired is not None,"server session did not release advisory lock after worker termination"
        acquired.release()
    finally:
        if crashed.is_alive():crashed.terminate();crashed.join(5)
        crashed_parent.close()
