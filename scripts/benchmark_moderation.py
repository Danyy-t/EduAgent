"""Run local-only moderation benchmark on generated synthetic fixtures."""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, MaterialAnalysisResult  # noqa: E402
from eduagent.config import load_config  # noqa: E402
from eduagent.inventory import sha256_file  # noqa: E402
from eduagent.moderation import MethodologicalModerationAgent  # noqa: E402
from eduagent.multimodal_models import EnrichedMaterial  # noqa: E402


def build_input(path: Path) -> tuple[MaterialAnalysisResult, EnrichedMaterial]:
    text = path.read_text(encoding="utf-8-sig")
    digest = sha256_file(path)
    material_id = path.stem
    source_id = f"source-{digest[:20]}"
    now = datetime.now(timezone.utc)
    record = AnalyticalRecord(id=material_id, subject="unknown", topic="unknown", content=text,
        annotation="Synthetic acceptance input; no semantic result is asserted.", lesson_type="unknown")
    analysis = MaterialAnalysisResult(record=record, metadata=AnalysisMetadata(
        material_id=material_id, source_ids=[source_id], input_digest=digest, model="fixture-input",
        status="success", structural_validation_status="passed", started_at=now,
        finished_at=now, duration_seconds=0,
        content_provenance=[{"source_id": source_id, "kind": "text_block", "sha256": digest,
                             "locator": {"file": str(path)}}],
        evidence_reference_integrity="passed"))
    enriched = EnrichedMaterial(material_id=material_id, title=material_id, source_ids=[source_id],
        original_envelope={"material_id": material_id, "source_ids": [source_id],
            "source_files": [{"source_id": source_id, "path": str(path), "sha256": digest}],
            "blocks": [{"type": "paragraph", "text": text, "source_id": source_id, "block_index": 0}],
            "tables": [], "artifacts": [], "requires_analysis": []},
        original_text=text, processing_status="success")
    return analysis, enriched


