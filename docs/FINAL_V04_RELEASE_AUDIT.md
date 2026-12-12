# EduAgent — final v0.4 release audit

Updated: 2026-12-12. PostgreSQL acceptance is closed; a06 sync/replay/edit completed. Export code is fixed and covered offline; live read-only export and semantic-quality review remain.

## Decision

**PostgreSQL release gates passed. The saved real production E2E a06 completed initial, unchanged replay and edit/resync. Its three sync phases and incremental assertions passed; the old runner export gate failed because it pointed to the wrong analysis directory. That path is fixed and regression-tested against the immutable saved a06 snapshot. One read-only export against the existing a06 host schema remains to confirm live export. Initial v0.5/v0.6 features are implemented, but generation and graph persistence are not host-accepted.**


## Saved a06 host E2E and export recovery

Run directory: `results/final_v04_e2e/20261212-060839/`; schema `eduagent_inc_20261212_a06`. The immutable report lists three successful sync phases:

| Phase | Run ID | Calls | Duration |
|---|---|---:|---:|
| Initial | `2aac30c1-8fed-42a3-8aad-6668df6b272d` | 6 | 179.485 s |
| Unchanged replay | `a92d06d9-c036-4db4-a12d-48484e903965` | 0 | 0.641 s |
| Edited material | `8748c277-1cc8-4868-8999-13f9d14a1cef` | 3 | 72.234 s |

Total runtime: 254.109 s. Two materials and three versions persisted. DOCX decision was approved, short TXT decision rejected; both matched declared fixture decisions. Replay caused zero model calls. The report's technical gaps are from its export path; source-stage, analysis, persistence and incremental checks passed. Quality is not fully accepted: the DOCX subject literal does not match the fixture's Russian token matcher and its recorded annotation describes chunks. A newer prompt instructs reader-facing summaries, but no inference was rerun to validate that change.

### Confirmed export defect and local recovery

The previous runner looked under `pipeline-results/analysis`, while the configured production `analysis.output_dir` was the run's `analysis` directory. This caused the saved error `ValueError: An approved PostgreSQL record has no corresponding production analysis result for export`. The exporter now reads the configured directory and checks exact record identity, current content digest, successful analysis stage, metadata input digest, output-record digest, and current moderation. Only moderation status/score are overlaid from the authoritative current database row. Graph-derived `previous_ids`/`next_ids` are accepted only when a complete successful education-graph stage for the current approved selection proves those projections; arbitrary differences still fail closed.

`tests/fixtures/final_v04_export_a06/` preserves the real a06 snapshot and approved analysis response. `docs/demo_final_v04_e2e/export_recovery/` holds a locally regenerated export from that saved evidence: 1 approved material, JSON/JSONL/CSV, integrity passed. It is not a live PostgreSQL query and does not change the historic E2E report.

### One read-only host export check

This command uses the existing a06 schema and only SELECTs from PostgreSQL; it does not rerun sync, create schemas, call Ollama, or modify database state. It writes results to a new local directory. Run in Windows PowerShell 5.1 with the dedicated DSN already present as `EDUAGENT_INCREMENTAL_TEST_DSN`; it is never printed or passed in argv.

