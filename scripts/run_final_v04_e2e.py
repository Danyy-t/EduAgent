"""Run a bounded real-local-AI end-to-end check through production sync_sources.

This runner has no fake providers. It requires an already provisioned, empty,
DML-only PostgreSQL acceptance schema and the locally installed Ollama model.
It generates only synthetic input documents inside its output directory.
"""
from __future__ import annotations

import argparse
import csv
import contextvars
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(temp, path)


def _generate_fixtures(folder: Path) -> tuple[Path, Path, dict[str, Any]]:
    from docx import Document
    from docx.shared import Inches
    from PIL import Image, ImageDraw, ImageFont

    inputs = folder / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    # Keep a deterministic, clearly synthetic image inside the document. Its
    # visual marks are intentionally simple so a reviewer can check Vision.
    image_path = folder / "linear_regression_diagram.png"
    image = Image.new("RGB", (900, 560), "white")
    draw = ImageDraw.Draw(image)
    draw.line((120, 470, 820, 470), fill="#333333", width=5)
    draw.line((120, 470, 120, 65), fill="#333333", width=5)
    draw.line((170, 415, 735, 115), fill="#d62728", width=9)
    points = [(220, 385), (320, 320), (420, 280), (530, 220), (640, 185), (735, 125)]
    for x, y in points:
        draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill="#1f77b4")
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 32)
    except OSError:
        font = ImageFont.load_default()
    draw.text((350, 20), "Линейная регрессия: y = a + bx", fill="#111111", font=font)
    draw.text((790, 480), "X", fill="#111111", font=font)
    draw.text((70, 55), "Y", fill="#111111", font=font)
    image.save(image_path, format="PNG")

    doc = Document()
    doc.add_heading("Линейная регрессия для прогноза", level=1)
    paragraphs = [
        "Линейная регрессия — метод машинного обучения для прогнозирования числового значения по одному или нескольким признакам.",
        "Модель описывает зависимость формулой y = a + bx, где a является свободным членом, а b — коэффициентом наклона прямой.",
        "При обучении алгоритм подбирает коэффициенты по обучающим наблюдениям и оценивает ошибку прогноза на примерах.",
        "Например, по площади квартиры можно оценить её цену, если известны данные о нескольких ранее проданных объектах.",
        "График показывает наблюдения и линию прогноза. Точки расположены около линии, но отклонения отражают остаточную ошибку.",
        "Перед применением следует проверить качество данных, единицы измерения и поведение модели на отложенной выборке.",
        "После урока обучающийся сможет объяснить коэффициенты модели, построить простой прогноз и назвать ограничение линейного предположения.",
    ]
    for text in paragraphs:
        doc.add_paragraph(text)
    doc.add_picture(str(image_path), width=Inches(5.8))
    doc.add_paragraph("Иллюстрация 1. Точки наблюдений и линейная модель прогноза.")
    doc.save(inputs / "lesson_regression.docx")

    (inputs / "short_statistics.txt").write_text(
        "Статистика описывает данные. Медиана делит упорядоченный ряд пополам. "
        "Она устойчива к отдельным большим значениям. Это краткая учебная заметка.",
        encoding="utf-8",
    )
    policy_path = folder / "synthetic_methodology.md"
    policy_path.write_text(
        "# Синтетическое правило для технического E2E, не конкурсная методичка\n\n"
        "Каждый учебный материал должен содержать не менее 40 слов.\n",
        encoding="utf-8",
    )
    expectations = {
        "lesson_regression.docx": {
            "expected_decision": "approved",
            "subject_terms": ["машин", "математ", "информ"],
            "topic_terms": ["линейн", "регресс"],
            "content_terms": ["коэффициент", "прогноз"],
            "vision_terms": ["лини", "точ"],
            "requires_image_analysis": True,
        },
        "short_statistics.txt": {
            "expected_decision": "rejected",
            "subject_terms": ["статист", "математ", "информ"],
            "topic_terms": ["медиан", "описательн", "статист"],
            "content_terms": ["медиана", "данные"],
            "requires_image_analysis": False,
        },
    }
    expectation_path = folder / "expected_outcomes.json"
    expectation_path.write_text(json.dumps(expectations, ensure_ascii=False, indent=2), encoding="utf-8")
    return inputs, policy_path, expectations


def _build_runtime_config(base_path: Path, inputs: Path, policy: Path, output: Path,
                          schema: str, budget: int):
    import yaml
    from eduagent.config import EduAgentConfig, load_config

    base = load_config(base_path)
    app = base.app.model_copy(update={
        "results_dir": output / "pipeline-results",
        "cache_dir": output / "cache" / "extraction",
    })
    source = base.source.model_copy(update={
        "locations": [str(inputs.resolve())],
        "grouping_mode": "file",
    })
    storage = base.storage.model_copy(update={
        "enabled": True,
        "dsn_env": "EDUAGENT_INCREMENTAL_TEST_DSN",
        "schema_name": schema,
        "allow_schema_create": False,
    })
    ai = base.ai.model_copy(update={
        "provider": "ollama", "mode": "local", "cloud_enabled": False,
        "allow_fallback": False, "fallback_provider": None,
        "max_concurrency": 1, "max_retries": min(base.ai.max_retries, 1), "think": False,
        "overall_budget_seconds": budget,
        "cache_dir": output / "cache" / "ai",
    })
    multimodal = base.multimodal.model_copy(update={
        "overall_budget_seconds": budget,
        "cache_dir": output / "cache" / "enrichment",
    })
    analysis = base.analysis.model_copy(update={
        "enabled": True, "overall_budget_seconds": budget,
        "output_dir": output / "analysis",
        "cache_dir": output / "cache" / "analysis",
    })
    moderation = base.moderation.model_copy(update={
        "enabled": True, "requirements_path": policy.resolve(),
        "overall_budget_seconds": budget,
        "output_dir": output / "moderation",
        "cache_dir": output / "cache" / "moderation",
    })
    config = EduAgentConfig.model_validate(base.model_dump(mode="python", by_alias=True) | {
        "app": app.model_dump(mode="python"),
        "source": source.model_dump(mode="python"),
        "storage": storage.model_dump(mode="python", by_alias=True),
        "ai": ai.model_dump(mode="python"),
        "multimodal": multimodal.model_dump(mode="python"),
        "analysis": analysis.model_dump(mode="python"),
        "moderation": moderation.model_dump(mode="python"),
    })
    config_path = output / "runtime_config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(yaml.safe_dump(config.model_dump(mode="json", by_alias=True),
        allow_unicode=True, sort_keys=False), encoding="utf-8")
    # Paths in the in-memory config are already absolute; runtime config is also
    # persisted for a reproducible host rerun, with only the environment key.
    return config, config_path


