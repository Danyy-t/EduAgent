param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^[0-9]{8}_a[0-9]{2}$')]
    [string]$Suffix,
    [string]$PgBin = 'C:\Program Files\PostgreSQL\16\bin',
    [switch]$SmokeTest
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$primary = "eduagent_inc_$Suffix"
$destination = "eduagent_inc_dest_$Suffix"
$expectedTables = @(
    'criterion_evaluations','material_identities','material_processing','material_sources',
    'material_stage_runs','material_versions','materials','methodology_policies',
    'moderation_results','processing_runs','schema_versions','source_aliases','source_identities'
)
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$checker = Join-Path $root 'scripts\check_incremental_target.py'
$cli = Join-Path $root '.venv\Scripts\eduagent.exe'
$psql = Join-Path $PgBin 'psql.exe'
$work = Join-Path $root ".pytest-tmp\host-acceptance-$Suffix"

function Invoke-CheckedExternalProcess {
    param(
        [Parameter(Mandatory=$true)][string]$Executable,
        [Parameter(Mandatory=$true)][string[]]$Arguments,
        [Parameter(Mandatory=$true)][string]$Stage,
        [Parameter(Mandatory=$true)][string]$FailureContext
    )
    $priorPreference = $ErrorActionPreference
    try {
        # Windows PowerShell 5.1 can turn native stderr into a terminating
        # NativeCommandError under Stop. Keep the stream visible and check the
        # process exit code explicitly so failure context is not lost.
        $ErrorActionPreference = 'Continue'
        & $Executable @Arguments
        $processExit = $LASTEXITCODE
    }
    catch {
        throw "$Stage could not complete: $($_.Exception.GetType().Name). $FailureContext"
    }
    finally {
        $ErrorActionPreference = $priorPreference
    }
    if ($processExit -ne 0) {
        throw "$Stage failed with exit code $processExit. $FailureContext"
    }
}

if (-not (Test-Path -LiteralPath $python)) { throw "Project interpreter missing: $python" }
if (-not (Test-Path -LiteralPath $checker)) { throw "Read-only preflight script missing: $checker" }

if ($SmokeTest) {
    $smokeSuffix = '20991231_a99'
    $smokePrimary = "eduagent_inc_$smokeSuffix"
    $smokeDestination = "eduagent_inc_dest_$smokeSuffix"
    $smokePath = Join-Path $root '.pytest-tmp\host acceptance smoke ü\argument result.json'
    & $python $checker --primary $smokePrimary --destination $smokeDestination `
        --self-test --path-value $smokePath --result-file $smokePath
    if ($LASTEXITCODE -ne 0) { throw "PowerShell-to-Python argument smoke test failed (exit $LASTEXITCODE)." }
    $smokeResult = Get-Content -LiteralPath $smokePath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($smokeResult.primary -cne $smokePrimary -or $smokeResult.destination -cne $smokeDestination `
        -or $smokeResult.path -cne $smokePath `
        -or $smokeResult.identity_sql -cne "SELECT current_database(), current_user, current_setting('server_version_num')" `
        -or $smokeResult.schema_sql -cne 'SELECT nspname FROM pg_namespace WHERE nspname IN (:p,:d)') {
        throw 'PowerShell-to-Python smoke test detected damaged arguments or SQL literals.'
    }

    $probeSql = @"
DO `$`$
BEGIN
  IF current_database() <> 'eduagent_test' THEN
    RAISE EXCEPTION 'expected database';
  END IF;
  PERFORM '$smokePrimary';
END `$`$;
"@
    $probeSqlFile = Join-Path (Split-Path -Parent $smokePath) 'dollar quote smoke.sql'
    [System.IO.File]::WriteAllText($probeSqlFile,$probeSql,[System.Text.UTF8Encoding]::new($false))
    $savedProbeSql = Get-Content -LiteralPath $probeSqlFile -Raw -Encoding UTF8
    if ($savedProbeSql -notmatch 'DO \$\$' -or $savedProbeSql -notmatch "PERFORM '$smokePrimary';") {
        throw 'PowerShell SQL file smoke test detected damaged dollar quoting or schema-name expansion.'
    }

    $exitCodeObserved = $false
    try {
        Invoke-CheckedExternalProcess -Executable $python `
            -Arguments @($checker,'--primary',$smokePrimary,'--destination',$smokeDestination,'--self-test','--exit-code','23') `
            -Stage 'Controlled exit-code smoke test' -FailureContext 'Expected child exit code 23.'
    }
    catch {
        if ($_.Exception.Message -match 'exit code 23') { $exitCodeObserved = $true }
        else { throw }
    }
    if (-not $exitCodeObserved) { throw 'External-process exit code was not preserved (expected 23).' }

    $savedTestDsn = $env:EDUAGENT_TEST_POSTGRES_DSN
    try {
        Remove-Item Env:\EDUAGENT_TEST_POSTGRES_DSN -ErrorAction SilentlyContinue
        $missingDsnOutput = & $python $checker --primary $smokePrimary --destination $smokeDestination 2>&1
        $missingDsnExit = $LASTEXITCODE
    }
    finally {
        if ($null -ne $savedTestDsn) { $env:EDUAGENT_TEST_POSTGRES_DSN = $savedTestDsn }
    }
    if ($missingDsnExit -ne 2 -or ($missingDsnOutput -join "`n") -notmatch 'EDUAGENT_TEST_POSTGRES_DSN is not set') {
        throw 'Missing-DSN preflight did not fail with the expected controlled diagnostic.'
    }

    # Invalid paired names fail before any connection. Smoke mode never invokes
    # psql and therefore cannot issue DDL, regardless of available credentials.
    $negativeOutput = & $python $checker --primary $smokePrimary --destination 'eduagent_inc_dest_wrong' 2>&1
    $negativeExit = $LASTEXITCODE
    if ($negativeExit -ne 2 -or ($negativeOutput -join "`n") -notmatch 'Schema names must be a matched fresh pair') {
        throw 'Negative schema-pair preflight did not stop safely before DDL.'
    }
    Write-Host 'Smoke test passed: argv/SQL/dollar quoting/Unicode path, exit-code propagation, missing DSN, and negative no-DB preflight. No database or psql was used.'
    return
}

