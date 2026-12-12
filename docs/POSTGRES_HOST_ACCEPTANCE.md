# PostgreSQL host acceptance — Windows 10/11, PostgreSQL 16 x64

This is a **home test stand**, not contest credentials. Do not point the tests at a participant/contest database. EduAgent never installs PostgreSQL, creates a database/role, drops objects, or provisions extensions.

## 1. Test stand

Expected values:

| Setting | Value |
|---|---|
| Server / port | `localhost:5432` |
| Database | `eduagent_test` |
| Schema | `eduagent` |
| Administrator | `postgres` |
| Restricted application user | `eduagent_participant` |

Open PowerShell and confirm the server, client, and readiness probe are available:

```powershell
Get-Service *postgres*
$pgBin = 'C:\Program Files\PostgreSQL\16\bin'
& "$pgBin\psql.exe" --version
& "$pgBin\pg_isready.exe" -h localhost -p 5432
```

Connect as administrator; `-W` forces an interactive password prompt:

```powershell
& "$pgBin\psql.exe" -X -h localhost -p 5432 -U postgres -d postgres -W
```

At the `psql` prompt, run this in the administrative `postgres` database. It affects only the named test database and role. `\password` prompts interactively; no password is embedded in SQL or shell history.

```sql
DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'eduagent_participant') THEN
    CREATE ROLE eduagent_participant LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
  END IF;
END
$do$;
ALTER ROLE eduagent_participant WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
\password eduagent_participant
SELECT 'CREATE DATABASE eduagent_test OWNER postgres'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'eduagent_test')
\gexec
REVOKE CREATE ON DATABASE eduagent_test FROM PUBLIC;
REVOKE CREATE ON DATABASE eduagent_test FROM eduagent_participant;
GRANT CONNECT ON DATABASE eduagent_test TO eduagent_participant;
```

Verify the existing database owner is `postgres`; stop if it is not the expected test DB. Connect to it as administrator with `\connect eduagent_test`, then provision the schema under the administrator and grant table-creation rights **inside this schema only**:

```sql
CREATE SCHEMA IF NOT EXISTS eduagent AUTHORIZATION postgres;
ALTER SCHEMA eduagent OWNER TO postgres;
GRANT USAGE, CREATE ON SCHEMA eduagent TO eduagent_participant;
```

PostgreSQL privileges may be inherited. Verify the effective attributes and database/schema grants; do not rely only on `\du`:

```sql
SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
FROM pg_roles WHERE rolname = 'eduagent_participant';
SELECT has_database_privilege('eduagent_participant','eduagent_test','CONNECT') AS can_connect,
       has_database_privilege('eduagent_participant','eduagent_test','CREATE') AS can_create_database_objects;
SELECT has_schema_privilege('eduagent_participant','eduagent','USAGE') AS can_use_schema,
       has_schema_privilege('eduagent_participant','eduagent','CREATE') AS can_create_tables;
SELECT r.rolname AS effective_member_role
FROM pg_roles AS r
WHERE r.oid <> (SELECT oid FROM pg_roles WHERE rolname = 'eduagent_participant')
  AND pg_has_role('eduagent_participant', r.oid, 'MEMBER');
```

Required assertions: role privileges shown above are false except LOGIN (not shown); CONNECT and schema USAGE/CREATE are true; database CREATE is false; effective membership query is empty. In `db doctor`, `role_memberships` lists effective direct or transitive memberships in roles other than the current login role; it excludes the current role itself. The effective `has_*_privilege` calls include membership and PUBLIC grants. Review/revoke unexpected memberships or PUBLIC grants before continuing.

Verify the restricted user can connect:

```powershell
& "$pgBin\psql.exe" -X -h localhost -p 5432 -U eduagent_participant -d eduagent_test -W
```

At the participant `psql` prompt:

```sql
SELECT current_database(), current_user,
       has_database_privilege(current_user, current_database(), 'CONNECT') AS can_connect,
       has_database_privilege(current_user, current_database(), 'CREATE') AS can_create_at_database;
SELECT has_schema_privilege(current_user, 'eduagent', 'USAGE') AS can_use_schema,
       has_schema_privilege(current_user, 'eduagent', 'CREATE') AS can_create_tables;
\q
```

## 2. Configure and initialize from EduAgent

From the project directory, enter a process-only password prompt and construct the DSN in memory, so the password is not typed into a shell command/history. This variable is the only DSN used by the app; integration tests use a separate variable.

