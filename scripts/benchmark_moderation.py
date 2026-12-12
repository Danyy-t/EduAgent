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


def evaluation_diagnostics(policy, result) -> dict:
    """Classify evaluation work independently from moderation decision/status."""
    model_ops=[op for op in result.operations if op.operation_type=="methodological_moderation"]
    successful_model_ops=[op for op in model_ops if op.status=="success" and op.structured_result is not None]
    deterministic_count=sum(e.evidence_basis=="deterministic_measure" for e in result.evaluations)
    evaluation_performed=(policy.usable_for_evaluation and
        result.material_coverage.get("status")!="unavailable" and
        (bool(successful_model_ops) or deterministic_count>0))
    technical_failure=result.status in {"failed","unavailable"} or bool(result.errors)
    if not policy.usable_for_evaluation:
        state="blocked_by_policy"
    elif not evaluation_performed:
        state="not_evaluated"
    elif not policy.complete:
        state="partial_policy_evaluation"
    else:
        state="evaluated"
    comparable=(evaluation_performed and not technical_failure
        and result.material_coverage.get("status")=="complete"
        and policy.approval_eligibility_basis!="not_eligible")
    return {"evaluation_state":state,"material_evaluated":evaluation_performed,
        "blocked_by_policy":not policy.usable_for_evaluation,
        "model_inference_performed":any(op.model_call_count>0 and not op.usage_is_historical for op in model_ops),
        "successful_semantic_operations":len(successful_model_ops),
        "deterministic_criteria_evaluated":deterministic_count,
        "semantic_criteria_submitted":len({criterion_id for op in model_ops
            for criterion_id in op.provenance.get("criteria_ids",[])}),
        "technical_failure":technical_failure,
        "legitimate_needs_review":result.decision=="needs_review" and not technical_failure and evaluation_performed,
        "decision_comparable":comparable}


def build_input(path: Path, *, source_status: str = "success") -> tuple[MaterialAnalysisResult, EnrichedMaterial]:
    text = path.read_text(encoding="utf-8-sig")
    digest = sha256_file(path)
    material_id = path.stem
    source_id = f"source-{digest[:20]}"
    now = datetime.now(timezone.utc)
    record = AnalyticalRecord(id=material_id, subject="unknown", topic="unknown", content=text,
        annotation="Synthetic acceptance input; no semantic result is asserted.", lesson_type="unknown")
    analysis = MaterialAnalysisResult(record=record, metadata=AnalysisMetadata(
        material_id=material_id, source_ids=[source_id], input_digest=digest, model="fixture-input",
        status=source_status, structural_validation_status="passed", started_at=now,
        finished_at=now, duration_seconds=0,
        content_provenance=[{"source_id": source_id, "kind": "text_block", "sha256": digest,
                             "locator": {"file": str(path)}}],
        evidence_reference_integrity="passed"))
    enriched = EnrichedMaterial(material_id=material_id, title=material_id, source_ids=[source_id],
        original_envelope={"material_id": material_id, "source_ids": [source_id],
            "source_files": [{"source_id": source_id, "path": str(path), "sha256": digest}],
            "blocks": [{"type": "paragraph", "text": text, "source_id": source_id, "block_index": 0}],
            "tables": [], "artifacts": [], "requires_analysis": []},
        original_text=text, processing_status=source_status)
    return analysis, enriched


def select_benchmark_paths(materials_dir: Path, *, limit: int | None = None,
                           selected_cases: list[str] | None = None) -> list[Path]:
    paths=sorted(Path(materials_dir).glob("*.txt"))
    priority={name:index for index,name in enumerate(("compliant","mandatory_violation",
        "recommendation_only","insufficient","conditional_na","conditional_mandatory_violation",
        "multimedia","prompt_injection","long_limited_coverage"))}
    default_cases=("compliant","mandatory_violation","recommendation_only","insufficient",
                   "conditional_na","conditional_mandatory_violation")
    available={path.stem:path for path in paths}
    if selected_cases:
        missing=set(selected_cases)-set(available)
        if missing:raise ValueError(f"Unknown benchmark case(s): {', '.join(sorted(missing))}")
        paths=[available[name] for name in selected_cases]
    elif limit is None:
        paths=[available[name] for name in default_cases if name in available]
    if limit is not None:
        paths=sorted(paths,key=lambda path:(priority.get(path.stem,999),path.name))[:limit]
    return paths