```powershell
$ErrorActionPreference = 'Stop'
Set-Location C:\Users\Asus\Downloads\EduAgent
$runDir = 'results/final_v04_e2e/20261212-060839'
$reportPath = Join-Path $runDir 'e2e_report.json'
if (-not (Test-Path -LiteralPath $reportPath)) { throw 'Saved a06 report is missing.' }
if ([string]::IsNullOrWhiteSpace($env:EDUAGENT_INCREMENTAL_TEST_DSN)) { throw 'Set the dedicated a06 test DSN in EDUAGENT_INCREMENTAL_TEST_DSN first.' }
$r = Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($r.target.schema -ne 'eduagent_inc_20261212_a06') { throw 'Saved report schema mismatch.' }
$expectedRunIds = @('2aac30c1-8fed-42a3-8aad-6668df6b272d','a92d06d9-c036-4db4-a12d-48484e903965','8748c277-1cc8-4864-8999-13f9d14a1cef')
$actualRunIds = @($r.phases | ForEach-Object { $_.sync_summary.run_id })
if (($actualRunIds -join ',') -ne ($expectedRunIds -join ',')) { throw 'Saved run IDs do not match the reviewed a06 report.' }
if (@($r.phases | Where-Object { $_.status -ne 'success' }).Count -ne 0) { throw 'Not all saved sync phases succeeded; inspect the immutable report.' }
$outDir = 'results/final_v04_e2e/20261212-060839/export_recovery_host'
& .\.venv\Scripts\eduagent.exe db export-approved --config (Join-Path $runDir 'runtime_config.yaml') --expected-schema eduagent_inc_20261212_a06 --expected-run-ids ($expectedRunIds -join ',') --output $outDir
if ($LASTEXITCODE -ne 0) { throw 'Read-only approved export failed; preserve the output and diagnose without rerunning E2E.' }
$jsonPath = Join-Path (Join-Path $outDir 'approved_analysis_export') 'analysis.json'
$exported = Get-Content -LiteralPath $jsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
$exportedIds = @($exported.results | ForEach-Object { $_.record.id })
if (($exportedIds -join ',') -ne 'f8e36d6e-ab1a-4e7a-a83f-f34c2003e80e') { throw 'Exported approved IDs differ from the saved a06 reference.' }
"Read-only export verified: $($exportedIds.Count) approved record; saved to $outDir"
```

If it succeeds, record only this export check as passed; the a06 quality limitations remain. If it fails, preserve the original report and the new diagnostic output. Do not modify the existing schema or run full E2E again.

## v0.5–v0.6 implementation status

The repository now contains descriptive feature-similarity analysis, prerequisite-evidence graph construction/persistence, evidence-backed topic-gap proposals, and a user-selected local generation → analysis → moderation → PostgreSQL persistence workflow. Unit tests cover the graph/gap logic, one SQLite graph persistence projection, local-only generation guard and strict generated-draft schema. No real generation inference, generated-material PostgreSQL host flow, or PostgreSQL graph-persistence host flow has been run. These are integration acceptance tasks, not reasons to rerun v0.4 E2E.

## Evidence from this workspace

| Check | Result | Boundary |
|---|---|---|
| Latest full sandbox pytest after export/graph/package regressions, Python 3.12.10, `.venv` | 197 passed, 11 skipped, 0 failed, 7 warnings; 208 collected; 39.08 s | Current code regression suite; six PG host skips, one opt-in PG skip, four media/tool skips |
| Incremental PostgreSQL runner, run `8fa47efc-0d89-4b82-8022-9df5b3865120` | S01–S15 passed; 15 SQL invariants passed; 0 failed/blocked/not_run; exit 0; 41.062 s | PostgreSQL 16.16, loopback `eduagent_test`, restricted participant; schemas a04 |
| Full host pytest, `results/final-v04-host-20261212-043332.junit.xml` | 186 passed, 1 skipped, 0 failed; 187 collected; 7 warnings; 35.71 s; exit 0 | The only skip is the opt-in PostgreSQL incremental test, already run separately and passed |
| Acceptance Ollama requests | 0 real requests | Typed deterministic doubles are intentional at AI boundaries for S01–S15 |
| Real Ollama production E2E a05 | 2 materials; 1 success / 1 partial / 0 failed; 11 calls; 341.766 s; budget not exhausted | Real production calls are proven, but partial analysis and `needs_review` only; replay/edit/export did not run |
| Real Ollama production E2E a06 | 2 materials; 3 successful sync phases; 9 requests (6 initial, 0 replay, 3 edit); 254.109 s | Persisted analysis and replay/edit passed; DOCX approved/TXT rejected as expected; export failed in old report due to configured analysis directory mismatch; semantic DOCX subject/annotation deviations remain |
| Targeted stabilization tests | 67 passed, 0 failed, 2 warnings; 7.34 s | Provenance, policy evidence and resumable partial-checkpoint regressions |
| Compile source/tests/scripts | Passed | Static bytecode compilation only |
| `uv lock --check --offline --cache-dir .uv-cache-v044` | Passed; 63 packages resolved | No dependency update was performed |
| `eduagent config validate --config configs/example.yaml` | Passed | Example config only |
| EduAgent CLI and acceptance runner help | Passed | Command registration/argument parser only |
| Windows PowerShell helper smoke | Passed in Windows PowerShell 5.1 | No DB connection or DDL |
| PostgreSQL DSN in current process | Absent | Cannot query a06 from this process; use the read-only export block above; do not rerun E2E or S01–S15 acceptance |

