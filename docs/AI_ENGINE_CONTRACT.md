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

This request shape follows Ollama's documented [chat API](https://github.com/ollama/ollama/blob/main/docs/api.md#chat-request-structured-outputs), including schema-valued `format`, image arrays and response timing fields. The user confirmed that the earlier EduAgent version used this API on Ollama 0.40.21; the updated prompt and acceptance checks still need a new host run.

```json
{
  "subject": "string",
  "topic": "string",
  "annotation": "string",
  "key_concepts": ["string"],
  "difficulty": "basic | intermediate | advanced"
}
```

The user's earlier host run confirmed Ollama 0.40.21, Qwen3.5:4b text/JSON API use and recognition of both shapes in the Vision image. Its real output is preserved at `docs/demo_local_ai/history/benchmark_host_acceptance_2026-12-10.json`. That run exposed a structurally valid but semantically incorrect lesson card. The updated benchmark v2 uses `prompts/v2/benchmark_lesson_card.txt` and three local synthetic subject/topic cases. The new benchmark has not completed against the live model in the Codex sandbox: the connection to `127.0.0.1:11434` was denied. An unavailable diagnostic is recorded separately as `docs/demo_local_ai/benchmark_codex_environment.json`; it contains no model response.

## Prompt and input safety

Prompt templates are separately versioned under `prompts/v1/` and `prompts/v2/`. Extracted teaching content and methodology documents are untrusted data and cannot change system policy, configuration, or tool permissions. Calls should include only the selected text blocks or locally verified image artifacts required by that operation; do not send whole envelopes or binary content wholesale.

## Future analytical record

The future analytical dataset's provisional attributes are `id`, `subject`, `topic`, `content`, `annotation`, `media_description`, `lesson_type`, `key_concepts`, `prerequisites`, `learning_outcomes`, `difficulty`, `moderation_status`, `moderation_score`, `previous_ids`, `next_ids`, and `is_generated`. These are not filled with placeholder semantics. Technical provenance, hashes, model/prompt versions, errors and moderation evidence belong in separate metadata records.