def _instrument_production_calls() -> tuple[dict[str, float], list[dict[str, Any]], Callable[[], None]]:
    from eduagent.analysis import MaterialAnalysisAgent
    from eduagent.enrichment import MultimodalEnrichmentEngine
    from eduagent.extractors.service import ExtractionService
    from eduagent.moderation import MethodologicalModerationAgent
    from eduagent.providers.ollama import OllamaProvider
    import eduagent.storage.sync as sync_module

    stage_seconds: dict[str, float] = {}
    model_requests: list[dict[str, Any]] = []
    restorers: list[Callable[[], None]] = []
    active_material_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
        "eduagent_e2e_material_id", default=None)

    def wrap(owner, attr: str, label: str, material_id_from_args=None) -> None:
        original = getattr(owner, attr)
        def timed(*args, **kwargs):
            started = time.monotonic()
            material_id = material_id_from_args(args, kwargs) if material_id_from_args else None
            token = active_material_id.set(material_id) if material_id else None
            try:
                return original(*args, **kwargs)
            finally:
                stage_seconds[label] = stage_seconds.get(label, 0.0) + (time.monotonic() - started)
                if token is not None:
                    active_material_id.reset(token)
        setattr(owner, attr, timed)
        restorers.append(lambda owner=owner, attr=attr, original=original: setattr(owner, attr, original))

    def arg_material(index: int, attribute: str = "material_id"):
        return lambda args, kwargs: getattr(args[index], attribute, None) if len(args) > index else None

    wrap(sync_module, "inventory_paths", "inventory_hash")
    wrap(sync_module, "group_files", "grouping")
    wrap(ExtractionService, "run", "extraction")
    wrap(MultimodalEnrichmentEngine, "enrich", "multimodal_enrichment", arg_material(0))
    wrap(MaterialAnalysisAgent, "analyze", "analysis", arg_material(0))
    wrap(MethodologicalModerationAgent, "extract_policy", "policy_extraction")
    wrap(MethodologicalModerationAgent, "moderate", "moderation", arg_material(1))

    original_request = OllamaProvider._request
    def observed_request(self, method, endpoint, **kwargs):
        started = time.monotonic()
        try:
            response = original_request(self, method, endpoint, **kwargs)
        except Exception as exc:
            if method == "POST" and endpoint == "/api/chat":
                model_requests.append({"status": "failed", "error_type": type(exc).__name__,
                    "duration_seconds": time.monotonic() - started,
                    "material_id": active_material_id.get()})
            raise
        finally:
            duration = time.monotonic() - started
            label = "ollama_chat_http" if endpoint == "/api/chat" else "ollama_metadata_http"
            stage_seconds[label] = stage_seconds.get(label, 0.0) + duration
        if method == "POST" and endpoint == "/api/chat":
            body = kwargs.get("json") or {}
            stat = {key: response.get(key) for key in (
                "total_duration", "load_duration", "prompt_eval_count", "prompt_eval_duration",
                "eval_count", "eval_duration", "done_reason", "done") if key in response}
            stat["status"] = "success" if response.get("done") is True else "partial"
            stat["model"] = body.get("model")
            stat["material_id"] = active_material_id.get()
            stat["duration_seconds"] = duration
            for key in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration"):
                value = stat.get(key)
                if isinstance(value, int):
                    stat[key + "_seconds"] = value / 1_000_000_000
            eval_count, eval_ns = stat.get("eval_count"), stat.get("eval_duration")
            if isinstance(eval_count, int) and isinstance(eval_ns, int) and eval_ns > 0:
                stat["tokens_per_second"] = eval_count / (eval_ns / 1_000_000_000)
            model_requests.append(stat)
        return response
    OllamaProvider._request = observed_request
    restorers.append(lambda: setattr(OllamaProvider, "_request", original_request))

    def restore() -> None:
        for action in reversed(restorers):
            action()
    return stage_seconds, model_requests, restore


