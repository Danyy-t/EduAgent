"""Local-first generation, analysis, moderation, and durable persistence workflow."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..ai_engine import AIOperationCache, make_provider, structured_operation
from ..analysis import MaterialAnalysisAgent
from ..config import EduAgentConfig
from ..moderation import MethodologicalModerationAgent, ModerationPolicy, moderation_policy_digest
from ..multimodal_models import EnrichedMaterial
from ..providers.base import ProviderError
from ..prompts import prompt_path

GENERATION_PROMPT_VERSION = "v1/selected-topic-lesson"
GENERATION_SCHEMA_VERSION = "generated-lesson-v1"


class GeneratedLessonDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=3, max_length=180)
    content: str = Field(min_length=150, max_length=20000)
    key_concepts: list[str] = Field(min_length=2, max_length=20)
    learning_outcomes: list[str] = Field(min_length=1, max_length=12)


def _digest(value: Any) -> str:
    packed = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(packed).hexdigest()


def _read_prompt(name: str) -> str:
    return prompt_path("v1", "generation", name).read_text(encoding="utf-8")


def _stable_request_id(topic: str, subject: str | None, proposal: dict[str, Any] | None) -> str:
    """Use exact selected request inputs for default idempotency, not semantic deduplication."""
    from ..education import normalize_text
    identity=_digest({"topic":normalize_text(topic),"subject":normalize_text(subject or ""),
        "proposal":proposal or {},"prompt_version":GENERATION_PROMPT_VERSION})
    return str(uuid.uuid5(uuid.NAMESPACE_URL,f"eduagent:generation-request:{identity}"))


def _record_context(records: list[dict[str, Any]], topic: str, *, limit: int = 3) -> list[dict[str, Any]]:
    from ..education import normalize_text
    terms = set(normalize_text(topic).split())
    scored = []
    for row in records:
        text = " ".join([str(row.get("topic", "")), str(row.get("annotation", "")),
            " ".join(row.get("key_concepts", [])), " ".join(row.get("learning_outcomes", []))])
        words = set(normalize_text(text).split())
        score = len(terms & words) / len(terms | words) if terms | words else 0.0
        scored.append((score, row))
    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("id", ""))))
    return [{"material_id": row["id"], "subject": row["subject"], "topic": row["topic"],
        "annotation": row["annotation"], "key_concepts": row["key_concepts"],
        "learning_outcomes": row["learning_outcomes"], "content_excerpt": str(row["content"])[:700]}
        for _, row in scored[:limit]]


def generate_and_moderate(*, config: EduAgentConfig, repository, policy: ModerationPolicy,
                          topic: str, subject: str | None = None, proposal: dict[str, Any] | None = None,
                          request_id: str | None = None, force: bool = False,
                          output_dir: Path | None = None, provider=None) -> dict[str, Any]:
    """Generate a user-selected candidate and retain its actual analysis/moderation decision."""
    if config.ai.provider != "ollama" or config.ai.mode != "local" or config.ai.cloud_enabled or config.ai.allow_fallback:
        raise ProviderError("Generation requires strict local Ollama configuration; cloud/fallback is forbidden")
    topic = topic.strip()
    if not topic or len(topic) > 240:
        raise ValueError("A user-selected topic of 1–240 characters is required")
    # Repeating the exact same user selection maps to the same logical generated
    # material. An explicit new request_id is available when a distinct candidate
    # is intentionally requested; no semantic merging of different topics occurs.
    request_id = str(uuid.UUID(request_id)) if request_id else _stable_request_id(topic,subject,proposal)
    material_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"eduagent:generated:{request_id}"))
    source_id = f"generated:{request_id}"
    provider = provider or make_provider(config.ai)
    generation_route = config.ai.routes.get("generation")
    model = (config.ai.model_roles.get("generation")
             or (generation_route.model if generation_route else None)
             or config.ai.models.get("default"))
    if not model:
        raise ValueError("No local generation model is configured")

    approved_rows = repository.approved_records()
    context_rows = _record_context(approved_rows, topic)
    request_data = {"selected_topic": topic, "requested_subject": subject,
        "proposal": proposal or {}, "approved_context": context_rows}
    prompt = _read_prompt("lesson.txt").format(
        request_json=json.dumps(request_data, ensure_ascii=False, separators=(",", ":")))
    cache = AIOperationCache(config.ai.cache_dir / "generation") if config.ai.cache_enabled else None
    operation = structured_operation(provider, prompt, model=model, schema=GeneratedLessonDraft,
        system=_read_prompt("system.txt"), operation_type="educational_material_generation",
        cache=cache, cache_context={"request_id": request_id, "selected_topic": topic,
            "requested_subject": subject, "proposal": proposal or {},
            "approved_context_ids": [item["material_id"] for item in context_rows]},
        material_id=material_id, source_ids=[source_id],
        provenance={"request_id": request_id, "selected_topic": topic, "requested_subject": subject,
            "approved_context_ids": [item["material_id"] for item in context_rows]},
        force=force, prompt_version=GENERATION_PROMPT_VERSION,
        schema_version=GENERATION_SCHEMA_VERSION, deadline=getattr(provider, "deadline", None))
    if operation.status != "success" or not operation.structured_result:
        return {"status": operation.status, "material_id": material_id, "request_id": request_id,
            "generation_operation": operation.model_dump(mode="json"), "persisted": False}
    draft = GeneratedLessonDraft.model_validate(operation.structured_result)
    content_digest = hashlib.sha256(draft.content.encode("utf-8")).hexdigest()
    fingerprint = {"source_id": source_id, "uri": f"generated://{request_id}",
        "sha256": content_digest, "size_bytes": len(draft.content.encode("utf-8")),
        "filename": f"{material_id}.generated.txt", "generated": True,
        "generation_operation_id": operation.operation_id}
    envelope = {"material_id": material_id, "title": draft.title, "grouping_mode": "file",
        "source_ids": [source_id], "source_files": [fingerprint], "text": draft.content,
        "blocks": [{"type": "paragraph", "source_id": source_id, "block_index": 0, "text": draft.content}],
        "tables": [], "artifacts": [], "requires_analysis": [], "processing_status": "success",
        "warnings": [], "errors": [], "provenance": {"generated": True, "request_id": request_id,
            "generation_operation_id": operation.operation_id}}
    enriched = EnrichedMaterial(material_id=material_id, title=draft.title, source_ids=[source_id],
        original_envelope=envelope, original_text=draft.content, merged_content=envelope["blocks"],
        artifact_coverage={"status": "complete", "required_media_count": 0, "covered_media_count": 0},
        processing_status="success")

    sync_lock = repository.acquire_sync_lock()
    run_id = None
    try:
        deadline_at = datetime.now(timezone.utc) + timedelta(seconds=config.ai.overall_budget_seconds)
        run_id = repository.start_run(deadline_at=deadline_at)
        analysis = MaterialAnalysisAgent(config, provider=provider).analyze(enriched, force=force)
        analysis = analysis.model_copy(update={"record": analysis.record.model_copy(update={"is_generated": True})})
        policy_digest = moderation_policy_digest(policy)
        pipeline_digest = _digest({"generation_prompt": GENERATION_PROMPT_VERSION,
            "generation_schema": GENERATION_SCHEMA_VERSION, "model": model,
            "analysis_prompt": analysis.metadata.prompt_version, "analysis_schema": analysis.metadata.schema_version,
            "policy_digest": policy_digest})
        repository.store_policy(policy, policy_digest=policy_digest, run_id=run_id)
        repository.store_analysis(analysis, content_digest=content_digest,
            pipeline_digest=pipeline_digest, source_fingerprints=[fingerprint], run_id=run_id,
            stage_states={"generation": "success", "analysis": analysis.metadata.status, "moderation": "pending"},
            coverage=analysis.metadata.completeness, provenance={"generated": True, "request_id": request_id,
                "generation_operation": operation.model_dump(mode="json"),
                "analysis_input_digest": analysis.metadata.input_digest,
                "approved_context_ids": [item["material_id"] for item in context_rows]},
            policy_digest=policy_digest)
        repository.add_stage(run_id=run_id, material_id=material_id, stage="generation",
            input_digest=_digest(request_data), output_digest=_digest(draft.model_dump(mode="json")),
            status="success", details={"request_id": request_id, "operation_id": operation.operation_id,
                "prompt_version": GENERATION_PROMPT_VERSION})
        repository.add_stage(run_id=run_id, material_id=material_id, stage="analysis",
            input_digest=content_digest, output_digest=_digest(analysis.record.model_dump(mode="json")),
            status=analysis.metadata.status, details={"input_digest": analysis.metadata.input_digest,
                "prompt_version": analysis.metadata.prompt_version})

        moderator = MethodologicalModerationAgent(config, provider=provider)
        _, moderation = moderator.moderate(analysis, enriched, policy, force=force)
        repository.store_moderation(moderation, content_digest=content_digest,
            policy_digest=policy_digest, policy=policy)
        repository.add_stage(run_id=run_id, material_id=material_id, stage="moderation",
            input_digest=content_digest, output_digest=_digest(moderation.model_dump(mode="json")),
            status=moderation.status, details={"decision": moderation.decision, "policy_digest": policy_digest})
        final_status = "success" if analysis.metadata.status == "success" and moderation.status == "success" else "partial"
        repository.finish_run(run_id, final_status, {"material_id": material_id, "generated": True,
            "moderation_decision": moderation.decision, "analysis_status": analysis.metadata.status,
            "moderation_status": moderation.status})
    except Exception as exc:
        if run_id:
            repository.finish_run(run_id, "failed", {"material_id": material_id, "generated": True},
                [{"stage": "generation_workflow", "type": type(exc).__name__, "message": str(exc)}])
        raise
    finally:
        sync_lock.release()

    result = {"status": final_status, "material_id": material_id, "request_id": request_id,
        "generation_operation": operation.model_dump(mode="json"),
        "analysis": analysis.model_dump(mode="json"), "moderation": moderation.model_dump(mode="json"),
        "approved_for_use": moderation.decision == "approved" and moderation.status == "success",
        "persisted": True, "run_id": run_id}
    if output_dir:
        output_dir = Path(output_dir); output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / f"generated-{material_id}.json"
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)
        result["report_path"] = str(path)
    return result