if (-not (Test-Path -LiteralPath $cli)) { throw "EduAgent CLI missing: $cli" }
if (-not (Test-Path -LiteralPath $psql)) { throw "psql.exe missing: $psql" }
if ([string]::IsNullOrWhiteSpace($env:EDUAGENT_TEST_POSTGRES_DSN)) {
    throw 'Set EDUAGENT_TEST_POSTGRES_DSN for the dedicated local test database in this PowerShell session.'
}

# Validate the restricted target without printing its DSN or password. Also
# refuse to touch either schema if it already exists.
$preflightOutput = & $python $checker --primary $primary --destination $destination 2>&1
if ($LASTEXITCODE -ne 0) { throw "Target preflight failed before DDL; no schema creation was attempted. $($preflightOutput -join ' ')" }
$env:EDUAGENT_INCREMENTAL_TEST_DSN = $env:EDUAGENT_TEST_POSTGRES_DSN
$env:EDUAGENT_INCREMENTAL_TEST_SCHEMA = $primary
$env:EDUAGENT_INCREMENTAL_DEST_SCHEMA = $destination
$env:EDUAGENT_ALLOW_INCREMENTAL_PG = 'YES'

New-Item -ItemType Directory -Force -Path $work | Out-Null
# Admin SQL contains only validated identifiers and never contains a password.
$adminSql = Join-Path $work 'create_schemas.sql'
$adminSqlText = @"
\set ON_ERROR_STOP on
DO `$`$
BEGIN
  IF current_database() <> 'eduagent_test' OR session_user <> 'postgres' THEN
    RAISE EXCEPTION 'Expected postgres admin session connected to eduagent_test';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname IN ('$primary','$destination')) THEN
    RAISE EXCEPTION 'Refusing to reuse an existing acceptance schema';
  END IF;
END `$`$;
CREATE SCHEMA $primary AUTHORIZATION postgres;
CREATE SCHEMA $destination AUTHORIZATION postgres;
GRANT USAGE, CREATE ON SCHEMA $primary TO eduagent_participant;
GRANT USAGE, CREATE ON SCHEMA $destination TO eduagent_participant;
"@
[System.IO.File]::WriteAllText($adminSql,$adminSqlText,[System.Text.UTF8Encoding]::new($false))

