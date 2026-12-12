# EduAgent — Universal Module A

EduAgent processes and analyzes educational materials for the «Профессионалы 2027» selection task. The system keeps analytical fields separate from processing metadata and provenance.

## Runtime policy

**LOCAL FIRST — OFFLINE FIRST — ZERO PAID API.** Working AI uses local Ollama on loopback with `qwen3.5:4b` by default. Cloud APIs and automatic fallback are forbidden. EduAgent never downloads models. Set `OLLAMA_NO_CLOUD=1`; local-only URL validation does not replace a host test with external networking physically disconnected.

## Windows environment

Use the existing Python 3.12 `.venv` and preinstalled system tools. Do not reinstall the user's model assets.

```powershell
uv sync --extra documents --extra local-ai --extra asr --extra test --extra postgres
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
$env:OLLAMA_NO_CLOUD = "1"
```

`configs/local.yaml` configures local Ollama, OCR, CPU INT8 ASR and Material Analysis. Tesseract, Whisper weights, and Ollama models must already be installed locally. No stage downloads model weights.

## Pipeline commands

```powershell
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\eduagent.exe inventory --config configs\local.yaml
.\.venv\Scripts\eduagent.exe extract --config configs\local.yaml
.\.venv\Scripts\eduagent.exe group --config configs\local.yaml --mode file
.\.venv\Scripts\eduagent.exe prepare --config configs\local.yaml
.\.venv\Scripts\eduagent.exe enrich --config configs\local.yaml
.\.venv\Scripts\eduagent.exe analyze --config configs\local.yaml --enriched-dir configs\results\multimodal_acceptance\enriched
```

`analyze` reads saved EnrichedMaterial results, supports `--material-id`, `--limit`, `--force`, `--resume/--no-resume`, `--budget-seconds`, and `--output`. It writes individual result JSON plus `analysis.json`, `analysis.jsonl`, and a flat UTF-8 CSV. Array fields in CSV are JSON-encoded lists.

## PostgreSQL and incremental sync v0.4.1

`eduagent sync` re-inventories configured source roots on every run, reuses the extraction/enrichment/analysis caches, groups logical materials, and checkpoints each material and stage in PostgreSQL. Unchanged successful material content and pipeline settings skip LLM inference. An edit creates a new content version while retaining the logical `material_id`; file moves are reconciled only by stable path identity or an unambiguous exact-content match. Ambiguous identical files do not merge. A material is marked removed only after a complete, error-free inventory; a missing/unreadable root is reported partial and leaves prior records active. No transaction is held during inference.

The 16 Pydantic `AnalyticalRecord` fields remain the analytical table. Source aliases, content versions, provenance, coverage, processing history and criterion-level moderation evidence are stored in separate tables. Rejected/needs-review versions remain in history. Only current active approved records are returned by the repository's approved-use query. Changing content invalidates approval; changing moderation policy requires review. The initial education layer implements feature-similarity diagnostics, evidence-backed directed graph projections, topic-gap proposals, and a local-only selected-topic generation/moderation/persistence workflow. Their unit/SQLite coverage does not replace host PostgreSQL or real generation acceptance.

Set a PostgreSQL DSN in an environment variable; do not put credentials in YAML or Git. `configs/local.yaml` uses `EDUAGENT_STORAGE_DSN`, schema `eduagent`, and `allow_schema_create: false`. EduAgent is a client of the provided participant database; a local PostgreSQL server is not required at the contest.

Use the read-only `eduagent db doctor --config configs/local.yaml` first. Initialize only an explicitly provisioned empty existing schema with `eduagent db init`; normal `sync` is DML-only and refuses missing/incompatible schemas. Optional schema creation requires both `storage.allow_schema_create: true` and `--create-schema`. `db status`, `db export`, and `db import` are available; import accepts only the full versioned EduAgent storage snapshot and does not run inference.

```powershell
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
```

Set `EDUAGENT_STORAGE_DSN` with the secure interactive PowerShell procedure in [PostgreSQL host acceptance](docs/POSTGRES_HOST_ACCEPTANCE.md). Do not put a password in a command, YAML file, or Git. `sync` is a separate pipeline operation that may invoke local inference; it is not part of Storage acceptance.

### Final v0.4 release gates

The S01–S15 suite exercises production `sync_sources` on two fresh PostgreSQL schemas, with typed deterministic doubles at costly AI boundaries and a guard against real Ollama calls. No schema is dropped or truncated. This suite has passed for v0.4.6; **do not rerun it on its populated a04 schemas**. Preserve its reports and use the fresh-schema procedure only for an explicitly authorized new acceptance run.

