# Incremental PostgreSQL Host Acceptance — v0.4.3 / v0.4.4

## Final v0.4 host acceptance — passed

Run `8fa47efc-0d89-4b82-8022-9df5b3865120` on PostgreSQL 16.16, database `eduagent_test`, restricted role `eduagent_participant`, source schema `eduagent_inc_20261212_a04`, destination `eduagent_inc_dest_20261212_a04`. Both schemas were fresh; preparation verified 26 tables, postgres ownership, DML-only access and no administrative role memberships.

**Overall passed, exit 0. S01–S15 passed (15/15), all 15 SQL assertions passed with 0 violations, no blocked/not_run scenarios, and `real_ollama_requests=0`.** Runner suite counts: 5 passed, 0 failed, 0 skipped over three component suites. S02 recorded four extraction cache hits, zero misses and zero analysis/moderation calls.

Full host pytest report `results/final-v04-host-20261212-043332.junit.xml`: **186 passed, 1 skipped, 0 failed, 7 warnings in 35.71 s**. Its sole skip was the separate opt-in incremental test; the standalone S01–S15 runner had already passed. This is expected isolation, not an outstanding PostgreSQL gate.

Final artifacts: `results/incremental_host_acceptance/8fa47efc-0d89-4b82-8022-9df5b3865120.json`, `.scenarios.json`, and `.junit.xml`. Do not rerun this suite against populated a04 schemas. Keep a01–a04 and prior evidence intact.

## Historical: v0.4.6 stable-identity failure before a04

The latest immutable host run is `279251b5-1685-47e8-acad-75bb6776c1e2` on PostgreSQL 16.16 using `eduagent_inc_20261212_a03` and `eduagent_inc_dest_20261212_a03`. Helper prepared 26 tables, postgres ownership, and DML-only access. The overall run exited 1.

JSON statuses: S01–S05 passed; S06 failed; S07–S12 blocked; S13 passed; S14 not_run; S15 passed. Thus 7 scenarios passed, 1 failed, 6 blocked, and 1 was not run. The runner's pytest `test_counts` is 3 passed, 1 failed, 0 skipped, 4 total because it includes a separate local S01 contract test; the combined host S01–S12 test case failed at S06. S13 passed (2.96 s) and S15 passed (0.94 s). The report duration was 11.797 s. Preserve all run artifacts unchanged.

S06's `StopIteration` came from the acceptance test selecting the known Topic B by mutable semantic topic prefix. The post-copy sync artifact shows a successful run: 6 files, 1 changed/processed, 0 failed, 3 approved decisions. Topic B retained material ID `1ee90202-f1db-491e-a7ef-daf4e9039116` and the `Topic B` group key, but its derived topic changed to the first line of the lexically earlier worksheet copy. The failure is therefore the test's unstable selector; the report provides no evidence of sync/moderation failure. No production identity algorithm was changed. The host workspace did not provide an explicitly available DSN for read-only inspection after failure; persistent identities were then replay-checked on the local backend.

The shared function `_run_incremental_scenario_sequence` now runs the same S01–S12 and S14 fixtures, typed AI doubles, real `sync_sources` orchestration, repository calls, and assertions with PostgreSQL or SQLite. Only target preflight and the separate S14 destination adapter differ. Stable IDs are captured from S01 material identities and used by later scenarios. S06 asserts original URI identity, distinct copy identity, active source membership, unchanged material ID, one new version, retained moderation history, and current approved selection. S04/S10 check moderation observations from the current scenario only. S06 failure reports include last run summary, material/group identity, sources and aliases, versions, moderation rows, current state, and approved IDs.

The real SQLite replay passed **S01–S12 and S14 (13/13)**, 17 source scans, 0 errors. Its report is `.pytest-tmp/v046-full-final/test_incremental_acceptance_s00/sqlite-scenario-replay.json`. This checks the behavioral sequence against production repository and sync code; it is not PostgreSQL acceptance. S13/S15 remain PostgreSQL-only. S14 now uses the same snapshot assertions on the source and an isolated SQLite destination during this replay.

