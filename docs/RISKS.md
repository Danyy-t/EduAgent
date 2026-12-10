# Technical risks and mitigations

| Risk | Effect | Mitigation / fallback |
|---|---|---|
| Local Ollama is unavailable or model is absent | AI operations cannot run | Doctor reports exact local connection/model issue; no download or cloud fallback; preserve extraction outputs and resume later. |
| Offline isolation has not yet been proven end-to-end | A local service/runtime could still have independent network behavior | Set `OLLAMA_NO_CLOUD=1`; perform host test with external networking disabled. Loopback-only URL, proxy disabling and redirect refusal constrain EduAgent's Ollama client but do not alone prove whole-system isolation. |
| Model output is slow on CPU or task exceeds the 2-hour budget | Only part of the dataset receives AI analysis | Sequential default, `think=false`, bounded context/output, cache, persistent intermediate results and shared request deadline. Home measurements are not transferable to the i7-8700 target; measure on target hardware. |
| Model hits `num_predict` or returns invalid JSON | A structured result could be incomplete | Native JSON Schema + Pydantic validation; check `done`/`done_reason`; failed or partial responses are not treated as success/cache hits. Retrying is bounded. A semantically wrong but structurally valid answer is separately visible through quality checks and is not stored as a usable cache result when checks are supplied. |
| A local model emits plausible but incorrect subject/topic fields | Downstream dataset can look valid while carrying wrong semantics | Keep raw response, source/material provenance and independent quality checks; never equate schema validity with factual correctness. The earlier real response demonstrated this risk; prompt v2 and multi-discipline host benchmark are not yet revalidated against Qwen. |
| Qwen model metadata does not report capabilities consistently across Ollama versions | Doctor may not prove a specific model supports Vision | Check `/api/show` and report actual returned capability metadata; perform real image request on host before accepting Vision. The current sandbox did not reach Ollama. |
| Vision image is oversized or pathological | Memory pressure or long preprocessing | Verify bytes/hash, pixel count, resize in memory, preserve original. Decompression/decoder edge cases still need adversarial image tests. |
| Model hallucination or weak Russian educational reasoning | Incorrect analysis or moderation | Keep evidence, uncertainty and model/prompt provenance; treat as proposal requiring validation. Semantic agents are not yet implemented. |
| Local model weights or Python dependencies are unavailable offline on event machine | Setup failure during timed task | Pre-stage installers, wheel cache and Ollama model store; validate a full offline setup on a clean Windows machine. |
| Extraction artifact space is exceeded during write | Temporary disk overrun | Existing limits and post-write cleanup; strict pre-write disk quota is not implemented. See extraction backlog. |
| Unknown shortened assignment / up to 30% variation | Some steps may not apply | Configurable stages, source/grouping adapters, role model configuration and reusable templates. Exact shortened task remains unknown. |

## Backlog

- Re-run host verification after v2 prompt/cache changes: real local JSON semantics across three disciplines, Vision with regenerated fixture, model digest fallback, cache and force behavior, and truncated output.
- Perform a full offline isolation run with external networking disabled; current sandbox cannot reach host Ollama.
- Enforce a shared pipeline deadline and durable resumable queue around model operations.
- Test malformed, huge and animated images; apply safe EXIF orientation and pixel caps.
- Validate target-machine throughput and total task completion time; do not infer competition speed from home measurements.
- Later stages: Faster Whisper, Tesseract, semantic analysis/moderation/generation, PostgreSQL, education graph, UI, packaging.
- Existing extraction backlog: strict pre-write scratch-space bounds; scene detection, pHash, rare formats and additional track/subtitle coverage remain deferred.
