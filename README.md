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

The agent produces one strictly typed analytical row with `id`, `subject`, `topic`, `content`, `annotation`, `media_description`, `lesson_type`, `key_concepts`, `prerequisites`, `learning_outcomes`, `difficulty`, `moderation_status`, `moderation_score`, `previous_ids`, `next_ids`, and `is_generated`. `content` is assembled deterministically from the source text, located blocks, tables, OCR, ASR and subtitles. Existing Vision descriptions are reused without a second image request. The model generates the interpretive fields using the configured local Ollama. Evidence, source/artifact links, model/prompt/schema versions, cache operations and processing metrics are stored separately. Moderation is `pending`; moderation scores and curriculum links are not invented.

Long materials are divided along text blocks/paragraphs and bounded by `max_chunks`; valid chunk results are aggregated. Unprocessed content is reflected in coverage and `partial` status. Structural validity is not semantic quality: benchmark scores require review, and semantic quality is marked as not manually reviewed.

## Reproducible acceptance and benchmark

The separate set has 8 synthetic cases across disciplines and edge conditions, plus 3 authentic v0.3.2 enriched host results. Expected subject/topic labels live separately from model inputs.

```powershell
$env:OLLAMA_NO_CLOUD = "1"
.\.venv\Scripts\python.exe scripts\generate_material_analysis_fixtures.py
.\.venv\Scripts\python.exe scripts\benchmark_material_analysis.py --config configs\local.yaml --enriched-dir tests\fixtures\material_analysis\enriched --expectations tests\fixtures\material_analysis\reference_expectations.json --output docs\demo_material_analysis\benchmark_host_v033.json --budget-seconds 3600
```

The benchmark runs forced inference followed by cache replay, reports actual responses, per-material status, subject/topic matching, evidence validity, fill rates, timings, tokens, chunk coverage and model/cache calls. It does not claim cold-start performance and does not clear OCR/Vision/ASR caches. All model outputs are written to `docs/demo_material_analysis/benchmark_host_v033_runs/`. An unavailable service is an error result, never a fake answer.

## Tests and previous acceptance

```powershell
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp-v033
```

The v0.3.2 host acceptance and the actual sandbox results for v0.3.3 are recorded in [DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md). Existing host benchmark files `benchmark_host.json` and `benchmark_host_v2.json` are historical evidence and must not be overwritten.

## Scope

v0.3.3 covers analytical record preparation only. Methodological moderation, PostgreSQL, education graph, feature importance, topic-gap detection, content generation, statistical reporting, UI and portable packaging remain later stages.

- [Requirements](docs/REQUIREMENTS.md)
- [Architecture](docs/ARCHITECTURE.md)
- [AI Engine contract](docs/AI_ENGINE_CONTRACT.md)
- [Technology stack](docs/TECH_STACK.md)
- [Test plan](docs/TEST_PLAN.md)
- [Scoring matrix](docs/SCORING_MATRIX.md)
- [Risks](docs/RISKS.md)
- [Development status](docs/DEVELOPMENT_STATUS.md)