Host pytest JUnit records exactly one skip: `test_postgres_production_sync_incremental_s01_s12`, skipped because explicit incremental opt-in was disabled after the separate acceptance run. It has zero failures/errors. The acceptance report lists **all 15 scenarios as passed** and **all 15 SQL assertions as passed with zero violations**. It confirms the login had no admin role attributes or extra memberships, database/schema CREATE were false, and table DML permissions were present. Runner totals: enrichment boundary calls 23, analysis 16, moderation 21, policy extraction 16 through deterministic typed doubles; `real_ollama_requests=0`. S02 reported four extraction cache hits and zero misses, with no analysis/moderation calls.

Final acceptance artifacts:

- `results/incremental_host_acceptance/8fa47efc-0d89-4b82-8022-9df5b3865120.json`
- `results/incremental_host_acceptance/8fa47efc-0d89-4b82-8022-9df5b3865120.scenarios.json`
- `results/incremental_host_acceptance/8fa47efc-0d89-4b82-8022-9df5b3865120.junit.xml`
- `results/final-v04-host-20261212-043332.junit.xml`

Warnings: 2 Typer/Click deprecations and 5 SWIG/PyMuPDF deprecations. They did not fail either suite. The earlier sandbox run's extra PostgreSQL/media skips are historical and are not the current host state.

The host run supersedes the earlier missing-DSN local result for the technical PostgreSQL gates. The 177-versus-176 discrepancy remains unattributed because no report for the earlier run was present; the later host report is internally consistent at 187 tests, 186 passed plus the single expected skip. The subsequent stabilization suite is a separate sandbox execution and is reported above; it did not rerun or replace host PostgreSQL acceptance.

## Saved a05 E2E diagnosis

The actual saved report and per-operation artifacts are under `results/final_v04_e2e/20261212-050720/`. It recorded 2 materials, 1 complete and 1 partial, no failed processing, 11 successful local Ollama transport calls, 9,006 prompt tokens, 2,550 output tokens, 11.79 weighted generated tokens/s, and 341.766 s total (334.717 s in Ollama HTTP). The 900-second budget was not exhausted; no E2E technical errors were reported. The report therefore demonstrates real inference and persistence, but is not an accepted complete E2E. Replay/edit/export were not attempted by the older runner after its partial checkpoint.

`lesson_regression.docx` had successful extraction, 2/2 analysis chunks, successful OCR and Vision for both original and normalized image artifacts, and no model schema errors. It was nevertheless marked partial because evidence validation required every artifact's child `source_id` to be in the root source list, ignoring the valid artifact-owner/root relationship. The new validation accepts a reference only when `artifact_id` resolves to that exact child source and the artifact's `root_id` is among the material's root sources; ambiguous or mismatched references remain invalid. `difficulty=unknown` and empty prerequisites were observed coverage limits, not fabricated facts.

`short_statistics.txt` contains 18 words while the synthetic policy demanded at least 40, so its expected `rejected` label is consistent with that direct rule. The old fixture also added a conditional “insufficient evidence → needs_review” rule, making the policy incomplete and approval ineligible; therefore the `needs_review` outcome did not prove a moderation defect. The fixture policy now contains only the unambiguous threshold. Policy quote verification now tolerates canonical `ё/е` and a terminal period difference while preserving internal wording checks; explicit ambiguity returned by the model is retained as ambiguity and remains fail-closed. A saved historical model response is replay-tested from `tests/fixtures/real_ai_e2e/`; it is not presented as a new inference.

### Runtime and call-count review