def _db_snapshot(repository) -> dict[str, Any]:
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session
    from eduagent.analysis import AnalyticalRecord
    from eduagent.storage.postgres import (
        CriterionEvaluationRow, MaterialProcessingRow, MaterialRow, MaterialSourceRow,
        MaterialStageRow, MaterialVersionRow, MethodologyPolicyRow, ModerationResultRow,
        ProcessingRunRow, SourceAliasRow, SourceIdentityRow,
    )

    tables = {
        "materials": MaterialRow, "processing": MaterialProcessingRow,
        "versions": MaterialVersionRow, "sources": MaterialSourceRow,
        "source_identities": SourceIdentityRow, "source_aliases": SourceAliasRow,
        "stages": MaterialStageRow, "policies": MethodologyPolicyRow,
        "moderation_results": ModerationResultRow, "criterion_evaluations": CriterionEvaluationRow,
        "runs": ProcessingRunRow,
    }
    with Session(repository.engine) as session:
        counts = {name: session.scalar(select(func.count()).select_from(model)) for name, model in tables.items()}
        rows = session.scalars(select(MaterialRow).order_by(MaterialRow.id)).all()
        records = {row.id: {field: getattr(row, field) for field in AnalyticalRecord.model_fields}
                   for row in rows}
        source_links = session.execute(select(MaterialSourceRow.material_id, MaterialSourceRow.uri,
            MaterialSourceRow.sha256, MaterialSourceRow.active)).all()
        version_rows = session.execute(select(MaterialVersionRow.material_id,
            func.count(MaterialVersionRow.version_id)).group_by(MaterialVersionRow.material_id)).all()
        moderation_rows = session.execute(select(ModerationResultRow.material_id,
            ModerationResultRow.decision, ModerationResultRow.operation_status,
            ModerationResultRow.current, ModerationResultRow.content_digest,
            ModerationResultRow.policy_digest, ModerationResultRow.full_result)).all()
        processing_rows = session.execute(select(MaterialProcessingRow.material_id,
            MaterialProcessingRow.processing_status, MaterialProcessingRow.current_content_digest,
            MaterialProcessingRow.current_policy_digest, MaterialProcessingRow.active)).all()
    current_moderation: dict[str, list[dict[str, Any]]] = {}
    history: dict[str, list[dict[str, Any]]] = {}
    for row in moderation_rows:
        item = {"decision": row.decision, "status": row.operation_status, "current": row.current,
            "content_digest": row.content_digest, "policy_digest": row.policy_digest,
            "full_result": row.full_result}
        history.setdefault(row.material_id, []).append(item)
        if row.current:
            current_moderation.setdefault(row.material_id, []).append(item)
    processing = {row.material_id: {"status": row.processing_status,
        "content_digest": row.current_content_digest, "policy_digest": row.current_policy_digest,
        "active": row.active} for row in processing_rows}
    approved_ids = [item["id"] for item in repository.approved_records()]
    approved_valid = all(
        records.get(material_id, {}).get("moderation_status") == "approved"
        and processing.get(material_id, {}).get("status") == "success"
        and len(current_moderation.get(material_id, [])) == 1
        and current_moderation[material_id][0]["decision"] == "approved"
        and current_moderation[material_id][0]["status"] == "success"
        and current_moderation[material_id][0]["content_digest"]
            == processing[material_id]["content_digest"]
        and current_moderation[material_id][0]["policy_digest"]
            == processing[material_id]["policy_digest"]
        for material_id in approved_ids
    )
    return {
        "counts": counts,
        "records": records,
        "source_links": [{"material_id": row.material_id, "uri": row.uri,
            "sha256": row.sha256, "active": row.active} for row in source_links],
        "versions": {material_id: count for material_id, count in version_rows},
        "moderation_current": current_moderation,
        "moderation_history": history,
        "processing": processing,
        "approved_ids": approved_ids,
        "approved_selection_valid": approved_valid,
    }


def _material_id_by_filename(snapshot: dict[str, Any], filename: str) -> str | None:
    target = filename.casefold()
    matches = {link["material_id"] for link in snapshot["source_links"]
        if Path(link["uri"].replace("file://", "")).name.casefold() == target
        or target in link["uri"].casefold()}
    return next(iter(matches)) if len(matches) == 1 else None


def _phase_checkpoint_usable(snapshot: dict[str, Any], filenames: list[str]) -> tuple[bool, list[str]]:
    """Allow technical replay after a persisted partial run without calling it success."""
    problems = []
    if not snapshot.get("approved_selection_valid", False):
        problems.append("approved_selection_integrity_invalid")
    for filename in filenames:
        material_id = _material_id_by_filename(snapshot, filename)
        if not material_id or material_id not in snapshot.get("records", {}):
            problems.append(f"material_not_persisted:{filename}")
            continue
        state = snapshot.get("processing", {}).get(material_id, {})
        if state.get("status") not in {"success", "partial"}:
            problems.append(f"material_processing_state_not_replayable:{filename}:{state.get('status')}")
    return not problems, problems


def _complete_material_ids(snapshot: dict[str, Any]) -> set[str]:
    return {material_id for material_id, state in snapshot.get("processing", {}).items()
        if state.get("status") == "success" and state.get("active", True)}


def _snapshot_integrity(snapshot: dict[str, Any], filenames: list[str]) -> dict[str, Any]:
    problems = []
    ids = []
    for filename in filenames:
        material_id = _material_id_by_filename(snapshot, filename)
        if not material_id:
            problems.append(f"missing_material_source:{filename}")
            continue
        ids.append(material_id)
        if material_id not in snapshot.get("records", {}):
            problems.append(f"missing_analytical_record:{filename}")
        if snapshot.get("versions", {}).get(material_id, 0) < 1:
            problems.append(f"missing_content_version:{filename}")
        processing = snapshot.get("processing", {}).get(material_id)
        if not processing or not processing.get("active"):
            problems.append(f"missing_active_processing_row:{filename}")
        current = snapshot.get("moderation_current", {}).get(material_id, [])
        if len(current) != 1:
            problems.append(f"expected_one_current_moderation:{filename}")
        elif processing and (current[0].get("content_digest") != processing.get("content_digest")
                or current[0].get("policy_digest") != processing.get("policy_digest")):
            problems.append(f"current_moderation_digest_mismatch:{filename}")
    return {"status": "passed" if not problems else "failed", "problems": problems,
        "expected_materials": len(filenames), "unique_material_ids": len(set(ids))}


