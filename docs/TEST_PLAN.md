# План тестирования EduAgent

## Текущее окружение

Пользователь подтвердил Tesseract 5.4.0 с `rus`/`eng`/`osd`, Faster Whisper 1.2.1, CTranslate2 4.9.2, CPU INT8 и локальный model directory. В рабочем окружении `doctor --config configs/local.yaml` подтвердил Tesseract и ASR readiness; реальный Tesseract smoke дал success на 24 блоках. `uv lock --check --offline` разрешил 59 пакетов, `uv sync --check --offline --extra documents --extra local-ai --extra asr --extra test` подтвердил 55 установленных пакетов без изменений.

Полный pytest: **75 passed, 0 failed, 0 skipped, 5 SWIG/PyMuPDF warnings за 6.65 с**. Mock ASR и Ollama тесты не заменяют реальный запуск модели. Пользовательская WAV запись ещё не предоставлена; реальный WER/CER не получен. Ollama loopback заблокирован текущей sandbox, поэтому новый live Vision запрос ожидает host.

## Host-приёмка с речью

Точный путь для записи:

```text
C:\Users\Asus\Downloads\EduAgent\data\host_acceptance\known_russian_speech.wav
```

PowerShell сценарий (запускать после сохранения PCM WAV и при физически отключённом интернете):

```powershell
$env:OLLAMA_NO_CLOUD = "1"
$env:HF_HUB_OFFLINE = "1"
$env:EDUAGENT_TEST_SPEECH_WAV = (Resolve-Path .\data\host_acceptance\known_russian_speech.wav).Path
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
uv lock --check --offline
uv sync --check --offline --extra documents --extra local-ai --extra asr --extra test
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\generate_multimodal_fixtures.py
.\.venv\Scripts\eduagent.exe inventory --config configs\local.yaml
.\.venv\Scripts\eduagent.exe extract --config configs\local.yaml
.\.venv\Scripts\eduagent.exe group --config configs\local.yaml --mode file
.\.venv\Scripts\eduagent.exe prepare --config configs\local.yaml
.\.venv\Scripts\python.exe scripts\benchmark_multimodal.py --config configs\local.yaml --envelopes-dir configs\results\multimodal_acceptance\material_envelopes --output docs\demo_multimodal\benchmark_host.json --require-audio --budget-seconds 5400
```

The fixture generator copies the recording into the configured source folder, updates its SHA-256 reference, and embeds it into the short test video. The config groups source files separately, so the original WAV becomes a MaterialEnvelope and video audio is also available for ASR. `--require-audio` checks ASR enabled, a real WAV and reference hash, audio artifacts, and source hash match before model work. Benchmark outputs real transcript and WER/CER only for a hash-matched recording; statuses and cache hit/miss counts are split across OCR, ASR and Vision. The benchmark performs first and repeat passes in one invocation. Inspect both pass artifacts and rerun once more if checking persistence between process launches.

## Unit/integration suite

- Strict local config, cloud-disabled Ollama route, artifact and provenance validation.
- Tesseract TSV, OCR confidence/coordinates/cache and unavailable handling.
- Faster Whisper local model integrity, word timestamps, CPU settings, overlap merge and no-speech handling.
- Vision structured payload/cache and partial material enrichment.
- Benchmark modality counters and fail-fast audio requirement.
- Extraction, documents, archives, cache, FFmpeg and CLI regression.

OCR and ASR deterministic adapter tests use controlled substitutes; they confirm interface behavior, not recognition quality. Actual OCR smoke is saved at `docs/demo_multimodal/ocr_host_smoke.json`. Actual ASR quality and updated live Vision/cache benchmark remain pending the user's speech recording and host run.
