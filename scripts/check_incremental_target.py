"""Read-only preflight for the incremental PostgreSQL acceptance schemas."""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

IDENTITY_SQL = "SELECT current_database(), current_user, current_setting('server_version_num')"
SCHEMA_SQL = "SELECT nspname FROM pg_namespace WHERE nspname IN (:p,:d)"


class PreflightError(ValueError):
    """Safe user-facing target validation diagnostic with no connection details."""


def validate_schema_pair(primary: str, destination: str) -> None:
    match = re.fullmatch(r"eduagent_inc_(\d{8}_a\d{2})", primary)
    if not match or destination != f"eduagent_inc_dest_{match.group(1)}":
        raise PreflightError("Schema names must be a matched fresh pair ending in YYYYMMDD_aNN")


def check_target(primary: str, destination: str) -> dict[str, str]:
    validate_schema_pair(primary, destination)
    dsn = os.environ.get("EDUAGENT_TEST_POSTGRES_DSN", "").strip()
    if not dsn:
        raise PreflightError("EDUAGENT_TEST_POSTGRES_DSN is not set")
    url = make_url(dsn)
    if (url.get_backend_name() != "postgresql" or url.database != "eduagent_test"
        or (url.host or "").casefold() not in {"localhost", "127.0.0.1", "::1"}
        or url.username != "eduagent_participant"):
        raise PreflightError("Target must be loopback PostgreSQL eduagent_test/eduagent_participant")

    engine = create_engine(dsn, hide_parameters=True, connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as connection:
            database, role, version = connection.execute(text(IDENTITY_SQL)).one()
            if database != "eduagent_test" or role != "eduagent_participant":
                raise PreflightError("Connected database or role does not match the restricted target")
            existing = connection.execute(text(SCHEMA_SQL), {"p": primary, "d": destination}).scalars().all()
            if existing:
                raise PreflightError("Refusing to reuse existing schema(s): " + ", ".join(existing))
            return {"database": database, "role": role, "server_version_num": str(version)}
    finally:
        engine.dispose()


def run_self_test(primary: str, destination: str, path_value: str, result_file: Path) -> None:
    """Exercise quoting/argv/Unicode handling without importing a DB connection."""
    validate_schema_pair(primary, destination)
    if IDENTITY_SQL != "SELECT current_database(), current_user, current_setting('server_version_num')":
        raise AssertionError("identity SQL string was altered")
    if SCHEMA_SQL != "SELECT nspname FROM pg_namespace WHERE nspname IN (:p,:d)":
        raise AssertionError("schema SQL string was altered")
    result_file.parent.mkdir(parents=True, exist_ok=True)
    result_file.write_text(json.dumps({"primary": primary, "destination": destination,
        "path": path_value, "identity_sql": IDENTITY_SQL, "schema_sql": SCHEMA_SQL},
        ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--primary", required=True)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--self-test", action="store_true", help="No-DB argument/quoting smoke test")
    parser.add_argument("--path-value", default="", help="Opaque value used only by --self-test")
    parser.add_argument("--result-file", type=Path, help="JSON output used only by --self-test")
    parser.add_argument("--exit-code", type=int, help="Return a controlled code for shell smoke tests")
    args = parser.parse_args(argv)
    try:
        if args.self_test:
            if args.exit_code is not None:
                return args.exit_code
            if args.result_file is None:
                raise PreflightError("--result-file is required for --self-test")
            run_self_test(args.primary, args.destination, args.path_value, args.result_file)
            return 0
        if args.exit_code is not None or args.result_file is not None or args.path_value:
            raise PreflightError("Smoke-test options require --self-test")
        details = check_target(args.primary, args.destination)
        print(json.dumps({"status": "ready_for_schema_creation", **details}, ensure_ascii=False))
        return 0
    except PreflightError as exc:
        print(f"Preflight failed: {type(exc).__name__}: {exc}")
        return 2
    except Exception as exc:
        # Never echo a SQLAlchemy exception: it may include the URL/credentials.
        # Keep the safe diagnostic on stdout so PowerShell 5.1 can check the
        # non-zero process exit without a terminating NativeCommandError.
        print(f"Preflight failed; connection details withheld ({type(exc).__name__}).")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