The runner writes append-only JSON, scenario JSON, and JUnit reports under `results/incremental_host_acceptance/`. Final host run `8fa47efc-0d89-4b82-8022-9df5b3865120` on fresh a04 schemas passed S01–S15 and all SQL invariants; no real Ollama calls occur in deterministic acceptance. D12 technical PostgreSQL gate is closed. Real local-model E2E a06 completed initial/replay/edit sync. Its export failed due a runner path mismatch, now fixed and regression-tested against the immutable snapshot; one read-only export against the existing a06 schema remains. See the [final release audit](docs/FINAL_V04_RELEASE_AUDIT.md).

The schema is version 1. `db init` creates tables only in an empty existing schema by default; it refuses partial/unknown layouts and never auto-upgrades. Sync is protected by a PostgreSQL session advisory lock that is released on process/connection exit and does not hold a transaction during inference. PostgreSQL Storage host acceptance (D11 technical storage evidence) was reported complete on PostgreSQL 16.16. The v0.4.6 opt-in S01–S15 runner uses fresh isolated schemas and prohibits real Ollama calls. See [POSTGRES_SCHEMA.md](docs/POSTGRES_SCHEMA.md), [POSTGRES_HOST_ACCEPTANCE.md](docs/POSTGRES_HOST_ACCEPTANCE.md), and the [incremental host acceptance procedure](docs/INCREMENTAL_HOST_ACCEPTANCE.md).

## Education and generation foundations (v0.5–v0.6)

The current code includes a descriptive leave-one-field-out similarity report (`education features`), a prerequisite-evidence directed graph (`education graph`), and evidence-backed missing/underrepresented-topic proposals (`education gaps`). Graph persistence is optional; the directed edge list is the sole source and `previous_ids`/`next_ids` are derived atomically from it. Similarity is descriptive, not causal or supervised feature importance.

`education generate` requires a user-selected topic or proposal ID. It calls only local Ollama, generates a strict draft, runs the existing material analysis and current policy moderation, then keeps every actual decision/version in PostgreSQL. Rejected and `needs_review` candidates remain in history and are not returned by the approved-use selection. No model is downloaded and there is no cloud fallback. The end-to-end generation workflow has not yet been run against live Ollama/PostgreSQL.

Read [DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md) and [SCORING_MATRIX.md](docs/SCORING_MATRIX.md) for precise implementation, test, integration and competition-readiness boundaries.

## Material Analysis v0.3.3

The agent produces one strictly typed analytical row with `id`, `subject`, `topic`, `content`, `annotation`, `media_description`, `lesson_type`, `key_concepts`, `prerequisites`, `learning_outcomes`, `difficulty`, `moderation_status`, `moderation_score`, `previous_ids`, `next_ids`, and `is_generated`. `content` is assembled deterministically from source text, located blocks, tables, OCR, ASR and subtitles. Existing Vision descriptions are reused without a second image request. The model generates interpretive fields using local Ollama. Evidence, source/artifact links, model/prompt/schema versions, cache operations and processing metrics are stored separately. A new analysis starts at `pending`; v0.3.4 updates only moderation status/score and remains a partial baseline for D10.

Long materials are divided along text blocks/paragraphs and bounded by `max_chunks`; deterministic stratified selection retains document endpoints and samples across the interior while prioritizing headings, definitions, formulas, and conclusions. Unprocessed content remains in `record.content`; selected/attempted/processed/failed/skipped indices and `coverage_by_chunks`/`coverage_by_chars` are recorded. Skips or important unresolved media yield `partial`. Structural/reference integrity is not semantic field support: `field_level_support_status=not_evaluated` and manual review remains outstanding.

## Methodological Moderation v0.3.4

Configure the actual requirements file with `moderation.requirements_path` or pass it to the CLI. Production config intentionally has no required demo policy. Supported formats are TXT, Markdown, DOCX and PDF; extraction reuses existing handlers and may reuse configured OCR for scanned pages. Configured requirements are excluded from normal inventory/extraction/grouping. The policy and moderation output/cache are separate from extraction and analysis cache.

```powershell
.\.venv\Scripts\eduagent.exe moderation policy --config configs\local.yaml --requirements-path path\to\methodology.pdf
.\.venv\Scripts\eduagent.exe moderate --config configs\local.yaml --requirements-path path\to\methodology.pdf --material-id MATERIAL_ID
.\.venv\Scripts\eduagent.exe moderate --config configs\local.yaml --requirements-path path\to\methodology.pdf --limit 5 --resume
```

Decisions are deterministic: `approved`, `rejected`, or `needs_review`. Source extraction completeness, structural validity, interpretation consistency, normative-fragment coverage, usability for evaluation and approval eligibility are tracked separately. A usable partial policy can still evaluate its verified criteria and produce a checked-only score; it cannot approve unless the approval basis is either model-attested complete coverage or the deliberately narrow deterministic check for fully covered, simple independent rules. Complex, uncovered or ambiguous fragments require review. The deterministic check is a bounded check of short rule sentences/bullets, not proof of completeness for arbitrary methodology. A non-fulfilled optional recommendation can reduce the checked-only score, but missing recommendation evidence alone does not force review. Unknown applicability of a mandatory criterion prevents approval. Technical status remains separate from pedagogical decision. `quote_verified` confirms literal source presence, not semantic sufficiency.