def run(config_path: Path, requirements: Path, materials_dir: Path, output: Path, *, force: bool,
        limit: int | None = 4, budget_seconds: int | None = None) -> dict:
    cfg = load_config(config_path)
    if cfg.ai.provider != "ollama" or cfg.ai.mode != "local" or cfg.ai.cloud_enabled:
        raise ValueError("Benchmark requires local Ollama configuration with cloud disabled")
    agent = MethodologicalModerationAgent(cfg)
    overall_deadline=time.monotonic()+(budget_seconds or cfg.moderation.overall_budget_seconds)
    policy_started = time.perf_counter()
    policy_report = agent.extract_policy(requirements, force=force, deadline=overall_deadline)
    policy_seconds = time.perf_counter() - policy_started
    if policy_report.policy.extraction_status != "success":
        raise RuntimeError(f"Synthetic policy extraction failed: {policy_report.policy.extraction_warnings}")
    policy_replay = agent.extract_policy(requirements)
    expected_path = materials_dir.parent / "expected_labels.json"
    expected = json.loads(expected_path.read_text(encoding="utf-8")) if expected_path.exists() else {}
    results = []
    started = time.perf_counter()
    paths = sorted(materials_dir.glob("*.txt"))
    priority={name:index for index,name in enumerate(("compliant","mandatory_violation",
        "recommendation_only","insufficient","conditional_na","multimedia",
        "prompt_injection","long_limited_coverage"))}
    if limit is not None:
        paths=sorted(paths,key=lambda path:(priority.get(path.stem,999),path.name))[:limit]
    for path in paths:
        item_started = time.perf_counter()
        analysis, enriched = build_input(path)
        try:
            if time.monotonic()>=overall_deadline:
                raise TimeoutError("moderation benchmark overall budget exhausted")
            material_deadline=min(overall_deadline,time.monotonic()+cfg.moderation.per_material_seconds)
            _, result = agent.moderate(analysis, enriched, policy_report.policy, force=force,deadline=material_deadline)
            results.append({"material_id": result.material_id, "status": result.status,
                "decision": result.decision, "score": result.score, "score_summary": result.score_summary.model_dump(mode="json"),
                "coverage": result.material_coverage, "evaluations": [e.model_dump(mode="json") for e in result.evaluations],
                "usage": result.usage, "cache_status": result.cache_status,
                "provider": result.provider, "model": result.model, "model_digest": result.model_digest,
                "errors": result.errors, "warnings": result.warnings,
                "operation_diagnostics": [op.model_dump(mode="json") for op in result.operations],
                "duration_seconds": result.duration_seconds,
                "expected_decision": expected.get("expected_decisions", {}).get(path.stem),
                "decision_match": (result.decision == expected.get("expected_decisions", {}).get(path.stem)
                    if path.stem in expected.get("expected_decisions", {}) else None)})
        except Exception as exc:
            results.append({"material_id": path.stem, "status": "failed", "decision": "needs_review",
                "error": f"{type(exc).__name__}: {exc}", "duration_seconds": time.perf_counter()-item_started})
    first_pass_seconds = time.perf_counter() - started
    replay_started = time.perf_counter()
    replay = []
    for path in paths:
        analysis, enriched = build_input(path)
        try:
            _, result = agent.moderate(analysis, enriched, policy_report.policy)
            replay.append({"material_id": path.stem, "status": result.status,
                "decision": result.decision, "cache_status": result.cache_status,
                "model_calls_current": result.usage.get("model_calls_current", 0),
                "tokens_current": result.usage.get("tokens_current", 0)})
        except Exception as exc:
            replay.append({"material_id": path.stem, "status": "failed", "error": f"{type(exc).__name__}: {exc}"})
    replay_seconds = time.perf_counter() - replay_started
    policy_calls=sum(item.model_call_count for item in policy_report.operations if not item.usage_is_historical)
    policy_tokens=sum(int((item.usage or {}).get("prompt_eval_count",0) or 0)+
        int((item.usage or {}).get("eval_count",0) or 0) for item in policy_report.operations if not item.usage_is_historical)
    policy_hits=sum(item.cache_status=="hit" for item in policy_report.operations)
    policy_misses=sum(item.cache_status=="miss" for item in policy_report.operations)
    aggregate = {"config": str(config_path.resolve()), "requirements": str(requirements.resolve()),
        "policy": policy_report.policy.model_dump(mode="json"), "policy_cache_hit": policy_report.cache_hit,
        "policy_replay_cache_hit": policy_replay.cache_hit,
        "policy_operations": [item.model_dump(mode="json") for item in policy_report.operations],
        "policy_criteria_count": len(policy_report.policy.criteria),
        "policy_quotes_verified": sum(item.source_quote_verified for item in policy_report.policy.criteria),
        "policy_criteria_by_kind": {kind: sum(item.kind == kind for item in policy_report.policy.criteria)
            for kind in sorted({item.kind for item in policy_report.policy.criteria})},
        "policy_mandatory_known": sum(item.mandatory is not None for item in policy_report.policy.criteria),
        "policy_ambiguous": sum(item.ambiguous for item in policy_report.policy.criteria),
        "policy_extraction_seconds": policy_seconds, "materials_count": len(paths),
        "materials_first_pass_seconds": first_pass_seconds,
        "end_to_end_first_pass_seconds": policy_seconds + first_pass_seconds, "results": results,
        "structurally_valid_results": sum("decision" in item for item in results),
        "decision_matches": sum(item.get("decision_match") is True for item in results),
        "decision_comparable": sum(item.get("decision_match") is not None for item in results),
        "criteria_evaluated": sum(len(item.get("evaluations", [])) for item in results),
        "criteria_status_counts": {status: sum(evaluation.get("status") == status
            for item in results for evaluation in item.get("evaluations", []))
            for status in ("passed", "failed", "not_applicable", "insufficient_evidence", "ambiguous")},
        "verified_citations": sum(len(evaluation.get("evidence", []))
            for item in results for evaluation in item.get("evaluations", [])),
        "complete_coverage_materials": sum(item.get("coverage", {}).get("status") == "complete" for item in results),
        "model_calls_current": policy_calls + sum(int(item.get("usage", {}).get("model_calls_current", 0)) for item in results),
        "tokens_current": policy_tokens + sum(int(item.get("usage", {}).get("tokens_current", 0)) for item in results),
        "cache_hits": policy_hits + sum(int(item.get("usage", {}).get("cache_hits", 0)) for item in results),
        "cache_misses": policy_misses + sum(int(item.get("usage", {}).get("cache_misses", 0)) for item in results),
        "replay_seconds": replay_seconds, "replay": replay,
        "replay_all_cache_hits": all(item.get("cache_status") == "hit" for item in replay),
        "scope_note": "Synthetic acceptance only; not evidence of accuracy on contest methodology."}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(aggregate, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return aggregate


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "configs/local.yaml")
    parser.add_argument("--requirements", type=Path, default=ROOT / "tests/fixtures/moderation_acceptance/demo_requirements.md")
    parser.add_argument("--materials", type=Path, default=ROOT / "tests/fixtures/moderation_acceptance/materials")
    parser.add_argument("--output", type=Path, default=ROOT / "docs/demo_moderation/benchmark.json")
    parser.add_argument("--force", action="store_true", help="Ignore moderation cache for first pass")
    parser.add_argument("--limit", type=int, default=4, help="Number of representative inputs; use 0 for all")
    parser.add_argument("--budget-seconds", type=int, default=None)
    args = parser.parse_args()
    result = run(args.config, args.requirements, args.materials, args.output, force=args.force,
        limit=None if args.limit==0 else args.limit,budget_seconds=args.budget_seconds)
    print(json.dumps({key: result[key] for key in ("materials_count", "policy_extraction_seconds",
        "end_to_end_first_pass_seconds", "model_calls_current", "cache_hits", "cache_misses",
        "replay_seconds", "replay_all_cache_hits")}, ensure_ascii=False, indent=2))