```powershell
# Выполняйте команды из корня распакованного проекта.
$pgSecure = Read-Host 'Password for eduagent_participant' -AsSecureString
$pgPtr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($pgSecure)
try {
    $pgPlain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pgPtr)
    $pgEncoded = [Uri]::EscapeDataString($pgPlain)
    $env:EDUAGENT_STORAGE_DSN = "postgresql+psycopg://eduagent_participant:$pgEncoded@localhost:5432/eduagent_test"
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pgPtr)
    Remove-Variable pgPlain,pgEncoded,pgSecure -ErrorAction SilentlyContinue
}
uv sync --locked --extra documents --extra local-ai --extra asr --extra test --extra postgres
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
$ffmpegCmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
$ffprobeCmd = Get-Command ffprobe -ErrorAction SilentlyContinue
if ($ffmpegCmd) { $env:EDUAGENT_FFMPEG = $ffmpegCmd.Source }
if ($ffprobeCmd) { $env:EDUAGENT_FFPROBE = $ffprobeCmd.Source }
Write-Output "FFmpeg found: $([bool]$ffmpegCmd); FFprobe found: $([bool]$ffprobeCmd)"
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe db doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe db init --config configs\local.yaml
.\.venv\Scripts\eduagent.exe db status --config configs\local.yaml
```

Run the `db init` command once more after `db status`; it should again return schema v1 as compatible and leave the table counts unchanged. Stop after any nonzero `$LASTEXITCODE` and resolve that diagnostic before moving to tests.

`db doctor` before init must report PostgreSQL 16, database `eduagent_test`, user `eduagent_participant`, schema `eduagent`, CONNECT, database CREATE false, and schema USAGE/CREATE true. It can report `schema_state=empty` and `can_initialize_existing_schema=true`; it performs no DDL. `db init` creates tables inside that existing schema and is idempotent. Run `db init` twice; the second run must report compatible v1. Standard participant operation leaves `storage.allow_schema_create: false`.

Run host integration tests only after this explicit setup:

```powershell
$env:EDUAGENT_TEST_POSTGRES_DSN = $env:EDUAGENT_STORAGE_DSN
$env:EDUAGENT_TEST_POSTGRES_SCHEMA = 'eduagent'
$env:EDUAGENT_TEST_SCHEMA_CREATE_EXPECTED = 'true'
.\.venv\Scripts\python.exe -m pytest tests\integration\test_postgres_host.py -v --basetemp .pytest-tmp\v041-pg-create
```

The test fixture refuses any target except database `eduagent_test`, schema `eduagent`, loopback host, and login `eduagent_participant`; it never uses `EDUAGENT_STORAGE_DSN` by itself and never creates a schema. It leaves UUID-keyed test rows in this disposable database. Repeated runs are supported and add new rows. Do not set `EDUAGENT_TEST_POSTGRES_DSN` to contest credentials.

### What the four PostgreSQL tests actually check

| Test | Database objects/data and guarantees | Rights / repeatability |
|---|---|---|
| `test_postgres_schema_privileges_and_read_only_diagnostics` | Real server/schema version and effective role/database/schema/table privileges; calls `initialize()` once against a compatible schema to verify the idempotent no-op path. | CONNECT, schema USAGE, SELECT on schema marker/catalogs; optionally checks `schema_create` against `EDUAGENT_TEST_SCHEMA_CREATE_EXPECTED`. No material rows. Repeatable. |
| `test_postgres_unicode_all_analytical_fields_versions_and_reconnect` | Writes synthetic `host-test-<uuid>` record, run/provenance/version JSON, checks Russian text, arrays, nullable score, CHECK/unique violations with rollback, same `material_id` across content change, and no duplicate version on replay; reads through a second repository connection. | SELECT/INSERT/UPDATE on EduAgent tables plus schema USAGE. Repeatable; each run adds new UUID rows. No LLM. |
| `test_postgres_sync_lock_rejects_second_writer_and_releases` | Holds a session advisory lock on one checked-out connection, confirms a second session is rejected, releases it, and confirms reacquisition. | PostgreSQL connection only. No table DML beyond the session fixture's schema check. Same-process two-session lock behavior; not a multi-process sync test. |
| `test_postgres_diagnostic_does_not_expose_dsn_password` | Ensures the read-only diagnostics report contains no configured password. | SELECT/catalog grants; no writes. Repeatable. |

All four use the real psycopg/PostgreSQL dialect when enabled; the fixture rejects SQLite and non-loopback hosts. They do not run `sync`, material extraction, inference, moderation, or actual incremental D12 pipeline scenarios. `schema_state()` additionally inspects reflected PostgreSQL columns/types, PK/FK/unique/check constraints and schema marker. The database-level CREATE denial and schema-table creation path are exercised by the setup commands before the test run; the second run after ownership transfer exercises compatible DML-only access.

