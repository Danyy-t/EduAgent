# EduAgent — Universal Module A

EduAgent prepares and processes educational materials for the «Профессионалы 2027» selection task. The project keeps analytical content separate from technical metadata and provenance.

## AI policy: LOCAL FIRST — OFFLINE FIRST — ZERO PAID API

Working AI uses local Ollama on loopback. `configs/local.yaml` configures `qwen3.5:4b`, `think: false`, one concurrent operation and no cloud fallback, API keys, model downloads, redirects or proxy. Ollama must already have the model installed. Set `OLLAMA_NO_CLOUD=1`; an offline network-isolation check remains a separate host verification.

## Windows setup

Use the existing Python 3.12 `.venv` when available. Install document and local-AI dependencies:

```powershell
uv sync --extra documents --extra local-ai --extra test
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
$env:OLLAMA_NO_CLOUD = "1"
```

EduAgent does not install or download models. Ollama weights are commonly stored in `%USERPROFILE%\.ollama\models`; stage the full local model store and Python wheels before an offline event, then verify `ollama list` and `eduagent ai doctor` on the target machine.

Optional OCR requires Tesseract 5 and `rus`/`eng` language data. Set `EDUAGENT_TESSERACT` or `multimodal.ocr.executable`. Optional ASR requires the `asr` extra and a pre-downloaded Faster Whisper model directory; no network model lookup is allowed. To prepare it on a connected setup machine:

```powershell
uv lock
uv sync --extra documents --extra local-ai --extra asr --extra test
# Download/copy Systran/faster-whisper-base into models\faster-whisper-base using Hugging Face tooling.
```

Then set `multimodal.asr.enabled: true`. Model directory must contain `config.json`, `model.bin` and `tokenizer.json` so runtime does not need a tokenizer lookup; runtime selects CPU/int8. `uv.lock` needs regeneration because this environment could not resolve PyPI while adding the optional ASR extra.

## Commands

```powershell
.\.venv\Scripts\eduagent.exe --help
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\eduagent.exe inventory --config configs\example.yaml
.\.venv\Scripts\eduagent.exe extract --config configs\example.yaml
.\.venv\Scripts\eduagent.exe group --config configs\example.yaml
.\.venv\Scripts\eduagent.exe prepare --config configs\mixed_dataset.yaml
.\.venv\Scripts\eduagent.exe enrich --config configs\local.yaml --envelopes-dir docs\demo_ai_foundation\material_envelopes --output docs\demo_multimodal\enriched
```

`prepare` combines grouping and extraction results into typed MaterialEnvelope files. `enrich` performs available local OCR, ASR, Vision and subtitle integration, records unavailable operations without fabricating data, and supports `--force` / `--budget-seconds`.

## Fixtures, benchmark and tests

```powershell
.\.venv\Scripts\python.exe scripts\generate_multimodal_fixtures.py
.\.venv\Scripts\python.exe scripts\benchmark_multimodal.py --config configs\local.yaml --envelopes-dir docs\demo_ai_foundation\material_envelopes --output docs\demo_multimodal\benchmark_host.json --limit 4 --budget-seconds 5400
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
```

The fixture generator creates local images, scanned and text/vector PDFs, DOCX and a short video. It does not invent spoken audio: if Windows speech synthesis is unavailable, the video is silent and an instruction file is provided for recording a reference voice clip. WER/CER is only computed when a supplied audio reference hash matches an input artifact. Benchmark summary JSON is separate from per-run artifacts (`*_runs` directory).

The current v0.3.2 test suite exercises OCR/ASR adapters with controlled test doubles and Vision with mock HTTP transport. These do not establish actual Tesseract, Faster Whisper, or live Ollama inference. See [development status](docs/DEVELOPMENT_STATUS.md) for what has been run and the host validation still required.

## Architecture and status

Extraction is modular and provenance-preserving. AI, OCR and ASR failures produce explicit statuses and do not trigger cloud fallback. PostgreSQL, analysis/moderation agents, curriculum graph, generation, reporting and UI belong to later stages.

- [Architecture](docs/ARCHITECTURE.md)
- [AI Engine contract](docs/AI_ENGINE_CONTRACT.md)
- [Technology stack](docs/TECH_STACK.md)
- [Test plan](docs/TEST_PLAN.md)
- [Risks](docs/RISKS.md)
- [Development status](docs/DEVELOPMENT_STATUS.md)


