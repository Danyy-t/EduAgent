# EduAgent — Universal Module A

EduAgent processes and analyzes educational materials for the «Профессионалы 2027» selection task. The system keeps analytical fields separate from processing metadata and provenance.

## Runtime policy

**LOCAL FIRST — OFFLINE FIRST — ZERO PAID API.** Working AI uses local Ollama on loopback with `qwen3.5:4b` by default. Cloud APIs and automatic fallback are forbidden. EduAgent never downloads models. Set `OLLAMA_NO_CLOUD=1`; local-only URL validation does not replace a host test with external networking physically disconnected.

## Windows environment

Use the existing Python 3.12 `.venv` and preinstalled system tools. Do not reinstall the user's model assets.

```powershell
uv sync --extra documents --extra local-ai --extra asr --extra test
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

## Material Analysis v0.3.3

The agent produces one strictly typed analytical row with `id`, `subject`, `topic`, `content`, `annotation`, `media_description`, `lesson_type`, `key_concepts`, `prerequisites`, `learning_outcomes`, `difficulty`, `moderation_status`, `moderation_score`, `previous_ids`, `next_ids`, and `is_generated`. `content` is assembled deterministically from source text, located blocks, tables, OCR, ASR and subtitles. Existing Vision descriptions are reused without a second image request. The model generates interpretive fields using local Ollama. Evidence, source/artifact links, model/prompt/schema versions, cache operations and processing metrics are stored separately. A new analysis starts at `pending`; v0.3.4 can later update only moderation status/score.

Long materials are divided along text blocks/paragraphs and bounded by `max_chunks`; deterministic stratified selection retains document endpoints and samples across the interior while prioritizing headings, definitions, formulas, and conclusions. Unprocessed content remains in `record.content`; selected/attempted/processed/failed/skipped indices and `coverage_by_chunks`/`coverage_by_chars` are recorded. Skips or important unresolved media yield `partial`. Structural/reference integrity is not semantic field support: `field_level_support_status=not_evaluated` and manual review remains outstanding.

## Methodological Moderation v0.3.4

Configure the actual requirements file with `moderation.requirements_path` or pass it to the CLI. Production config intentionally has no required demo policy. Supported formats are TXT, Markdown, DOCX and PDF; extraction reuses existing handlers and may reuse configured OCR for scanned pages. Configured requirements are excluded from normal inventory/extraction/grouping. The policy and moderation output/cache are separate from extraction and analysis cache.

```powershell
.\.venv\Scripts\eduagent.exe moderation policy --config configs\local.yaml --requirements-path path\to\methodology.pdf
.\.venv\Scripts\eduagent.exe moderate --config configs\local.yaml --requirements-path path\to\methodology.pdf --material-id MATERIAL_ID
.\.venv\Scripts\eduagent.exe moderate --config configs\local.yaml --requirements-path path\to\methodology.pdf --limit 5 --resume
```

Decisions are deterministic: `approved`, `rejected`, or `needs_review`. Approval requires complete policy and source coverage and passed applicable mandatory criteria. Missing evidence is not an automatic violation. Score is an explicit/equal-weight metric over checked criteria, with coverage and counts shown separately; it is not model confidence. Detailed evidence, provenance, usage and errors are stored per material; the dataset row only gets `moderation_status` and `moderation_score`. Real Ollama host acceptance is still required; do not treat unit-test fake provider answers as actual moderation.

Generate synthetic, clearly non-contest acceptance fixtures and run the actual local benchmark only when Ollama and its model are already installed:

```powershell
.\.venv\Scripts\python.exe scripts\generate_moderation_fixtures.py --output tests\fixtures\moderation_acceptance
.\.venv\Scripts\python.exe scripts\benchmark_moderation.py --config configs\local.yaml --requirements tests\fixtures\moderation_acceptance\demo_requirements.md --materials tests\fixtures\moderation_acceptance\materials --limit 4 --budget-seconds 900 --output docs\demo_moderation\benchmark_host.json --force
```

The benchmark runs a forced pass followed by cached replay and writes real outputs only. Expected labels are outside model input. The synthetic set does not establish accuracy on unknown contest requirements.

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

## Tests and previous acceptance

```powershell
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp-v033
```

The host run before the latest stabilizing edits, current automated tests, and remaining short host acceptance are recorded in [DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md). Do not overwrite any historical `benchmark_host*.json` or run artifacts.

## Scope

v0.3.4 moderation is implemented in code and awaits real host acceptance. PostgreSQL, education graph, feature importance, topic-gap detection, content generation, statistical reporting, UI and portable packaging remain later stages. D27 is not claimed before generation and database persistence exist.

- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [AI Engine contract](docs/AI_ENGINE_CONTRACT.md)
- [Technology stack](docs/TECH_STACK.md)
- [Test plan](docs/TEST_PLAN.md)
- [Scoring matrix](docs/SCORING_MATRIX.md)
- [Risks](docs/RISKS.md)
- [Development status](docs/DEVELOPMENT_STATUS.md)