def run(config_path: Path, requirements: Path, materials_dir: Path, output: Path, *, force: bool,
        limit: int | None = None, budget_seconds: int | None = None,
        selected_cases: list[str] | None = None) -> dict:
    cfg = load_config(config_path)
    if cfg.ai.provider != "ollama" or cfg.ai.mode != "local" or cfg.ai.cloud_enabled:
        raise ValueError("Benchmark requires local Ollama configuration with cloud disabled")
    agent = MethodologicalModerationAgent(cfg)
    overall_deadline=time.monotonic()+(budget_seconds or cfg.moderation.overall_budget_seconds)
    policy_started = time.perf_counter()
    policy_report = agent.extract_policy(requirements, force=force, deadline=overall_deadline)
    policy_seconds = time.perf_counter() - policy_started
    policy_replay = (agent.extract_policy(requirements,deadline=overall_deadline)
        if time.monotonic()<overall_deadline else None)
    expected_path = materials_dir.parent / "expected_labels.json"
    expected = json.loads(expected_path.read_text(encoding="utf-8")) if expected_path.exists() else {}
    expected_policy_path=materials_dir.parent/"expected_policy.json"
    expected_policy=json.loads(expected_policy_path.read_text(encoding="utf-8")) if expected_policy_path.exists() else {}
    actual_by_quote={item.source_quote:item for item in policy_report.policy.criteria}
    policy_property_checks=[]
    for requirement in expected_policy.get("criteria",[]):
        actual=actual_by_quote.get(requirement.get("source_quote"))
        checks={key:getattr(actual,key,None)==value for key,value in requirement.items()
            if key in {"kind","mandatory","verification_method","threshold"}}
        if requirement.get("condition_required"):
            checks["condition_present"]=bool(actual and actual.applicability_condition)
        if requirement.get("condition_contains"):
            checks["condition_contains"]=bool(actual and requirement["condition_contains"].casefold() in
                (actual.applicability_condition or "").casefold())
        policy_property_checks.append({"source_quote":requirement.get("source_quote"),
            "found":actual is not None,"checks":checks,"passed":actual is not None and all(checks.values())})
    results = []
    started = time.perf_counter()
    paths=select_benchmark_paths(materials_dir,limit=limit,selected_cases=selected_cases)
    source_statuses=expected.get("source_statuses",{})
    for path in paths:
        item_started = time.perf_counter()
        source_status=source_statuses.get(path.stem,"success")
        analysis, enriched = build_input(path,source_status=source_status)
        try:
            if time.monotonic()>=overall_deadline:
                raise TimeoutError("moderation benchmark overall budget exhausted")
            material_deadline=min(overall_deadline,time.monotonic()+cfg.moderation.per_material_seconds)
            _, result = agent.moderate(analysis, enriched, policy_report.policy, force=force,deadline=material_deadline)
            diagnostics=evaluation_diagnostics(policy_report.policy,result)
            evaluation_performed=diagnostics["material_evaluated"]
            technical_failure=diagnostics["technical_failure"]
            results.append({"material_id": result.material_id, "status": result.status,
                "input_source_status":source_status,
                "decision": result.decision, "score": result.score, "score_summary": result.score_summary.model_dump(mode="json"),
                "coverage": result.material_coverage, "evaluations": [e.model_dump(mode="json") for e in result.evaluations],
                "usage": result.usage, "cache_status": result.cache_status,
                "provider": result.provider, "model": result.model, "model_digest": result.model_digest,
                "errors": result.errors, "warnings": result.warnings,
                "operation_diagnostics": [op.model_dump(mode="json") for op in result.operations],
                "result_object_valid":True,
                "model_output_structurally_valid":(all(
                    op.status=="success" and op.structural_validation_status=="passed" and op.structured_result is not None
                    for op in result.operations) if result.operations else None),
                "technical_status":result.status,
                **diagnostics,
                "evidence_claims_total":sum(len(evaluation.evidence)+len(evaluation.applicability_evidence)+
                    len(evaluation.violation_evidence) for evaluation in result.evaluations),
                "evidence_integrity_status":(
                    "no_claims" if not any(evaluation.evidence or evaluation.applicability_evidence or evaluation.violation_evidence
                        for evaluation in result.evaluations) else
                    "passed" if all(e.quote_verified for evaluation in result.evaluations
                        for e in [*evaluation.evidence,*evaluation.applicability_evidence,*evaluation.violation_evidence])
                    else "failed"),
                "criterion_model_calls":{evaluation.criterion_id:sum(evaluation.criterion_id in
                    op.provenance.get("criteria_ids",[]) for op in result.operations) for evaluation in result.evaluations},
                "duration_seconds": result.duration_seconds,
                "expected_decision": expected.get("expected_decisions", {}).get(path.stem),
                "decision_match": (result.decision == expected.get("expected_decisions", {}).get(path.stem)
                    if diagnostics["decision_comparable"]
                    and path.stem in expected.get("expected_decisions", {}) else None),
                "raw_decision_match_including_non_success": (result.decision == expected.get("expected_decisions", {}).get(path.stem)
                    if path.stem in expected.get("expected_decisions", {}) else None)})
        except Exception as exc:
            results.append({"material_id": path.stem, "status": "failed", "result_object_valid":False,
                "model_output_structurally_valid":False,"technical_error":f"{type(exc).__name__}: {exc}",
                "duration_seconds": time.perf_counter()-item_started})
    first_pass_seconds = time.perf_counter() - started
    replay_started = time.perf_counter()
    replay = []
    for path in paths:
        if time.monotonic()>=overall_deadline:
            replay.append({"material_id":path.stem,"status":"budget_exhausted","cache_status":"not_run"});continue
        analysis, enriched = build_input(path,source_status=source_statuses.get(path.stem,"success"))
        try:
            _, result = agent.moderate(analysis, enriched, policy_report.policy,
                deadline=min(overall_deadline,time.monotonic()+cfg.moderation.per_material_seconds))
            replay.append({"material_id": path.stem, "status": result.status,
                "decision": result.decision, "cache_status": result.cache_status,
                "model_calls_current": result.usage.get("model_calls_current", 0),
                "tokens_current": result.usage.get("tokens_current", 0),
                "tokens_historical":result.usage.get("tokens_historical",0),
                "result_cache_hits":result.usage.get("result_cache_hits",0),
                "operation_cache_hits":result.usage.get("operation_cache_hits",0),
                "errors":result.errors})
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
        "policy_replay_cache_hit": policy_replay.cache_hit if policy_replay else None,
        "policy_extraction_status":policy_report.policy.extraction_status,
        "policy_complete":policy_report.policy.complete,
        "policy_usable_for_evaluation":policy_report.policy.usable_for_evaluation,
        "policy_approval_eligibility_basis":policy_report.policy.approval_eligibility_basis,
        "policy_normative_coverage":policy_report.policy.normative_coverage,
        "policy_normative_fragments_total":len(policy_report.policy.normative_fragments),
        "policy_normative_fragments_covered":sum(item.get("status")=="covered" for item in policy_report.policy.normative_fragments),
        "policy_normative_fragments_uncovered":sum(item.get("status")=="uncovered" for item in policy_report.policy.normative_fragments),
        "policy_normative_fragments_ambiguous":sum(item.get("status")=="ambiguous" for item in policy_report.policy.normative_fragments),
        "policy_operations": [item.model_dump(mode="json") for item in policy_report.operations],
        "policy_criteria_count": len(policy_report.policy.criteria),
        "policy_quotes_verified": sum(item.source_quote_verified for item in policy_report.policy.criteria),
        "policy_criteria_by_kind": {kind: sum(item.kind == kind for item in policy_report.policy.criteria)
            for kind in sorted({item.kind for item in policy_report.policy.criteria})},
        "policy_mandatory_known": sum(item.mandatory is not None for item in policy_report.policy.criteria),
        "policy_ambiguous": sum(item.ambiguous for item in policy_report.policy.criteria),
        "policy_property_checks":policy_property_checks,
        "policy_property_accuracy":(sum(item["passed"] for item in policy_property_checks)/len(policy_property_checks)
            if policy_property_checks else None),
        "policy_mandatory_classification_accuracy":(sum(item["checks"].get("mandatory") is True
            for item in policy_property_checks)/sum("mandatory" in item["checks"] for item in policy_property_checks)
            if any("mandatory" in item["checks"] for item in policy_property_checks) else None),
        "policy_applicability_accuracy":(sum(item["checks"].get("condition_contains") is True
            for item in policy_property_checks)/sum("condition_contains" in item["checks"] for item in policy_property_checks)
            if any("condition_contains" in item["checks"] for item in policy_property_checks) else None),
        "policy_numeric_accuracy":(sum(item["checks"].get("verification_method") is True and
            item["checks"].get("threshold") is True for item in policy_property_checks)/
            sum("verification_method" in item["checks"] for item in policy_property_checks)
            if any("verification_method" in item["checks"] for item in policy_property_checks) else None),
        "policy_extraction_seconds": policy_seconds, "materials_count": len(paths),
        "materials_first_pass_seconds": first_pass_seconds,
        "end_to_end_first_pass_seconds": policy_seconds + first_pass_seconds, "results": results,
        "result_objects_valid":sum(item.get("result_object_valid") is True for item in results),
        "model_outputs_structurally_valid":sum(item.get("model_output_structurally_valid") is True for item in results),
        "successful_results":sum(item.get("status")=="success" for item in results),
        "technical_failures":sum(item.get("technical_failure") is True for item in results),
        "materials_evaluated":sum(item.get("material_evaluated") is True for item in results),
        "materials_blocked_by_policy":sum(item.get("blocked_by_policy") is True for item in results),
        "partial_policy_evaluations":sum(item.get("evaluation_state")=="partial_policy_evaluation" for item in results),
        "materials_with_model_inference":sum(item.get("model_inference_performed") is True for item in results),
        "deterministic_criteria_evaluated":sum(item.get("deterministic_criteria_evaluated",0) for item in results),
        "materials_with_legitimate_needs_review":sum(item.get("legitimate_needs_review") is True for item in results),
        "decision_comparable":sum(item.get("decision_comparable") is True for item in results),
        "decision_matches": sum(item.get("decision_match") is True for item in results),
        "criteria_evaluated": sum(len(item.get("evaluations", [])) for item in results),
        "criteria_status_counts": {status: sum(evaluation.get("status") == status
            for item in results for evaluation in item.get("evaluations", []))
            for status in ("passed", "failed", "not_applicable", "insufficient_evidence", "ambiguous")},
        "verified_citations": sum(len(evaluation.get("evidence", []))
            for item in results for evaluation in item.get("evaluations", [])),
        "evidence_integrity_results":sum(item.get("evidence_integrity_status")=="passed" for item in results),
        "evidence_claims_total":sum(item.get("evidence_claims_total",0) for item in results),
        "expected_matches_on_success":sum(item.get("decision_match") is True for item in results),
        "false_approvals":sum(item.get("decision_comparable") is True and item.get("decision")=="approved"
            and item.get("expected_decision") not in {None,"approved"} for item in results),
        "false_rejections":sum(item.get("decision_comparable") is True and item.get("decision")=="rejected"
            and item.get("expected_decision") not in {None,"rejected"} for item in results),
        "unjustified_needs_review":sum(item.get("decision_comparable") is True and item.get("decision")=="needs_review"
            and item.get("expected_decision") not in {None,"needs_review"} for item in results),
        "complete_coverage_materials": sum(item.get("coverage", {}).get("status") == "complete" for item in results),
        "model_calls_current": policy_calls + sum(int(item.get("usage", {}).get("model_calls_current", 0)) for item in results),
        "tokens_current": policy_tokens + sum(int(item.get("usage", {}).get("tokens_current", 0)) for item in results),
        "cache_hits": policy_hits + sum(int(item.get("usage", {}).get("cache_hits", 0)) for item in results),
        "cache_misses": policy_misses + sum(int(item.get("usage", {}).get("cache_misses", 0)) for item in results),
        "replay_seconds": replay_seconds, "replay": replay,
        "replay_all_cache_hits": bool(replay) and all(item.get("cache_status") == "hit" for item in replay),
        "replay_all_result_cache_hits":bool(replay) and all(item.get("cache_status")=="hit" and
            item.get("result_cache_hits",0)==1 for item in replay),
        "budget_exhausted":time.monotonic()>=overall_deadline,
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
    parser.add_argument("--limit", type=int, default=0, help="Maximum number of materials; 0 selects the six default acceptance cases, not every fixture")
    parser.add_argument("--case", action="append", default=None, help="Run only this case; may be supplied repeatedly")
    parser.add_argument("--budget-seconds", type=int, default=None)
    args = parser.parse_args()
    result = run(args.config, args.requirements, args.materials, args.output, force=args.force,
        limit=None if args.limit==0 else args.limit,budget_seconds=args.budget_seconds,selected_cases=args.case)
    print(json.dumps({key: result[key] for key in ("materials_count", "policy_extraction_seconds",
        "end_to_end_first_pass_seconds", "model_calls_current", "cache_hits", "cache_misses",
        "replay_seconds", "replay_all_cache_hits")}, ensure_ascii=False, indent=2))