The saved initial phase used 11 Ollama requests: 4 analysis calls and 5 moderation calls according to production sync counters; by subtraction, 2 additional requests were for multimodal enrichment. That last attribution is an inference from the aggregate counters, not a per-request operation label in the report. Every recorded response completed with `done=true`, `done_reason=stop`; no retry or truncated completion is evidenced. Total was 9,006 input tokens and 2,550 output tokens, with 11.79 weighted generated tokens/s. Total run time was 341.766 seconds, of which Ollama HTTP accounted for 334.717 seconds (~97.9%); the budget was not exhausted. This confirms inference as the bottleneck. The cold run had no cache reuse for the newly introduced materials; there is no evidence that a cache defect caused duplicate model calls. The individual requests serve distinct extraction/enrichment/analysis/moderation purposes and artifact evidence, so merging them is not justified by this report. For a06, inspect real warm replay counts and per-material attribution before considering any consolidation; do not broaden context or timeouts based on this single run.

The runner's partial-checkpoint behavior is covered with deterministic tests. It preserves partial status, can continue safe independent replay/edit/export phases, and checks that unchanged complete materials cause zero new chat calls. The saved a06 execution exercised initial, unchanged replay, and edit phases.

## PostgreSQL acceptance — closed

The final immutable host report is `results/incremental_host_acceptance/8fa47efc-0d89-4b82-8022-9df5b3865120.json` on PostgreSQL 16.16. Schema preparation created 26 tables across `eduagent_inc_20261212_a04` and `eduagent_inc_dest_20261212_a04`, owned by `postgres`, with participant DML-only access. The initial data tables in the runner source were empty. JSON status is `passed`, exit code 0; S01–S15 all passed. All 15 SQL assertions passed with zero violations. S13 process lock and S15 FK rollback passed. The runner's pytest counts are 5 passed, 0 failed, 0 skipped across its three component suites. `real_ollama_requests` is exactly 0 by acceptance design. Preserve schemas and artifacts a01–a04.

Do not rerun this acceptance or full host pytest without an objective failure requiring it. The prior 279251 a03 run remains historical and failed; the a04 report is the final successful evidence. User confirmed full host pytest returned 186 passed, one expected skip, zero failures, seven warnings.

Historical run instructions and helper notes above describe how a06 was provisioned and executed. The a06 schema is now populated and must not be re-provisioned. The only current host command is the read-only export block at the start of this document.

Helper smoke was already executed here using Windows PowerShell 5.1: exit 0, correct quoted SQL and Unicode/space path, correct child exit propagation, and safe no-DSN/invalid-pair failures before any database/DDL operation.

## Release gates and scope

The a06 report remains immutable. The exporter fix is validated by unit/integration regressions using the exact saved snapshot, but no current host DSN is available here, so the one read-only database export remains to be run by the user. The host command at the start of this document is for existing schema a06 only; it performs no DDL, DML, sync, or inference. The established PostgreSQL S01–S15 suite is already accepted and must not be repeated.

The a06 model decisions matched the predeclared labels, but that small synthetic set does not establish semantic quality. DOCX subject token match failed and the annotation described chunks. Prompt v4 now requests a reader-facing content summary, but no new inference has verified the correction. Preserve these as quality limitations rather than altering the historical response.

## Audit classification

- **Open v0.4 technical confirmation:** perform the read-only export against existing a06 schema using the checked block above. No full E2E rerun is needed. Semantic quality remains limited by the observed subject and annotation outputs.
- **Closed:** PostgreSQL S01–S15 and full host pytest passed on 2026-12-12; do not repeat without an objective issue.
- **v0.5/v0.6 follow-up:** host-check graph persistence and the generated-material workflow with a real local model and PostgreSQL before claiming those stages accepted.
- **P2:** Existing SWIG/PyMuPDF and Typer/Click deprecation warnings; not changed because they are nonblocking and dependency churn is not justified.

## Current roadmap

1. v0.4: complete the single read-only export confirmation for a06; review semantic fields separately. No full E2E rerun.
2. v0.5: initial D18 feature similarity, D19 directed graph and D25 gap proposals are implemented with local/SQLite tests; add host PostgreSQL and dataset validation before acceptance.
3. v0.6: selected-topic generation, analysis, moderation and persistence are implemented; validate with local Ollama and a dedicated PostgreSQL test target, preserving rejected attempts.
4. v0.7–v1.0: statistics/reporting, UI, performance hardening and offline packaging remain future stages. D20, D24 and D28 are section headings, not scored criteria.

