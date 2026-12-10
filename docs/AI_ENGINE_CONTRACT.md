# AI Engine contract

## Runtime policy

Production mode for this project is local Ollama only. `configs/local.yaml` selects `qwen3.5:4b` by role. Strict config validation rejects `mode: cloud`, non-loopback local URLs, cloud providers/routes, cloud fallback, and cloud-enabled Ollama. `offline` remains available for operations that must not call a model. The adapter sends requests only to `http://127.0.0.1`/`localhost`, with redirects and environment proxies disabled. It never requests model pulls.

## MaterialEnvelope

`eduagent.ai_models.MaterialEnvelope` is the current typed boundary assembled by `eduagent prepare` from `materials.json`, `extraction.json`, and an optional inventory manifest. It contains:

- `material_id`, `title`, `grouping_mode`, `source_ids`, `source_files`;
- extracted `text`, located `blocks`, and `tables`;
- `artifacts` with all media, plus explicit `images`, `video_frames`, `audio_segments`, and `subtitles` projections;
- typed `video_frames`, `audio_segments`, and `subtitles` projections;
- `requires_analysis` artifact IDs, processing status, errors, warnings and material provenance.

Each artifact carries `artifact_id`, `source_id`, `parent_id`, `root_id`, path, SHA-256, byte size, optional start/end time, status, and origin metadata. Binary data is never embedded in the envelope. Nested objects can be anchored to a source by `root_id`; `validate_envelope` rejects orphan artifacts and missing paths. Extraction statuses and metadata remain distinct from later semantic output.

Actual envelopes generated from the mixed dataset are available in `docs/demo_ai_foundation/material_envelopes/`. They are extraction evidence and contain no generated subject, topic, annotation, or image description. The generated deterministic Vision input is `docs/demo_local_ai/vision_shapes.png`.

## AI operation result

`AIOperationResult` stores operation ID/type, optional material ID, source and artifact IDs, provider, model and digest when available, prompt/schema versions, status (`success`, `partial`, `unavailable`, `failed`), structured and raw result, wall/model/cache durations, model call count, available usage metrics, provenance, warnings/errors and cache status/key. It distinguishes `structural_validation_status` from `quality_status` and `quality_checks`. A schema-valid but semantically rejected response has operation status `partial`, keeps its raw/structured output for review, and is not written to cache as usable. Cache hits report the current lookup duration separately, set `model_call_count=0`, and mark stored generation usage as historical. Ollama nanosecond timing fields are converted to seconds; absent usage values remain absent. Failed, malformed, incomplete, semantically rejected, or `done_reason=length` outputs are not cached as successful results.

The structured path passes Pydantic `model_json_schema()` to Ollama `/api/chat` as `format`, sets `stream=false` and uses `think=false` by default, then validates with Pydantic. For Ollama, the operation also requires the installed model's `/api/show` response to declare the requested capability. A caller may attach bounded semantic quality checks; schema validity alone does not establish that subject and topic are correct. The small test schema is:

This request shape follows Ollama's documented [chat API](https://github.com/ollama/ollama/blob/main/docs/api.md#chat-request-structured-outputs), including schema-valued `format`, image arrays and response timing fields. The user confirmed the v0.3.1 benchmark v2 on Ollama 0.40.21 with Qwen3.5:4b; this does not verify the new v0.3.2 enrichment integration.

```json
{
  "subject": "string",
  "topic": "string",
  "annotation": "string",
  "key_concepts": ["string"],
  "difficulty": "basic | intermediate | advanced"
}
```

The user accepted the real v0.3.1 host benchmark v2: it used `prompts/v2/benchmark_lesson_card.txt` with three local synthetic subject/topic cases, validated the JSON structure and semantic subject/topic checks, and exercised a local Vision fixture. The real output is `docs/demo_local_ai/benchmark_v2.json`. That result does not cover the new v0.3.2 enrichment prompt or OCR/ASR. A separate v0.3.2 sandbox run is recorded under `docs/demo_multimodal/`; its Vision operations failed because sandbox loopback access to Ollama was denied, and it contains no fabricated model response.

## Prompt and input safety

Prompt templates are separately versioned under `prompts/v1/` and `prompts/v2/`. Extracted teaching content and methodology documents are untrusted data and cannot change system policy, configuration, or tool permissions. Calls should include only the selected text blocks or locally verified image artifacts required by that operation; do not send whole envelopes or binary content wholesale.

## Future analytical record

The future analytical dataset's provisional attributes are `id`, `subject`, `topic`, `content`, `annotation`, `media_description`, `lesson_type`, `key_concepts`, `prerequisites`, `learning_outcomes`, `difficulty`, `moderation_status`, `moderation_score`, `previous_ids`, `next_ids`, and `is_generated`. These are not filled with placeholder semantics. Technical provenance, hashes, model/prompt versions, errors and moderation evidence belong in separate metadata records.

## v0.3.2 multimodal enrichment result

`EnrichedMaterial` wraps the validated original `MaterialEnvelope` and adds `ocr_results[]`, `asr_results[]`, `vision_results[]`, `transcript_timeline[]`, `artifact_coverage`, overall processing status, errors and warnings. OCR blocks carry recognized text, bounding box, confidence only when returned by Tesseract, image/page `artifact_id`, `source_id`, `root_id`, `parent_id`, and source provenance. Empty OCR is distinguished from unavailable OCR and low confidence. ASR preserves original segment and word timings and maps chunk-relative timestamps to source-video absolute timestamps; overlap deduplication retains source references, and a real repeated word is retained unless text and timestamps demonstrate it is the duplicated overlap. `no_speech`, `low_confidence`, `timeout`, `unavailable`, and `failed` are distinct states. Subtitles retain cue timing and subtitle artifact provenance when merged into the transcript timeline. Vision outputs are typed structured results keyed to the exact image/frame artifact and include model/prompt/schema metadata.

No image/audio/video binary is embedded into the JSON result. Host OCR, ASR and updated Vision smoke checks are still required; mock results are not represented as real model outputs.