At the time of this historical a03 failure, the next run required a04. That follow-up has now passed; retain the old a03 failure report as immutable history.

## v0.4.4 correction status

The first real host run is historical and remains failed: run `36e6731b-48b8-4129-a724-e52d0fd18894`, exit 1; S01 failed, S02–S12 blocked, S13 failed, S14 not_run, S15 passed. Its S01 fixture used `analysis.source_ids` although the production result contract stores source IDs at `analysis.metadata.source_ids`. S13 treated SQLAlchemy `Connection.in_transaction()` as server transaction evidence despite AUTOCOMMIT; the corrected test observes the owning backend in `pg_stat_activity` from an independent connection. These fixes have not yet been rerun on the user's PostgreSQL host.

The helper `scripts/prepare_incremental_schemas.ps1` prepares two new empty schemas without touching the old `a01` schemas. Do not mark v0.4.4 or D12 accepted until a fresh complete S01–S15 runner returns exit 0.

## Scope and evidence boundary

The opt-in runner executes real `sync_sources` orchestration, inventory, hashing, grouping, extraction, identity resolution, repository transactions, PostgreSQL persistence, snapshots, and SQL invariants. Only costly enrichment, analysis, policy extraction, and moderation are replaced with deterministic Pydantic test doubles that derive outputs from extracted input. A fail-fast provider guard forbids Ollama; expected real inference calls are zero.

S01–S12 and S14 are implemented in `tests/integration/test_postgres_incremental.py`; S13 and S15 remain in `tests/integration/test_postgres_host.py`. `scripts/run_incremental_acceptance.py` validates targets before it starts pytest, combines scenario JSON and JUnit results, and exits 0 only if every S01–S15 passed and SQL invariants passed. It never uses `EDUAGENT_STORAGE_DSN` and never cleans schemas.

This sandbox has no configured PostgreSQL DSN, so actual host acceptance is still pending. Local pytest skips real PostgreSQL integration checks when the explicit opt-in DSN is absent. Do not treat those skips as host acceptance.

The earlier partial subset (S13/S15 only) is historical. The user's v0.4.2 PostgreSQL host evidence remains separately reported: PostgreSQL 16.16; Phase A 4/4, Phase B 4/4, host pytest 165 passed, 0 failed, 0 skipped, 7 warnings. It does not by itself establish D12 incremental-sync acceptance.

## Scenario map

| ID | Coverage |
|---|---|
| S01 | First production sync; 16 analytical fields, identities, provenance, stages, policy, moderation, evaluations, and methodology exclusion |
| S02 | Real repeat inventory; stable source/material IDs, no new versions or expensive agent calls, new run |
| S03 | One additional grouped TXT material and version |
| S04 | In-place edit; stable logical/source identity, new digest/version, old history retained, stale approval invalidated |
| S05 | Unambiguous rename; stable persistent source identity, URI alias history, no content version; path-derived `source_id` is reported separately |
| S06 | Earlier-sorting identical copy; original identity remains assigned to its URI, copy gets another identity |
| S07 | Two equal-digest sources moved to new URIs; ambiguous candidates stay distinct and replay deterministically |
| S08 | Delete/deactivate with history retained; generated row remains active |
| S09 | Two separate DOCX lessons share identical embedded image bytes; provenance remains separate; unavailable root produces partial scan without identity/membership/version mutation |
| S10 | Methodology-only change; new policy, moderation re-run, no material analysis/version churn, old decisions retained but non-current |
| S11 | One deterministic analysis failure with another material processed; old text/history retained, no old approval; retry recovers |
| S12 | Controlled `KeyboardInterrupt` after a prior material checkpoint; run marked cancelled and resumed. This is controlled interruption/resume, not forced process-crash recovery |
| S13 | Existing cross-process repository advisory-lock contention, release, and worker termination |
| S14 | Full snapshot export and import to a separate initially empty PostgreSQL schema; exact table-content round-trip, idempotent second import, incompatible version rejected |
| S15 | Real PostgreSQL FK SQLSTATE 23503, expected constraint, rollback, and a later valid write |

