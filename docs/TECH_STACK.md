# Technology stack

This document records current choices and distinguishes implemented components from later stages. Target: Windows 10, Python 3.12, i7-8700 class CPU, 32 GB RAM, no guaranteed discrete GPU.

| Area | Current choice | State / rationale |
|---|---|---|
| Runtime | Python 3.12, existing `.venv`, `uv.lock` | Current Windows validation used Python 3.12.10. |
| Configuration/contracts | YAML + Pydantic v2 | Strict `extra=forbid`; `configs/local.yaml` is regression-tested. |
| Extraction | Existing modular Python extractors, PyMuPDF, python-docx, python-pptx, openpyxl, Pillow, FFmpeg | v0.2.7 retained; extraction outputs have provenance and cache. |
| Local LLM | Ollama HTTP API on loopback; configured model `qwen3.5:4b` | User accepted real v0.3.1 host benchmark v2 (text, structured JSON, semantic subject/topic checks and Vision fixture). v0.3.2 enrichment integration still requires its own live host run. No model auto-download. |
| AI response validation | Pydantic model validation against native Ollama JSON Schema output | Mock-transport-tested. `done=false` or token-limit completion is not accepted as success. |
| AI cache | SHA-256 content-addressed, atomic JSON, validated results only | Includes operation inputs, schema/prompt versions, model/digest and generation parameters. Ollama cache is bypassed if digest is unknown. Optional quality checks prevent semantic failures from being treated as usable cached results. Image cache additionally hashes the original artifact and preprocessing settings. |
| Local vision preparation | Pillow, in-memory RGB/JPEG normalization, size/pixel limits | API payload covered by tests. User previously confirmed v0.3.1 live Vision; the v0.3.2 enrichment run still awaits loopback access outside the sandbox. |
| Database | PostgreSQL + SQLAlchemy + psycopg | Later v0.4; not installed for this stage. |
| ASR/OCR | Faster Whisper / Tesseract | Installed and locally detected for v0.3.2: Faster Whisper 1.2.1, CTranslate2 4.9.2, Tesseract 5.4.0 with rus/eng/osd (user-confirmed). The model directory is present; speech transcription is pending the reference recording. |
| Education graph | NetworkX or equivalent | v0.5. |
| UI | Streamlit | v0.8. |

## Local-first operating rules

- Working AI profile is `mode: local`, `provider: ollama`, loopback URL only.
- Cloud mode is rejected by Pydantic config; cloud provider routes and fallback are rejected in local mode. No API key is required.
- `think: false`, `max_concurrency: 1`, CPU-compatible operation, bounded context/output and request timeout are configured.
- The HTTP client does not use OS/user HTTP proxy environment settings and refuses redirects. Ollama's separate cloud feature must be disabled via `OLLAMA_NO_CLOUD=1`; an external-network-disconnected host test is still needed to verify full offline operation.
- The configuration can set separate role models for text, image, moderation, generation and embeddings. The embedding role stays empty unless a model is deliberately configured.

## Installation and portability

Do not redownload installed model weights. On another host, install Ollama in advance, transfer its complete local model store with Ollama stopped (or use an Ollama-supported export/import workflow), confirm `ollama list`, and run `eduagent ai doctor`. Offline installation also requires Python wheels and system installers cached beforehand. `v1.0` packaging will create a tested portable bundle; it is not part of this stage.

## v0.3.2 additions and validation state

- OCR: local Tesseract adapter with language-data checks, TSV word boxes/confidence, preprocessing, bounded input/time and content-addressed cache. Tesseract 5.4.0 with rus/eng is ready; a real scan smoke passed, broader recognition quality remains to be evaluated.
- ASR: `faster-whisper==1.2.1`, local-only model directory and CPU/int8 path. The model is never downloaded; startup checks `config.json`, `model.bin` and `tokenizer.json` to avoid tokenizer lookup. User confirmed local model loading; real EduAgent transcription and WER/CER await the reference recording.
- Vision: existing Ollama provider and structured response/cache path; selected artifacts are hash-checked and normalized with Pillow. The updated v0.3.2 prompt path is mocked in tests; the live loopback service was inaccessible in this sandbox.
- `configs/local.yaml` strictly validates nested OCR/ASR/Vision limits. `eduagent enrich` and `scripts/benchmark_multimodal.py` are available.
- Latest complete automated tests: see [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md). Benchmark is intended for target-host timing and must not be interpreted as a speed guarantee for the i7-8700.

