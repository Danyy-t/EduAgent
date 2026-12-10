# EduAgent — Universal Module A

EduAgent processes educational materials for the «Профессионалы 2027» selection task. The project is configurable and keeps technical metadata and provenance separate from analytical fields.

## AI policy: LOCAL FIRST — OFFLINE FIRST — ZERO PAID API

The working AI profile is `configs/local.yaml`: local Ollama on loopback, `qwen3.5:4b`, `think: false`, one concurrent request, and no API key. Cloud mode is rejected by configuration validation. There is no cloud fallback, model auto-download, or proxy use by the Ollama client. Ordinary extraction does not make an AI request. Ollama must already be installed with the selected model.

The configured profile is checked with:

```powershell
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
```

`ai doctor` checks `/api/version`, `/api/tags`, `/api/show` and the selected local model. `--test-request` sends a small synthetic connectivity prompt only. The HTTP client rejects non-loopback URLs, disables redirects, and ignores environment proxy settings. This limits EduAgent's Ollama connection; fully proving offline operation still requires a separate run with external networking disabled and Ollama cloud features turned off.

## Windows setup

Use the existing Python 3.12 virtual environment when present. Document/media dependencies are installable with:

```powershell
uv sync --extra documents --extra local-ai --extra test
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
```

Ollama should be prepared before the event; EduAgent does not pull models. Disable its cloud features in the user environment:

```powershell
[Environment]::SetEnvironmentVariable("OLLAMA_NO_CLOUD", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "1", "User")
```

The model weights are managed by Ollama (normally under `%USERPROFILE%\.ollama\models`). For transfer, use Ollama's documented model storage/export procedure or copy the complete model store while Ollama is stopped; validate it on the target machine with `ollama list` and `eduagent ai doctor`. Offline readiness also requires a prebuilt Python wheel cache and installer packages. No weights or installers are committed to this repository.

## Main commands

```powershell
.\.venv\Scripts\eduagent.exe --help
.\.venv\Scripts\eduagent.exe doctor --config configs\example.yaml
.\.venv\Scripts\eduagent.exe inventory --config configs\example.yaml
.\.venv\Scripts\eduagent.exe extract --config configs\example.yaml
.\.venv\Scripts\eduagent.exe group --config configs\example.yaml
.\.venv\Scripts\eduagent.exe prepare --config configs\mixed_dataset.yaml
```

`prepare` combines `materials.json` and `extraction.json` into typed `MaterialEnvelope` files, preserving source and artifact provenance. Extraction supports documents and media already listed in [development status](docs/DEVELOPMENT_STATUS.md). OCR, ASR, PostgreSQL, semantic agents, generation, and UI are later stages.

## Real local checks

The real Ollama benchmark uses only synthetic text and a local generated image:

```powershell
.\.venv\Scripts\python.exe scripts\create_local_ai_demo.py
.\.venv\Scripts\python.exe scripts\benchmark_ollama.py --config configs\local.yaml --output docs\demo_local_ai\benchmark_v2.json --max-seconds 900 --force
```

The v2 benchmark uses a versioned short prompt and synthetic examples from three disciplines. It records structural JSON validity separately from semantic subject/topic checks. Semantically rejected results are not cached as usable results. Its default output is `docs/demo_local_ai/benchmark_latest.json`; the earlier real host result remains preserved under `docs/demo_local_ai/history/` and is not overwritten. A failed/unavailable real request is recorded as such; tests using mock HTTP transport are not evidence of model output. Current results and host checks are in [DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md).

## Tests

```powershell
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
```

The five SWIG/PyMuPDF deprecation warnings currently originate from document fixtures. No paid API keys are needed for tests or the configured local workflow.
