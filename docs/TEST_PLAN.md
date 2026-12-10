# План тестирования EduAgent

## Статус текущей проверки

Python 3.12.10 из существующего `.venv`; полный pytest и compileall запускались в текущем рабочем окружении. Актуальные точные числа — в [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).

```powershell
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
$env:OLLAMA_NO_CLOUD = "1"
.\.venv\Scripts\python.exe -m compileall -q src scripts
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe doctor --config configs\local.yaml
```

Пять warning в полном pytest относятся к SWIG/PyMuPDF document fixture import. Отдельная deprecation заметка может появляться при завершении интерпретатора; не подавлять её без понимания источника.

## Покрытие тестами

- Regression конфигурации и Pydantic strict validation для локальных OCR/ASR/Vision настроек.
- Tesseract unavailable status, TSV parsing, координаты/confidence, cache hit и rebind provenance.
- Faster Whisper missing/incomplete local model behavior, controlled local-model adapter, word timestamps, CPU settings, cache/provenance, no-speech and overlap merge.
- Subtitle cues and ASR timeline merge with both provenance references.
- Vision payload/schema response, failure provenance, AI cache hit without second mock HTTP chat call.
- Partial enrichment, artifact loss and exhausted operation budget preserve original envelope.
- Full core, document, recursive archive/cache and FFmpeg regression.

Mocked OCR/ASR/Ollama transports test software contracts only. They are not real model quality evidence.

## Host acceptance for v0.3.2

On Windows with Tesseract, `rus`/`eng` data, local Faster Whisper package/model, FFmpeg and Ollama ready:

1. Run `scripts/generate_multimodal_fixtures.py`; supply an actual recorded Russian speech WAV or set `EDUAGENT_TEST_SPEECH_WAV`. Do not count the generated silent video as ASR coverage.
2. Run `eduagent doctor --config configs/local.yaml` and `eduagent ai doctor --config configs/local.yaml --test-request` with `OLLAMA_NO_CLOUD=1`.
3. Run `eduagent enrich` and inspect OCR blocks/bounds, ASR segments/word timing, Vision structured outputs, per-artifact provenance, status and cache metadata.
4. Run `scripts/benchmark_multimodal.py` twice against the same envelopes; compare first/repeat duration, real model call count/cache hits and operation statuses. Compute WER/CER only with a SHA-matched reference recording.
5. Repeat with external networking disabled. Local URL restrictions and `OLLAMA_NO_CLOUD` are not, by themselves, proof of whole-machine offline behavior.
6. Run the complete pytest suite after host dependencies are installed. Record passed/failed/skipped/warnings and versions; do not merge mock metrics with real inference metrics.

See `docs/DEVELOPMENT_STATUS.md` for exact current host commands and what remains unverified.