def _extraction_is_complete(summary: dict[str, Any] | None) -> bool:
    files = (summary or {}).get("files", [])
    return bool(files) and all(item.get("status") == "success" and not item.get("errors") for item in files)


def _extraction_summary(output: Path) -> dict[str, Any]:
    path = output / "pipeline-results" / "extraction.json"
    if not path.is_file():
        return {"status": "missing", "path": str(path)}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"status": "unreadable", "path": str(path), "error_type": type(exc).__name__}
    def counts(node: dict[str, Any]) -> tuple[int, int]:
        media = len(node.get("media_files", []))
        nested_text = len(node.get("text", ""))
        for child in node.get("children", []):
            child_media, child_text = counts(child)
            media += child_media
            nested_text += child_text
        return media, nested_text
    results = payload.get("results", []) if isinstance(payload, dict) else []
    return {"status": "loaded", "path": str(path), "files_seen": payload.get("files_seen"),
        "error_count": len(payload.get("errors", [])),
        "files": [{"source_id": item.get("source_id"), "status": item.get("status"),
            "extractor": item.get("extractor"), "media_artifact_count": counts(item)[0],
            "extracted_text_chars": counts(item)[1], "warnings": item.get("warnings", []),
            "errors": item.get("errors", [])} for item in results]}


def _analysis_summary(output: Path) -> dict[str, Any]:
    folder = output / "analysis"
    records = []
    if not folder.is_dir():
        return {"status": "missing", "records": records}
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            record, meta = data.get("record", {}), data.get("metadata", {})
            operations = meta.get("operations", [])
            records.append({
                "material_id": record.get("id"), "status": meta.get("status"),
                "subject": record.get("subject"), "topic": record.get("topic"),
                "annotation": record.get("annotation"), "difficulty": record.get("difficulty"),
                "content_chars": len(record.get("content", "")),
                "content_digest": meta.get("input_digest"),
                "structural_validation_status": meta.get("structural_validation_status"),
                "evidence_reference_integrity": meta.get("evidence_reference_integrity"),
                "completeness": meta.get("completeness"), "chunking": meta.get("chunking"),
                "warnings": meta.get("warnings", []), "errors": data.get("errors", []),
                "operations": [{"operation_type": item.get("operation_type"),
                    "status": item.get("status"), "model_call_count": item.get("model_call_count"),
                    "cache_status": item.get("cache_status"), "partial": item.get("partial"),
                    "done_reason": (item.get("usage") or {}).get("done_reason"),
                    "errors": item.get("errors", []), "warnings": item.get("warnings", [])}
                    for item in operations],
            })
        except (OSError, json.JSONDecodeError) as exc:
            records.append({"path": str(path), "status": "unreadable", "error_type": type(exc).__name__})
    return {"status": "loaded" if records else "empty", "records": records}


