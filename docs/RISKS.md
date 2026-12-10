# Technical risks and mitigations

| Risk | Effect | Mitigation / fallback |
|---|---|---|
| Ollama is unavailable or model is absent | Live Vision and AI operations cannot run | `ai doctor` reports the local connection/model issue; no download or cloud fallback; extraction/OCR/ASR outputs remain available. |
| Full offline isolation has not yet been confirmed for this v0.3.2 host run | Runtime could attempt an unexpected network operation | Set `OLLAMA_NO_CLOUD=1` and `HF_HUB_OFFLINE=1`; run acceptance with external network disconnected. Local URL restrictions do not prove whole-system isolation. |
| CPU model throughput is below the available task budget | Some materials remain partial | `think=false`, one request at a time, bounded context/output, operation deadline, resumable JSON and cache; measure on target hardware. |
| Model output is invalid, truncated or semantically wrong | Unreliable structured data | JSON Schema + Pydantic, `done_reason` checks, partial/failed states, raw output/provenance and independent semantic checks. |
| OCR has low accuracy on formulas, small fonts or unusual scans | Text may be incomplete or incorrect | Keep page/image provenance, confidence and OCR status; retain original images for review; evaluate representative contest materials. Real scan smoke passed, broader accuracy is not established. |
| ASR transcript differs from the reference | Speech content could be misrepresented | Preserve complete transcript, timestamps and model metadata; report WER/CER only with verified matching source SHA. The requested recording and EduAgent transcription are pending. |
| Media or image preprocessing consumes excessive time/resources | Processing may hit the 2-hour budget | Bound image dimensions, artifact count, process timeout and shared enrichment budget; inspect partial status and resume through cache. |
| Python/model installation unavailable offline on event machine | Timed setup failure | Current `uv.lock`, wheel environment and local Whisper model are verified; stage Tesseract/Ollama installers and all assets on the target machine before the event. |
| Benchmark is run on a different CPU/GPU from competition hardware | Timing estimate may mislead | Report measured device/model and elapsed time; benchmark the actual target system. Home results do not imply i7-8700 performance. |
| Extraction scratch space is exceeded while writing | Disk overrun | Existing size limits and post-write cleanup; strict pre-write disk quota remains backlog. |
| Assignment changes or shortened module | Some pipeline stages may be unnecessary | Selectable stages, grouping modes and local config; adapt to the actual task without binding to one discipline/schema. |

## v0.3.2 remaining validation

- Tesseract is installed and detected; a real scan smoke passed. Measure accuracy on the provided user fixtures and inspect the saved OCR blocks.
- Faster Whisper 1.2.1 / CTranslate2 4.9.2 and the local model are installed; user verified CPU/int8 offline model loading. Run the EduAgent pipeline on the reference WAV and review actual transcript, WER, CER and cache hit.
- Updated v0.3.2 Vision integration still needs a live `qwen3.5:4b` request; Codex sandbox cannot connect to Ollama loopback.
- The complete pipeline must be run with external networking physically disabled. This workspace has not completed that check.
- Validate actual completion time on the i7-8700 competition computer; no speed promise is inferred from this machine.

## Backlog

- Validate actual host speech transcription and WER/CER for the user-provided phrase.
- Complete online-disconnected OCR/ASR/Vision benchmark and verify cache reuse across process restarts.
- Improve robust handling of malformed/animated images and test high-volume batch memory.
- Enforce strict pre-write temporary-space quota; keep scene detection, pHash, rare formats and additional track/subtitle coverage deferred.
- Future stages: material analysis/moderation, PostgreSQL, education graph, generation, reporting, UI and packaging.
