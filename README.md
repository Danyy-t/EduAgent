# EduAgent — Universal Module A

EduAgent prepares and processes educational materials for the «Профессионалы 2027» selection task. The project keeps analytical content separate from technical metadata and provenance.

## AI policy: LOCAL FIRST — OFFLINE FIRST — ZERO PAID API

Working AI uses local Ollama on loopback. `configs/local.yaml` configures `qwen3.5:4b`, `think: false`, one concurrent operation and no cloud fallback, API keys, model downloads, redirects or proxy. Ollama must already have the model installed. Set `OLLAMA_NO_CLOUD=1`; an offline network-isolation check remains a separate host verification.

## Windows setup

Use the existing Python 3.12 `.venv` when available. Install document and local-AI dependencies:

```powershell
uv sync --extra documents --extra local-ai --extra asr --extra test
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
$env:OLLAMA_NO_CLOUD = "1"
```

EduAgent does not install or download models. Ollama weights are commonly stored in `%USERPROFILE%\.ollama\models`; stage the full local model store and Python wheels before an offline event, then verify `ollama list` and `eduagent ai doctor` on the target machine.

Optional OCR requires Tesseract 5 and `rus`/`eng` language data. Set `EDUAGENT_TESSERACT` or `multimodal.ocr.executable`. Optional ASR requires the `asr` extra and a pre-downloaded Faster Whisper model directory; no network model lookup is allowed. EduAgent pins `av>=11,<19` because Faster Whisper 1.2.1 passes `metadata_errors` to `av.open`, an argument removed in PyAV 19. Stage the compatible wheel before disconnecting the machine. To prepare it on a connected setup machine:

```powershell
uv lock
uv sync --extra documents --extra local-ai --extra asr --extra test
# Download/copy Systran/faster-whisper-base into models\faster-whisper-base using Hugging Face tooling.
```

The current `configs/local.yaml` enables ASR and uses the installed model directory. It must contain `config.json`, `model.bin` and `tokenizer.json`; runtime selects CPU/int8. ASR doctor checks both the local model files and the Faster Whisper/PyAV version compatibility. `scripts/validate_asr.py --mode decode` exercises real Faster Whisper audio decoding without loading model weights; `--mode transcribe` runs the configured local model and records transcript, segment timestamps, duration, processing time, real-time factor, provenance, errors and WER/CER when the audio hash matches the reference. The reviewed lock resolves 58 packages; the current sandbox still has PyAV 19.0.2 installed and cannot download the PyAV 18 wheel while offline.

Because the host environment currently has PyAV 19, first run `uv lock` and `uv sync --extra documents --extra local-ai --extra asr --extra test` while connected (or copy the compatible wheel into the uv cache). Then disconnect the network. The subsequent `--offline` checks and the ASR decode/transcription checks do not need internet; no model is downloaded by EduAgent.

## v0.3.2 multimodal host check

`configs/local.yaml` enables local Tesseract OCR, Faster Whisper CPU/int8, and Ollama Vision. It points to the installed Tesseract path, local Whisper folder and `tests/fixtures/multimodal` inputs. To test the user's speech reference, record the exact Russian phrase from `tests/fixtures/multimodal/ground_truth.json` as PCM WAV at:

```text
C:\Users\Asus\Downloads\EduAgent\data\host_acceptance\known_russian_speech.wav
```

That WAV is ignored by Git. The fixture generator copies it into the test material set, hashes it into `ground_truth.json`, and makes a short video with the same speech. Then, with the network disconnected and Ollama cloud disabled, run:

```powershell
$env:OLLAMA_NO_CLOUD = "1"
$env:HF_HUB_OFFLINE = "1"
$env:EDUAGENT_TEST_SPEECH_WAV = (Resolve-Path .\data\host_acceptance\known_russian_speech.wav).Path
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
uv lock --check --offline
uv sync --check --offline --extra documents --extra local-ai --extra asr --extra test
.\.venv\Scripts\python.exe -c "import importlib.metadata as m; print('faster-whisper',m.version('faster-whisper')); print('av',m.version('av'))"
.\.venv\Scripts\python.exe scripts\generate_multimodal_fixtures.py
.\.venv\Scripts\python.exe scripts\validate_asr.py --mode decode
.\.venv\Scripts\python.exe scripts\validate_asr.py --mode transcribe
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\eduagent.exe inventory --config configs\local.yaml
.\.venv\Scripts\eduagent.exe extract --config configs\local.yaml
.\.venv\Scripts\eduagent.exe group --config configs\local.yaml --mode file
.\.venv\Scripts\eduagent.exe prepare --config configs\local.yaml
.\.venv\Scripts\python.exe scripts\benchmark_multimodal.py --config configs\local.yaml --envelopes-dir configs\results\multimodal_acceptance\material_envelopes --output docs\demo_multimodal\benchmark_host_v2.json --require-audio --budget-seconds 5400
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
```

The benchmark fails before inference if ASR is disabled, no audio artifact is present, the WAV/reference hash is missing or stale, or no envelope source matches the recording. It reports OCR, ASR and Vision statuses/cache counts separately; the ASR text and hash-verified reference comparison (WER/CER) are stored in the JSON report and per-material run artifacts. It executes first/repeat internally and preserves both records. The user's first host run is preserved at `docs/demo_multimodal/benchmark_host.json`; because PyAV 19.0.2 broke ASR decoding, the ASR remediation run must use the separate `benchmark_host_v2.json` destination.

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
.\.venv\Scripts\python.exe scripts\benchmark_multimodal.py --config configs\local.yaml --envelopes-dir configs\results\multimodal_acceptance\material_envelopes --output docs\demo_multimodal\benchmark_host.json --require-audio --budget-seconds 5400
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
```

The fixture generator creates local images, scanned and text/vector PDFs, DOCX and a short video. It does not invent spoken audio: if Windows speech synthesis is unavailable, the video is silent and an instruction file is provided for recording a reference voice clip. WER/CER is only computed when a supplied audio reference hash matches an input artifact. Benchmark summary JSON is separate from per-run artifacts (`*_runs` directory).

The current v0.3.2 test suite exercises OCR/ASR adapters with controlled test doubles and Vision with mock HTTP transport. A separate real Tesseract scan smoke has passed; it does not establish ASR quality or the v0.3.2 live Ollama enrichment path. See [development status](docs/DEVELOPMENT_STATUS.md) for actual checks and remaining host validation.

## Architecture and status

Extraction is modular and provenance-preserving. AI, OCR and ASR failures produce explicit statuses and do not trigger cloud fallback. PostgreSQL, analysis/moderation agents, curriculum graph, generation, reporting and UI belong to later stages.

- [Architecture](docs/ARCHITECTURE.md)
- [AI Engine contract](docs/AI_ENGINE_CONTRACT.md)
- [Technology stack](docs/TECH_STACK.md)
- [Test plan](docs/TEST_PLAN.md)
- [Risks](docs/RISKS.md)
- [Development status](docs/DEVELOPMENT_STATUS.md)