## 3. DML-only existing-table scenario

To verify preinitialized compatible tables without DDL rights, run the first suite, then connect as `postgres` to this dedicated test database. Reassign objects created by the participant to the administrator (only this disposable database), remove schema CREATE, and grant DML:

```sql
REASSIGN OWNED BY eduagent_participant TO postgres;
ALTER SCHEMA eduagent OWNER TO postgres;
REVOKE CREATE ON SCHEMA eduagent FROM eduagent_participant;
GRANT USAGE ON SCHEMA eduagent TO eduagent_participant;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA eduagent TO eduagent_participant;
```

For future tables set default privileges for the role that creates them, if that role is not `eduagent_participant`:

```sql
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA eduagent
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO eduagent_participant;
```

Set `$env:EDUAGENT_TEST_SCHEMA_CREATE_EXPECTED = 'false'` and repeat checks:

```powershell
.\.venv\Scripts\eduagent.exe db doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe db status --config configs\local.yaml
.\.venv\Scripts\python.exe -m pytest tests\integration\test_postgres_host.py -v --basetemp .pytest-tmp\v041-pg-dml
```

Doctor should report compatible schema v1, `can_use_existing=true`, schema CREATE false, and table DML rights. The integration suite invokes `initialize()` on the compatible schema (which must do no DDL) and verifies DML. `db init` is not needed in this second phase. The app does not require database CREATE, CREATE ROLE, superuser, extension privileges, or table DDL rights in this mode.

## 4. Data checks

Do not run `eduagent sync` or invoke an LLM in this Storage acceptance. The suite uses synthetic technical rows and no competition materials. After its run, verify the schema, constraints, and test rows:

```sql
SELECT version, count(*) FROM eduagent.schema_versions GROUP BY version;
SELECT table_name FROM information_schema.tables
WHERE table_schema = 'eduagent' AND table_type = 'BASE TABLE' ORDER BY table_name;
SELECT conrelid::regclass AS table_name, conname, contype
FROM pg_constraint WHERE connamespace = 'eduagent'::regnamespace ORDER BY 1, 2;
SELECT moderation_status, count(*) FROM eduagent.materials GROUP BY moderation_status ORDER BY 1;
SELECT count(*) AS host_test_materials FROM eduagent.materials WHERE id LIKE 'host-test-%';
SELECT count(*) AS duplicate_current_versions
FROM (SELECT material_id, count(*) FROM eduagent.material_versions
      WHERE is_current GROUP BY material_id HAVING count(*) > 1) duplicates;
SELECT material_id, count(*) AS versions FROM eduagent.material_versions GROUP BY material_id ORDER BY 1;
SELECT status, count(*) FROM eduagent.processing_runs GROUP BY status ORDER BY 1;
```

The duplicate-current-versions query must return zero. Run `db export --config configs/local.yaml --output results\eduagent_test_snapshot.json` and optionally import that full versioned snapshot into a separate test schema/database using `db import`; a bare analytical JSON file is not a storage snapshot and is rejected.

## 5. Failure diagnosis and cleanup

- Connection refused: check the PostgreSQL Windows service, port, `listen_addresses`, and `pg_hba.conf`.
- Authentication failure: reset only the test role password with `\password eduagent_participant`; avoid putting it in the command line.
- Missing CONNECT: grant CONNECT on the test database.
- Missing schema USAGE/CREATE: provision grants only on schema `eduagent`; database-level CREATE is not needed.
- Existing compatible tables but missing DML: grant the minimal table privileges and rerun `db doctor`.
- `incompatible`/partial schema: stop; do not autoupgrade. Use a new disposable test database/schema or obtain a reviewed migration separately.
- SSL/host-specific connection options: keep server-provided SSL parameters; EduAgent does not force `sslmode=disable`.

Cleanup is optional. Only after verifying the exact database name and that it is the disposable home test DB, close clients and use PostgreSQL's normal `DROP DATABASE eduagent_test` (without `CASCADE`) from another database. Never run cleanup against a contest database. There are no cleanup commands in EduAgent.

## 6. Contest-server differences and acceptance boundary

The home stand does not establish contest host, SSL, server version, schema ownership, exact participant grants, or firewall behavior. At the event, use the supplied DSN/SSL settings, run read-only `db doctor`, and coordinate schema/table provisioning if the participant has no DDL rights. v0.4.1 is not host-accepted until this real PostgreSQL procedure passes under the intended restricted role. SQLite tests are not PostgreSQL acceptance.