Write-Host "Creating fresh schemas $primary and $destination. Enter the postgres password at the psql prompt."
Invoke-CheckedExternalProcess -Executable $psql `
    -Arguments @('-X','-h','localhost','-p','5432','-U','postgres','-d','eduagent_test','-W','-v','ON_ERROR_STOP=1','-f',$adminSql) `
    -Stage 'Admin schema creation' `
    -FailureContext "One or both CREATE/GRANT statements may have committed. Inspect only '$primary' and '$destination' before retrying; no initialization was started."

$primaryConfig = Join-Path $work "$primary.yaml"
$destinationConfig = Join-Path $work "$destination.yaml"
foreach ($item in @(@{Schema=$primary;Config=$primaryConfig},@{Schema=$destination;Config=$destinationConfig})) {
    try {
        Invoke-CheckedExternalProcess -Executable $python `
            -Arguments @((Join-Path $root 'scripts\prepare_incremental_config.py'),'--schema',$item.Schema,'--output',$item.Config) `
            -Stage "Config generation for $($item.Schema)" -FailureContext 'No database operation was performed by this command.'
    }
    catch {
        if ($item.Schema -eq $primary) {
            throw "Config generation failed for $primary; both schemas exist, but no table initialization was started. No runner was launched. $($_.Exception.Message)"
        }
        throw "Config generation failed for $destination; $primary was initialized, $destination exists but remains uninitialized. No runner was launched. $($_.Exception.Message)"
    }
    try {
        Invoke-CheckedExternalProcess -Executable $cli `
            -Arguments @('db','init','--config',$item.Config) `
            -Stage "Restricted-role initialization for $($item.Schema)" -FailureContext 'Review that schema for a partial table set; no ownership finalization was run.'
    }
    catch {
        if ($item.Schema -eq $primary) {
            throw "Initialization failed for $primary and may have created a partial table set; $destination remains empty. Do not retry these schema names. No ownership finalization or runner was started. $($_.Exception.Message)"
        }
        throw "Initialization failed for $destination and may have created a partial table set; $primary was initialized. Do not retry these schema names. No ownership finalization or runner was started. $($_.Exception.Message)"
    }
}

$expectedArray = ($expectedTables | ForEach-Object { "'$_'" }) -join ','
$finishSql = Join-Path $work 'finish_schemas.sql'
$finishSqlText = @"
\set ON_ERROR_STOP on
DO `$`$
DECLARE s text; t text; actual text[]; expected text[] := ARRAY[$expectedArray];
BEGIN
  IF current_database() <> 'eduagent_test' OR session_user <> 'postgres' THEN
    RAISE EXCEPTION 'Expected postgres admin session connected to eduagent_test';
  END IF;
  FOREACH s IN ARRAY ARRAY['$primary','$destination'] LOOP
    SELECT array_agg(tablename ORDER BY tablename) INTO actual FROM pg_tables WHERE schemaname=s;
    IF actual IS DISTINCT FROM (SELECT array_agg(table_name ORDER BY table_name)
        FROM unnest(expected) AS u(table_name)) THEN
      RAISE EXCEPTION 'Unexpected table set in schema %: %',s,actual;
    END IF;
    FOREACH t IN ARRAY expected LOOP
      EXECUTE format('ALTER TABLE %I.%I OWNER TO postgres',s,t);
    END LOOP;
    EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM eduagent_participant',s);
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO eduagent_participant',s);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO eduagent_participant',s);
  END LOOP;
  IF (SELECT count(*) FROM pg_tables WHERE schemaname IN ('$primary','$destination')) <> 26 THEN
    RAISE EXCEPTION 'Expected exactly 26 tables across the two fresh schemas';
  END IF;
  IF has_database_privilege('eduagent_participant',current_database(),'CREATE')
     OR has_schema_privilege('eduagent_participant','$primary','CREATE')
     OR has_schema_privilege('eduagent_participant','$destination','CREATE') THEN
    RAISE EXCEPTION 'Participant role must not retain CREATE privileges';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='eduagent_participant'
      AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)) THEN
    RAISE EXCEPTION 'Participant role has an administrative attribute';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid
      JOIN pg_roles u ON u.oid=m.member WHERE u.rolname='eduagent_participant') THEN
    RAISE EXCEPTION 'Participant role has role memberships';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname IN ('$primary','$destination') AND tableowner <> 'postgres') THEN
    RAISE EXCEPTION 'A table is not owned by postgres';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_tables p CROSS JOIN (VALUES('SELECT'),('INSERT'),('UPDATE'),('DELETE')) v(priv)
      WHERE p.schemaname IN ('$primary','$destination')
      AND NOT has_table_privilege('eduagent_participant',format('%I.%I',p.schemaname,p.tablename),v.priv)) THEN
    RAISE EXCEPTION 'A required table DML privilege is missing';
  END IF;
END `$`$;
SELECT schemaname, count(*) AS table_count, bool_and(tableowner='postgres') AS owned_by_postgres
FROM pg_tables WHERE schemaname IN ('$primary','$destination') GROUP BY schemaname ORDER BY schemaname;
"@
try {
    [System.IO.File]::WriteAllText($finishSql,$finishSqlText,[System.Text.UTF8Encoding]::new($false))
}
catch {
    throw "Both schemas were initialized, but finalization SQL could not be written. Temporary CREATE grants remain; no ownership/DML finalization, doctor, or runner was started. Error type: $($_.Exception.GetType().Name)."
}

Write-Host 'Finalizing table owners and DML-only access. Enter the postgres password at the psql prompt.'
Invoke-CheckedExternalProcess -Executable $psql `
    -Arguments @('-X','-h','localhost','-p','5432','-U','postgres','-d','eduagent_test','-W','-v','ON_ERROR_STOP=1','-f',$finishSql) `
    -Stage 'Final schema ownership and DML-only grants' `
    -FailureContext 'The transactional DO block may have committed or rolled back; inspect these schemas before continuing. db doctor and runner were not started.'

foreach ($config in @($primaryConfig,$destinationConfig)) {
    Invoke-CheckedExternalProcess -Executable $cli `
        -Arguments @('db','doctor','--config',$config) `
        -Stage "db doctor for $config" `
        -FailureContext 'Schema creation and final DML-only grants completed; do not run the acceptance runner until both doctors pass.'
}
Write-Host "Prepared fresh DML-only schemas. Configs: $primaryConfig ; $destinationConfig"
Write-Host 'The acceptance runner was not started. Review configs, then run it explicitly when ready.'