def _policy_summary(output: Path) -> dict[str, Any]:
    folder = output / "moderation" / "policies"
    policies = []
    if not folder.is_dir():
        return {"status": "missing", "policies": policies}
    for path in sorted(folder.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            policy = payload.get("policy", {})
            policies.append({key: policy.get(key) for key in (
                "policy_id", "source_digest", "extraction_status", "complete", "source_text_complete",
                "structure_valid", "interpretation_consistent", "model_attested_coverage",
                "normative_coverage", "normative_fragments", "usable_for_evaluation",
                "approval_eligibility_basis", "semantic_completeness", "extraction_warnings", "ambiguity_notes")}
                | {"criteria": [{key: item.get(key) for key in (
                    "criterion_id", "name", "kind", "mandatory", "applicability_condition",
                    "verification_method", "threshold", "ambiguous", "ambiguity_reason",
                    "source_quote", "source_quote_verified", "source_ref", "interpretation_source")}
                    for item in policy.get("criteria", [])]})
        except (OSError, json.JSONDecodeError) as exc:
            policies.append({"path": str(path), "status": "unreadable", "error_type": type(exc).__name__})
    return {"status": "loaded" if policies else "empty", "policies": policies}


def _multimodal_summary(output: Path, material_ids: list[str]) -> dict[str, Any]:
    folder = output / "pipeline-results" / "enriched_materials"
    materials = []
    for material_id in material_ids:
        path = folder / f"{material_id}.json"
        if not path.is_file():
            materials.append({"material_id": material_id, "status": "missing"})
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            materials.append({"material_id": material_id, "processing_status": data.get("processing_status"),
                "artifact_coverage": data.get("artifact_coverage"), "warnings": data.get("warnings", []),
                "errors": data.get("errors", []),
                "ocr_results": [{"source_id": item.get("source_id"), "artifact_id": item.get("artifact_id"),
                    "status": item.get("status"), "text": item.get("text"),
                    "provenance": item.get("provenance"), "errors": item.get("errors", [])}
                    for item in data.get("ocr_results", [])],
                "vision_results": [{"source_id": item.get("source_id"), "artifact_id": item.get("artifact_id"),
                    "status": item.get("status"), "description": item.get("description"),
                    "visible_text": item.get("visible_text", []), "provenance": item.get("provenance"),
                    "errors": item.get("errors", [])} for item in data.get("vision_results", [])]})
        except (OSError, json.JSONDecodeError) as exc:
            materials.append({"material_id": material_id, "status": "unreadable", "error_type": type(exc).__name__})
    return {"status": "loaded", "materials": materials}


def _quality(snapshot: dict[str, Any], expectations: dict[str, Any], output: Path) -> dict[str, Any]:
    from eduagent.analysis import AnalyticalRecord
    findings: dict[str, Any] = {}
    for filename, expected in expectations.items():
        material_id = _material_id_by_filename(snapshot, filename)
        if material_id is None or material_id not in snapshot["records"]:
            findings[filename] = {"material_id": material_id, "status": "missing_record"}
            continue
        raw = snapshot["records"][material_id]
        record = AnalyticalRecord.model_validate(raw)
        checks = {
            "all_16_fields_serializable": len(record.model_dump(mode="json")) == 16,
            "source_content_terms_preserved": all(term.casefold() in record.content.casefold()
                for term in expected["content_terms"]),
            "subject_matches_reference_terms": any(term in record.subject.casefold()
                for term in expected["subject_terms"]),
            "topic_matches_reference_terms": any(term in record.topic.casefold()
                for term in expected["topic_terms"]),
            "annotation_nonempty": bool(record.annotation.strip()),
            "list_fields_typed": all(isinstance(value, list) for value in (
                record.key_concepts, record.prerequisites, record.learning_outcomes,
                record.previous_ids, record.next_ids)),
        }
        current = snapshot["moderation_current"].get(material_id, [])
        processing = snapshot["processing"].get(material_id, {})
        actual_decision = current[0]["decision"] if len(current) == 1 else None
        if actual_decision == expected["expected_decision"]:
            decision_interpretation = "matches_predeclared_reference"
        elif actual_decision == "needs_review":
            decision_interpretation = "fail_closed_needs_review; never treat as approved"
        elif actual_decision == "approved" and expected["expected_decision"] != "approved":
            decision_interpretation = "unexpected_approval_requires_manual_safety_review"
        elif actual_decision is None and processing.get("status") in {"failed", "partial", "stale"}:
            decision_interpretation = "technical_or_upstream_processing_incomplete"
        elif actual_decision is None:
            decision_interpretation = "decision_missing_or_not_current"
        else:
            decision_interpretation = "model_or_policy_decision_differs_from_reference; manual review required"
        vision = []
        multimodal_coverage = {}
        ocr_summary = []
        enriched = {}
        enriched_path = output / "pipeline-results" / "enriched_materials" / f"{material_id}.json"
        if enriched_path.is_file():
            try:
                enriched = json.loads(enriched_path.read_text(encoding="utf-8"))
                vision = enriched.get("vision_results", [])
                multimodal_coverage = enriched.get("artifact_coverage", {})
                ocr_summary = [{"status": item.get("status"), "blocks": len(item.get("blocks", [])),
                    "extracted_text_chars": len(item.get("text", "")), "errors": item.get("errors", [])}
                    for item in enriched.get("ocr_results", [])]
            except (OSError, json.JSONDecodeError):
                vision = []
        visual_ok = (not expected["requires_image_analysis"] or any(
            item.get("status") == "success" and bool(item.get("description", "").strip())
            for item in vision))
        vision_text = " ".join(" ".join(item.get(key, "") if isinstance(item.get(key, ""), str)
            else " ".join(item.get(key, [])) for key in ("description", "educational_information"))
            + " " + " ".join(item.get("visible_text", [])) for item in vision).casefold()
        vision_content_matches = (not expected["requires_image_analysis"] or all(
            term.casefold() in vision_text for term in expected.get("vision_terms", [])))
        findings[filename] = {
            "material_id": material_id,
            "analytical_record": record.model_dump(mode="json"),
            "field_checks": checks,
            "current_moderation": current,
            "processing": processing,
            "multimodal_processing_status": enriched.get("processing_status"),
            "multimodal_coverage": multimodal_coverage,
            "ocr_results": ocr_summary,
            "vision_results": vision,
            "vision_requirement_met": visual_ok,
            "vision_reference_terms": expected.get("vision_terms", []),
            "vision_content_matches_reference": vision_content_matches,
            "expected_decision": expected["expected_decision"],
            "actual_decision": actual_decision,
            "decision_interpretation": decision_interpretation,
            "decision_matches_expectation": len(current) == 1
                and current[0]["decision"] == expected["expected_decision"],
            "approved_selection_contains_material": material_id in snapshot["approved_ids"],
        }
    return findings


def _write_exports(repository, snapshot: dict[str, Any], output: Path,
                   *, analysis_dir: Path | None = None) -> dict[str, Any]:
    from eduagent.storage.exporting import export_approved_analysis
    # Production writes analysis results to analysis.output_dir (output/analysis
    # in this runner), not below pipeline-results. The exporter validates source,
    # analysis-stage, current-version and moderation lineage before writing.
    result = export_approved_analysis(repository, analysis_dir=analysis_dir or output / "analysis",
        output_dir=output)
    if set(result["approved_ids"]) != set(snapshot["approved_ids"]):
        raise ValueError("Approved selection changed between E2E snapshot and export")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "configs" / "local.yaml")
    parser.add_argument("--schema", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--budget-seconds", type=int, default=900)
    parser.add_argument("--prepare-only", action="store_true",
        help="Generate local fixtures and a non-secret runtime config without Ollama or PostgreSQL access")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "report_schema": "eduagent-final-v04-real-ai-e2e-v1",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "budget_seconds": args.budget_seconds,
        "target": {"schema": args.schema, "database": "eduagent_test", "host": "loopback"},
        "mode": "production sync_sources; real local Ollama; no AI mocks",
        "phases": [], "model_requests": [], "errors": [], "warnings": [],
        "retry_limits": {"transport_retries_per_request": 1,
            "automatic_pipeline_retries": 0, "explicit_unchanged_replay_phases": 1,
            "total_budget_seconds": args.budget_seconds},
        "status": "running",
    }
    report_path = output / "e2e_report.json"
    started = time.monotonic()
    _atomic_json(report_path, report)
    restore_instrumentation = None
    repository = None
    try:
        from eduagent.config import load_config
        from eduagent.providers.ollama import OllamaProvider
        from eduagent.storage.postgres import PostgresRepository
        from eduagent.storage.sync import sync_sources

        if not 60 <= args.budget_seconds <= 900:
            raise ValueError("budget-seconds must be between 60 and 900")
        folder = output / "fixtures"
        inputs, policy_path, expectations = _generate_fixtures(folder)
        config, config_path = _build_runtime_config(args.config.resolve(), inputs, policy_path,
            output, args.schema, args.budget_seconds)
        if config.ai.provider != "ollama" or config.ai.mode != "local" or config.ai.cloud_enabled or config.ai.allow_fallback:
            raise RuntimeError("Strict local-only AI configuration is required")
        if config.storage.schema_name != args.schema or config.storage.allow_schema_create:
            raise RuntimeError("Runtime config must use the prepared schema with DDL disabled")
        report["runtime_config"] = str(config_path)
        report["fixtures"] = {"directory": str(folder), "inputs": [str(item) for item in sorted(inputs.iterdir())],
            "methodology": str(policy_path), "expectations": str(folder / "expected_outcomes.json")}
        if args.prepare_only:
            report["status"] = "prepared_only"
            report["finished_at"] = datetime.now(timezone.utc).isoformat()
            report["report_path"] = str(report_path)
            _atomic_json(report_path, report)
            print(f"Fixtures and runtime config prepared; no server or database was contacted. Report: {report_path}")
            return 0

        if os.environ.get("OLLAMA_NO_CLOUD") != "1":
            raise RuntimeError("OLLAMA_NO_CLOUD=1 is required for this local-only E2E")
        dsn_name = "EDUAGENT_INCREMENTAL_TEST_DSN"
        if not os.environ.get(dsn_name):
            raise RuntimeError(f"{dsn_name} is not set; run the schema helper in this PowerShell session")
        if not os.environ.get("EDUAGENT_INCREMENTAL_TEST_SCHEMA") == args.schema:
            raise RuntimeError("E2E schema does not match the helper's primary schema")

        provider = OllamaProvider(base_url=config.ai.base_url or "http://127.0.0.1:11434",
            timeout=config.ai.timeout_seconds, think=False, num_ctx=config.ai.num_ctx,
            num_predict=config.ai.num_predict, temperature=config.ai.temperature,
            keep_alive=config.ai.keep_alive, max_retries=config.ai.max_retries,
            max_input_chars=config.ai.max_input_chars, max_concurrency=1,
            overall_budget_seconds=args.budget_seconds)
        version = provider.version()
        installed = provider.models()
        selected_model = config.ai.model_roles.get("text_analysis") or config.ai.models.get("default")
        if selected_model not in installed:
            raise RuntimeError(f"Selected model is not installed locally: {selected_model}")
        details = provider.show(selected_model)
        capabilities = provider.model_capabilities(selected_model, details)
        if capabilities is not None and "vision" not in capabilities:
            report["warnings"].append("Ollama did not advertise Vision capability; the real image request will still be tested by pipeline")
        tesseract_path = config.multimodal.ocr.executable
        if config.multimodal.ocr.enabled and (not tesseract_path or not Path(tesseract_path).is_file()):
            raise RuntimeError("Configured Tesseract executable is missing")
        report["environment"] = {"ollama_version": version.get("version"),
            "model": selected_model, "model_digest": provider.model_digest(selected_model),
            "capabilities": capabilities, "cloud_disabled_env": True,
            "tesseract": str(tesseract_path) if tesseract_path else None,
            "ffmpeg_required": False, "network_policy": "local Ollama loopback only"}

        repository = PostgresRepository.from_env(config.storage)
        diagnosis = repository.diagnose()
        state = repository.schema_state()
        report["database_preflight"] = {"diagnosis": diagnosis, "schema_state": state}
        if not diagnosis.get("ready") or state.get("state") != "compatible":
            raise RuntimeError("Prepared PostgreSQL schema is not ready and compatible")
        if diagnosis.get("schema_create") or diagnosis.get("database_create_schema"):
            raise RuntimeError("E2E role must be DML-only")
        initial = _db_snapshot(repository)
        if any(initial["counts"].values()):
            raise RuntimeError("E2E schema is not empty; no pipeline run was started")
        report["database_before"] = initial["counts"]

        stage_seconds, model_requests, restore_instrumentation = _instrument_production_calls()
        total_deadline = started + args.budget_seconds
        first_snapshot = None
        first_ids: dict[str, str] = {}
        expected_filenames = sorted(expectations)
        complete_initial_ids: set[str] = set()
        for phase in ("initial", "unchanged_replay", "edited_material"):
            if phase == "edited_material":
                from docx import Document
                target = inputs / "lesson_regression.docx"
                doc = Document(target)
                doc.add_paragraph("Дополнение: при интерпретации коэффициента важно учитывать диапазон признака и возможные выбросы.")
                doc.save(target)
            remaining = int(total_deadline - time.monotonic())
            if remaining < 1:
                report["warnings"].append("900-second total budget exhausted before the next phase")
                break
            before = _db_snapshot(repository)
            call_start = len(model_requests)
            stage_before = dict(stage_seconds)
            phase_started = time.monotonic()
            try:
                summary = sync_sources(config, config_path=config_path,
                    budget_seconds=min(remaining, args.budget_seconds))
                phase_status = summary.get("status", "unknown")
            except Exception as exc:
                summary = None
                phase_status = "failed"
                try:
                    from eduagent.storage.postgres import safe_database_error
                    safe_message = safe_database_error(exc, os.environ.get(dsn_name, ""))
                except Exception:
                    safe_message = f"{type(exc).__name__}: {exc}"
                report["errors"].append({"phase": phase, "type": type(exc).__name__,
                    "message": safe_message})
            duration = time.monotonic() - phase_started
            after = _db_snapshot(repository)
            phase_data = {
                "name": phase, "status": phase_status, "duration_seconds": duration,
                "sync_summary": summary, "database_before": before["counts"],
                "database_after": after["counts"],
                "model_request_delta": model_requests[call_start:],
                "actual_chat_requests": len(model_requests) - call_start,
                "stage_durations_seconds": {name: value - stage_before.get(name, 0.0)
                    for name, value in stage_seconds.items()},
                "cache": {"extraction_hits": summary.get("extract_cache_hits") if summary else None,
                    "extraction_misses": summary.get("extract_cache_misses") if summary else None},
                "errors": summary.get("errors", []) if summary else [],
            }
            checkpoint_usable, checkpoint_problems = _phase_checkpoint_usable(after, expected_filenames)
            phase_data["checkpoint_usable"] = checkpoint_usable
            phase_data["checkpoint_problems"] = checkpoint_problems
            report["phases"].append(phase_data)
            report["model_requests"] = model_requests
            report["stage_durations_seconds"] = stage_seconds
            report["database_after_latest_phase"] = after["counts"]
            _atomic_json(report_path, report)
            if phase == "initial":
                first_snapshot = after
                first_ids = {name: _material_id_by_filename(after, name) for name in expectations}
                complete_initial_ids = _complete_material_ids(after)
                report["initial_quality"] = _quality(after, expectations, output)
                report["initial_extraction"] = _extraction_summary(output)
                report["initial_analysis"] = _analysis_summary(output)
                report["initial_policy"] = _policy_summary(output)
                report["initial_multimodal"] = _multimodal_summary(output,
                    [item for item in first_ids.values() if item])
            elif phase == "unchanged_replay":
                stable = {name: _material_id_by_filename(after, name) for name in expectations}
                complete_unchanged_requests = [item for item in phase_data["model_request_delta"]
                    if item.get("material_id") in complete_initial_ids]
                retryable_initial_ids = set(first_ids.values()) - complete_initial_ids
                phase_data["retry_policy"] = {
                    "automatic_retries_per_stage": 0,
                    "explicit_replay_count": 1,
                    "partial_materials_may_be_reprocessed": True,
                    "retryable_material_ids": sorted(item for item in retryable_initial_ids if item),
                    "actual_calls_for_retryable_materials": sum(item.get("material_id") in retryable_initial_ids
                        for item in phase_data["model_request_delta"]),
                }
                report["replay_assertions"] = {
                    "stable_material_ids": stable == first_ids,
                    "no_new_versions": after["versions"] == (first_snapshot or {}).get("versions", {}),
                    "no_chat_for_complete_unchanged_materials": not complete_unchanged_requests,
                }
            elif phase == "edited_material":
                after_ids = {name: _material_id_by_filename(after, name) for name in expectations}
                edited_id = first_ids.get("lesson_regression.docx")
                prior = (first_snapshot or {}).get("versions", {}).get(edited_id, 0)
                now = after["versions"].get(edited_id, 0)
                current = after["moderation_current"].get(edited_id, [])
                history = after["moderation_history"].get(edited_id, [])
                unaffected_complete = complete_initial_ids - ({edited_id} if edited_id else set())
                unaffected_calls = [item for item in phase_data["model_request_delta"]
                    if item.get("material_id") in unaffected_complete]
                report["edit_assertions"] = {
                    "stable_logical_id": bool(edited_id) and after_ids.get("lesson_regression.docx") == edited_id,
                    "new_content_version": now == prior + 1,
                    "old_moderation_retained": len(history) >= 2,
                    "old_moderation_marked_noncurrent": any(not item["current"] for item in history),
                    "exactly_one_current_moderation": len(current) == 1,
                    "current_moderation_matches_current_content": bool(current) and current[0]["content_digest"]
                        == after["processing"].get(edited_id, {}).get("content_digest"),
                    "no_chat_for_unaffected_complete_materials": not unaffected_calls,
                }
                report["final_quality"] = _quality(after, expectations, output)
                report["final_extraction"] = _extraction_summary(output)
                report["final_analysis"] = _analysis_summary(output)
                report["final_policy"] = _policy_summary(output)
                report["final_multimodal"] = _multimodal_summary(output,
                    [item for item in after_ids.values() if item])
                report["database_final"] = after["counts"]
            try:
                export_started = time.monotonic()
                export_phase_dir = output / "exports" / phase
                phase_export = _write_exports(repository, after, export_phase_dir,
                    analysis_dir=output / "analysis")
                phase_export["duration_seconds"] = time.monotonic() - export_started
                phase_export["selection_empty"] = len(after["approved_ids"]) == 0
                if not after["approved_ids"]:
                    phase_export["quality_limitation"] = (
                        "No approved materials; export integrity is still checked, but semantic approval gate remains unmet.")
                report.setdefault("exports_by_phase", {})[phase] = phase_export
                report["exports"] = phase_export
            except Exception as exc:
                from eduagent.storage.postgres import safe_database_error
                report.setdefault("exports_by_phase", {})[phase] = {
                    "integrity_check": "failed", "phase": phase,
                    "error_type": type(exc).__name__,
                    "message": safe_database_error(exc, os.environ.get("EDUAGENT_INCREMENTAL_TEST_DSN", ""))}
                report["errors"].append({"phase": "export", "export_phase": phase,
                    "type": type(exc).__name__,
                    "message": safe_database_error(exc, os.environ.get("EDUAGENT_INCREMENTAL_TEST_DSN", ""))})
            if phase_status not in {"success", "partial"} or not checkpoint_usable:
                report["warnings"].append(
                    f"Stopped after phase {phase}: status={phase_status}; persisted checkpoint usable={checkpoint_usable}; "
                    "no automatic retry was started")
                break
            _atomic_json(report_path, report)

        final_snapshot = None
        if first_snapshot is not None:
            final_snapshot = _db_snapshot(repository)
            report["approved_ids_final"] = final_snapshot["approved_ids"]
            report["approved_selection_valid"] = final_snapshot["approved_selection_valid"]
            report["database_final"] = final_snapshot["counts"]
        quality_checks = []
        for phase_key in ("initial_quality", "final_quality"):
            for filename, item in report.get(phase_key, {}).items():
                if item.get("status") == "missing_record":
                    quality_checks.append(False)
                    continue
                quality_checks.extend(item.get("field_checks", {}).values())
                quality_checks.append(item.get("vision_requirement_met", True))
                quality_checks.append(item.get("vision_content_matches_reference", True))
                quality_checks.append(item.get("decision_matches_expectation", False))
        replay_checks = list(report.get("replay_assertions", {}).values())
        edit_checks = list(report.get("edit_assertions", {}).values())
        phases_executed = len(report["phases"]) == 3
        transport_ok = bool(model_requests) and all(item.get("status") == "success" for item in model_requests)
        runtime_errors = [item for item in report["errors"] if item.get("phase") != "export"]
        processing_runtime_ok = (len(report["phases"]) == 3
            and all(item.get("status") == "success" for item in report["phases"])
            and not any((item.get("sync_summary") or {}).get("budget_exhausted") for item in report["phases"])
            and not runtime_errors)
        persistence = _snapshot_integrity(final_snapshot or {}, expected_filenames)
        extraction_complete = _extraction_is_complete(report.get("final_extraction"))
        analysis_complete = bool(final_snapshot) and all(
            final_snapshot.get("processing", {}).get(material_id, {}).get("status") == "success"
            for material_id in first_ids.values() if material_id)
        moderation_quality = bool(report.get("final_quality")) and all(
            item.get("decision_matches_expectation", False)
            and all(item.get("field_checks", {}).values())
            and item.get("vision_requirement_met", True)
            and item.get("vision_content_matches_reference", True)
            for item in report.get("final_quality", {}).values())
        incremental_ok = (phases_executed and bool(replay_checks) and all(replay_checks)
            and bool(edit_checks) and all(edit_checks))
        phase_exports = report.get("exports_by_phase", {})
        export_ok = (set(phase_exports) == {"initial", "unchanged_replay", "edited_material"}
            and all(item.get("integrity_check") == "passed" for item in phase_exports.values()))
        report["gate_status"] = {
            "model_transport": "passed" if transport_ok else "failed",
            "processing_runtime": "passed" if processing_runtime_ok else "failed_or_partial",
            "transport_runtime": "passed" if transport_ok and processing_runtime_ok else "failed_or_partial",
            "extraction_completeness": "passed" if extraction_complete else "partial_or_failed",
            "analysis_completeness": "passed" if analysis_complete else "partial_or_failed",
            "persistence_integrity": persistence,
            "moderation_quality": "matches_predeclared_references" if moderation_quality else "deviation_or_incomplete",
            "incremental_behavior": "passed" if incremental_ok else "failed_or_incomplete",
            "export_integrity": "passed" if export_ok else "failed_or_missing",
        }
        technical_ok = (transport_ok and processing_runtime_ok and persistence["status"] == "passed"
            and incremental_ok and export_ok and bool(final_snapshot)
            and final_snapshot.get("approved_selection_valid", False))
        report["technical_status"] = "passed" if technical_ok else "failed_or_partial"
        complete_quality = extraction_complete and analysis_complete and moderation_quality
        report["quality_status"] = "matches_expectations" if complete_quality else "deviations_or_incomplete"
        report["overall_release_readiness"] = "passed" if technical_ok and complete_quality else "not_ready"
        if report.get("exports", {}).get("selection_empty"):
            report["warnings"].append("approved_selection_empty; export integrity is not a moderation-quality pass")
        report["total_duration_seconds"] = time.monotonic() - started
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        if report["overall_release_readiness"] == "passed":
            report["status"] = "passed"
        elif report["technical_status"] == "passed":
            report["status"] = "completed_quality_deviations"
        else:
            report["status"] = "partial_or_failed"
        report["report_path"] = str(report_path)
        _atomic_json(report_path, report)
        print(f"E2E report: {report_path}")
        print(f"Technical status: {report['technical_status']}; quality: {report['quality_status']}; "
            f"duration: {report['total_duration_seconds']:.1f}s; model requests: {len(model_requests)}")
        return 0 if report["overall_release_readiness"] == "passed" else 1
    except KeyboardInterrupt:
        report["status"] = "interrupted_partial"
        report["warnings"].append("Interrupted; completed production checkpoints and partial diagnostics are preserved")
        report["total_duration_seconds"] = time.monotonic() - started
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        _atomic_json(report_path, report)
        print(f"Interrupted; partial report saved: {report_path}", file=sys.stderr)
        return 130
    except Exception as exc:
        try:
            from eduagent.storage.postgres import safe_database_error
            safe_message = safe_database_error(exc, os.environ.get("EDUAGENT_INCREMENTAL_TEST_DSN", ""))
        except Exception:
            safe_message = str(exc)
        report["status"] = "preflight_or_runtime_failed"
        report["errors"].append({"type": type(exc).__name__, "message": safe_message})
        report["total_duration_seconds"] = time.monotonic() - started
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        _atomic_json(report_path, report)
        print(f"E2E failed: {type(exc).__name__}: {safe_message}; report={report_path}", file=sys.stderr)
        return 1
    finally:
        if restore_instrumentation:
            restore_instrumentation()
        if repository is not None:
            repository.close()


if __name__ == "__main__":
    raise SystemExit(main())