S13 validates the repository lock directly; it does not claim that a child process was killed while executing the complete production sync. S12 is deliberately reported as controlled interruption, not crash recovery.

## Safe host prerequisites and fresh schema preparation

Preserve all previous schemas/reports: `a01`, `a02`, and `a03`. The helper checks that both requested names do not exist, verifies loopback `eduagent_test` / `eduagent_participant`, and provisions only the two new schemas. It prompts interactively for the `postgres` password through `psql -W`; the password is not stored in files or emitted.

Run in PowerShell from the project root after setting `EDUAGENT_TEST_POSTGRES_DSN` in the current session:

```powershell
.\scripts\prepare_incremental_schemas.ps1 -Suffix 20261212_a04
```

The helper initializes 13 tables per schema with the restricted participant role, then uses narrowly scoped admin SQL to transfer only those 26 tables to `postgres`, revoke temporary schema CREATE, grant schema USAGE and table DML, and verify owners, role attributes/memberships, grants, and exact table counts. It runs `eduagent db doctor` on both configs and stops at the first failure. It does not drop/truncate schemas and does not run the acceptance runner. If helper preflight discovers either schema already exists, choose another suffix; do not reuse populated schemas.

Before a real preparation, run its no-database smoke mode in Windows PowerShell 5.1. It exercises external Python argv, quoted SQL, dollar quoting, Unicode/space-containing paths, nonzero exit handling, missing-DSN rejection, and invalid schema-pair rejection; this mode never invokes `psql`:

```powershell
powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
  -File scripts\prepare_incremental_schemas.ps1 -Suffix 20261212_a04 -SmokeTest
```

`-ExecutionPolicy Bypass` applies to that child PowerShell process only; the helper does not change machine/user policy. The Python preflight is a separate file because PowerShell 5.1 can strip nested SQL quotes when a multiline snippet is passed via `python -c`.

## Run full S01–S15 acceptance

Use one invocation; no separate S13/S15 run is needed. It writes a new JSON report, combined JUnit XML, and child scenario JSON under a unique run ID:

```powershell
& .\.venv\Scripts\python.exe scripts\run_incremental_acceptance.py
$acceptanceExit = $LASTEXITCODE
Get-ChildItem results\incremental_host_acceptance | Sort-Object LastWriteTime -Descending | Select-Object -First 3 Name,Length,LastWriteTime
if ($acceptanceExit -ne 0) { throw "Incremental acceptance failed or is partial (exit $acceptanceExit). Review the newest JSON and JUnit files." }
```

Success is exit code 0 and JSON `overall_status: passed`, with S01–S15 all `passed`, no failed SQL invariants, zero real Ollama calls, and no DSN/password in reports. `partial` or any failed/not-run scenario is not acceptance. Reports are append-only and schemas are not dropped or truncated. For a repeat, prepare two new uniquely named schemas.

## Current evidence status

| Evidence | Status |
|---|---|
| S01–S12, S14 | Shared SQLite replay passed; final PostgreSQL run `8fa47efc-0d89-4b82-8022-9df5b3865120` passed these scenarios |
| S13, S15 | Passed in both the final a04 PostgreSQL run and the earlier a03 run |
| Full PostgreSQL incremental acceptance | **Passed:** 15/15 scenarios, 15 SQL invariants, zero real Ollama calls |
| Full host pytest | **Passed:** 186 passed, 1 expected opt-in skip, 0 failed, 7 warnings |
| User v0.4.2 PostgreSQL storage acceptance | Previously reported passed by user; historical evidence only |
| v0.4.6 full PostgreSQL acceptance | Pending fresh `a04` (or other unused suffix) host run; latest `a03` run is preserved as failed S06 with S13/S15 passed |

D11 has prior host evidence from v0.4.2. D12's v0.4.6 technical host acceptance is complete. A separate real local-model production E2E is the remaining v0.4 release gate; it must use another fresh schema and may not alter a01–a04.