Generate synthetic, clearly non-contest acceptance fixtures and run the actual local benchmark only when Ollama and its model are already installed. v4 corrects the `min_words=20` inconsistencies and separates complete short input from partial extraction; v3 fixtures/reports remain historical:

```powershell
.\.venv\Scripts\python.exe scripts\generate_moderation_fixtures.py --output tests\fixtures\moderation_acceptance --version v4
```

`--limit 0` selects the six default acceptance cases, not every fixture. For v4, use `v4\demo_requirements.md`, `v4\materials`, add `--case insufficient_partial`, and write to `docs\demo_moderation\benchmark_host_v4.json`. The benchmark performs policy/result cache replay; expected labels stay outside model input. It separates policy-blocked materials, evaluated materials, partial-policy evaluation, model inference, deterministic checks, technical failures and legitimate `needs_review`; fallback decisions do not count as semantic matches.

Host v3 was confirmed by the user with external networking physically disconnected. It evaluated 6/6 materials without technical errors, but only 1/6 decisions matched expected labels. It took 399.62 seconds end-to-end, 25 current model calls and 16,598 tokens. Replay had 24/24 moderation operation-cache hits and no current model calls; result cache had no hits because all outcomes were partial. The v3 acceptance inputs were inconsistent with the 20-word minimum, so these results are historical diagnostics, not acceptance. See [DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md). Do not overwrite the v1/v2/v3 benchmark files.

## Reproducible Material Analysis acceptance and benchmark

The separate set has 8 synthetic cases across disciplines and edge conditions, plus 3 authentic v0.3.2 enriched host results. Expected subject/topic labels live separately from model inputs.

```powershell
$env:OLLAMA_NO_CLOUD = "1"
$env:HF_HUB_OFFLINE = "1"
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\benchmark_material_analysis.py --config configs\local.yaml --enriched-dir tests\fixtures\material_analysis\enriched --expectations tests\fixtures\material_analysis\reference_expectations.json --case accept-ml-regression --case 38528353d0564e68e493 --case accept-long-ecology --output docs\demo_material_analysis\benchmark_host_v033_v2_followup.json --budget-seconds 900
```

Before final offline acceptance, physically disconnect external networking. The benchmark runs forced inference followed by cache replay for the selected cases, reports actual responses/statuses, subject/topic string-match metrics (limited proxy), reference integrity, completeness, timings, current/historical tokens, chunk coverage and model/cache calls. It does not claim cold-start performance and does not clear OCR/Vision/ASR caches. The new report and artifacts use `_v033_v2` names; preserve `benchmark_host_v033.json` and its runs as historical evidence. An unavailable service is an error result, never a fake answer.

## Tests and current acceptance status

```powershell
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp\v041
```

Latest local regression: 197 passed, 11 skipped, 0 failed, 7 warnings in 39.08 s; latest host pytest and a04 S01–S15 acceptance remain as previously recorded. Real-model E2E a06 sync/replay/edit already ran; a read-only live export is the remaining v0.4 technical check. Do not rerun the 254-second E2E or PostgreSQL acceptance. Do not infer contest points from pytest counts. See [DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md) and the [final release audit](docs/FINAL_V04_RELEASE_AUDIT.md).

The saved a05 report is historical. The saved a06 report records 9 calls across three phases (6 initial, 0 replay, 3 edited), 254.109 seconds overall. The DOCX annotation/subject semantic limitations remain; the updated prompt has not been re-inferred.

## Scope

Storage D11 host acceptance is reported complete for v0.4.2, and D12 incremental PostgreSQL acceptance passed on a04. The saved a06 production pipeline is complete through replay/edit and data persistence; its result quality has a recorded subject-label and annotation limitation. The analysis prompt was updated after the run but not re-inferred. A read-only live export is the remaining v0.4 technical closure action. Initial v0.5 graph/features/gaps and v0.6 selected-topic generation/moderation workflows now exist, with real PostgreSQL and Ollama acceptance still pending. Reporting and UI remain later work. D27 is implemented as an initial local workflow but is not claimed host-accepted until real Ollama/PostgreSQL generation is checked.

- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [AI Engine contract](docs/AI_ENGINE_CONTRACT.md)
- [Technology stack](docs/TECH_STACK.md)
- [Test plan](docs/TEST_PLAN.md)
- [Scoring matrix](docs/SCORING_MATRIX.md)
- [Risks](docs/RISKS.md)
- [Development status](docs/DEVELOPMENT_STATUS.md)
