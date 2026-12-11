"""Measure local Material Analysis against the isolated acceptance set."""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

from eduagent.analysis import MaterialAnalysisAgent, MaterialAnalysisResult, export_results, validate_evidence_references, write_result
from eduagent.config import load_config
from eduagent.multimodal_models import EnrichedMaterial


def norm(value:str)->str:return " ".join(re.findall(r"\w+",value.casefold(),flags=re.UNICODE))


def load_inputs(directory:Path,limit:int|None=None):
    inputs=[];errors=[]
    for path in sorted(directory.glob("*.json")):
        try:inputs.append((path,EnrichedMaterial.model_validate_json(path.read_text(encoding="utf-8"))))
        except Exception as exc:errors.append({"path":str(path),"error":f"{type(exc).__name__}: {exc}"})
        if limit and len(inputs)>=limit:break
    return inputs,errors


def select_inputs(inputs, cases:list[str]|None):
    if not cases:return inputs
    requested=set(cases)
    selected=[(path,item) for path,item in inputs
              if path.stem in requested or item.material_id in requested]
    found={path.stem for path,_ in selected}|{item.material_id for _,item in selected}
    missing=sorted(requested-found)
    if missing:raise ValueError(f"Acceptance cases not found: {', '.join(missing)}")
    return selected


def evaluate(results:list[MaterialAnalysisResult],inputs:dict[str,EnrichedMaterial],expectations:dict[str,Any]):
    statuses={name:sum(item.metadata.status==name for item in results)
              for name in ("success","partial","failed","insufficient_content")}
    model_operations=[op for result in results for op in result.metadata.operations]
    current=[op for op in model_operations if not op.usage_is_historical]
    historical=[op for op in model_operations if op.usage_is_historical]
    fields=("subject","topic","content","annotation","media_description","lesson_type","key_concepts",
            "prerequisites","learning_outcomes","difficulty")
    filled={field:sum(bool(getattr(result.record,field)) and getattr(result.record,field)!="unknown"
        and getattr(result.record,field)!=[] for result in results) for field in fields}
    subject_checks=[];topic_checks=[];subject_sufficient=[];topic_sufficient=[]
    evidence_errors={};integrity_by_id={};per_material={};media_applicable=[];media_described=[]
    for result in results:
        expected=expectations.get(result.record.id,{})
        subject_options=expected.get("subject_any",[])
        topic_terms=expected.get("topic_terms",[])
        subject=norm(result.record.subject);topic=norm(result.record.topic)
        subject_ok=(any(norm(item) in subject for item in subject_options) if subject_options else None)
        topic_ok=(any(norm(item) in topic for item in topic_terms) if topic_terms else None)
        if subject_ok is not None:subject_checks.append(subject_ok)
        if topic_ok is not None:topic_checks.append(topic_ok)
        sufficient=result.metadata.status!="insufficient_content"
        if sufficient and subject_ok is not None:subject_sufficient.append(subject_ok)
        if sufficient and topic_ok is not None:topic_sufficient.append(topic_ok)
        visual_kinds={"image","embedded_image","image_page","page_render","normalized_image","video_frame"}
        artifacts=inputs[result.record.id].original_envelope.get("artifacts",[])
        needs_visual=any(item.get("artifact_type") in visual_kinds and
                         item.get("artifact_id") in (inputs[result.record.id].original_envelope.get("requires_analysis") or [])
                         for item in artifacts)
        if needs_visual:
            media_applicable.append(result.record.id)
            if bool(result.record.media_description.strip()):media_described.append(result.record.id)
        errors=validate_evidence_references(result,inputs[result.record.id])
        if errors:evidence_errors[result.record.id]=errors
        integrity_by_id[result.record.id]="failed" if errors else result.metadata.evidence_reference_integrity
        per_material[result.record.id]={"status":result.metadata.status,"subject":result.record.subject,
            "topic":result.record.topic,"subject_correct":subject_ok,"topic_correct":topic_ok,
            "field_count":sum(bool(getattr(result.record,field)) and getattr(result.record,field)!="unknown"
                and getattr(result.record,field)!=[] for field in fields),
            "structural_validation_status":result.metadata.structural_validation_status,
            "evidence_reference_integrity":("failed" if errors else result.metadata.evidence_reference_integrity),
            "field_level_support_status":result.metadata.field_level_support_status,
            "manual_quality_review_status":result.metadata.manual_quality_review_status,
            "completeness":result.metadata.completeness,
            "duration_seconds":result.metadata.duration_seconds,
            "model_calls_current":result.metadata.metrics["model_calls_current"],
            "cache_hits":result.metadata.metrics["cache_hits"],"cache_misses":result.metadata.metrics["cache_misses"],
            "chunks":result.metadata.chunking,"errors":result.metadata.errors,"warnings":result.metadata.warnings}
    tokens=lambda operations:sum(int((op.usage or {}).get("prompt_eval_count",0) or 0)+
                                 int((op.usage or {}).get("eval_count",0) or 0) for op in operations)
    return {"materials":len(results),"statuses":statuses,"analysis_records":len(results),
        "model_calls":sum(op.model_call_count for op in current),"tokens_current":tokens(current),
        "tokens_historical_from_cache":tokens(historical),
        "analysis_seconds":sum(result.metadata.duration_seconds for result in results),
        "cache_hits":sum(op.cache_status=="hit" for op in model_operations),
        "cache_misses":sum(op.cache_status=="miss" for op in model_operations),
        "chunks_processed":sum(result.metadata.chunking["chunks_processed"] for result in results),
        "chunks_skipped":sum(result.metadata.chunking["chunks_skipped"] for result in results),
        "chunks_total":sum(result.metadata.chunking["chunks_total"] for result in results),
        "coverage_by_chunks_weighted":(sum(result.metadata.chunking["chunks_processed"] for result in results)
            /sum(result.metadata.chunking["chunks_total"] for result in results)
            if sum(result.metadata.chunking["chunks_total"] for result in results) else 0.0),
        "coverage_by_chars_weighted":(sum(result.metadata.chunking.get("processed_content_chars",0) for result in results)
            /sum(result.metadata.chunking.get("total_unique_content_chars",0) for result in results)
            if sum(result.metadata.chunking.get("total_unique_content_chars",0) for result in results) else 0.0),
        "structurally_valid":sum(result.metadata.structural_validation_status=="passed" for result in results),
        "evidence_reference_integrity_records":sum(status=="passed" for status in integrity_by_id.values()),
        "evidence_reference_integrity_status_counts":{
            name:sum(status==name for status in integrity_by_id.values())
            for name in ("passed","failed","not_evaluated")},
        "field_level_support":"not_evaluated; requires separate semantic or manual review",
        "evidence_errors":evidence_errors,
        "filled_fields":filled,
        "field_fill_rates_descriptive_only":{key:(value/len(results) if results else 0) for key,value in filled.items()},
        "prerequisites_descriptive_only":True,
        "media_description_applicable_materials":len(media_applicable),
        "media_description_filled_when_applicable":len(media_described),
        "media_description_fill_rate_when_applicable":len(media_described)/len(media_applicable) if media_applicable else None,
        "subject_accuracy":sum(subject_checks)/len(subject_checks) if subject_checks else None,
        "subject_cases_scored":len(subject_checks),"topic_accuracy":sum(topic_checks)/len(topic_checks) if topic_checks else None,
        "topic_cases_scored":len(topic_checks),
        "subject_accuracy_sufficient_content":sum(subject_sufficient)/len(subject_sufficient) if subject_sufficient else None,
        "subject_sufficient_cases_scored":len(subject_sufficient),
        "topic_accuracy_sufficient_content":sum(topic_sufficient)/len(topic_sufficient) if topic_sufficient else None,
        "topic_sufficient_cases_scored":len(topic_sufficient),
        "field_quality_assessment":"not_evaluated_by_subject_topic_string_match",
        "per_material":per_material}


def run(config_path:Path,enriched_dir:Path,expectations_path:Path,output:Path,*,limit:int|None=None,
        budget_seconds:int|None=None,force_first:bool=True,cases:list[str]|None=None):
    cfg=load_config(config_path);inputs,invalid=load_inputs(enriched_dir,limit)
    inputs=select_inputs(inputs,cases)
    expectations=json.loads(expectations_path.read_text(encoding="utf-8"))["cases"]
    input_map={item.material_id:item for _,item in inputs}
    run_dir=output.with_name(output.stem+"_runs")
    agent=MaterialAnalysisAgent(cfg)
    report={"benchmark_version":2,"benchmark_kind":"forced_model_calls_then_cached_replay",
        "cold_start_claimed":False,"config":str(config_path),"inputs_dir":str(enriched_dir),
        "input_count":len(inputs),"selected_cases":cases or [],"invalid_inputs":invalid,"expectations_path":str(expectations_path),
        "run_artifacts_dir":str(run_dir),"passes":{},"force_first":force_first}
    overall_deadline=time.monotonic()+(budget_seconds or cfg.analysis.overall_budget_seconds)
    for label,force in (("forced_inference",force_first),("cached_replay",False)):
        started=time.perf_counter();results=[];errors=[]
        pass_dir=run_dir/label;pass_dir.mkdir(parents=True,exist_ok=True)
        for _,enriched in inputs:
            if time.monotonic()>=overall_deadline:
                errors.append({"material_id":enriched.material_id,"error":"overall analysis benchmark budget exhausted"})
                continue
            try:
                result=agent.analyze(enriched,force=force,deadline=overall_deadline)
                write_result(result,pass_dir);results.append(result)
                export_results(results,pass_dir)
            except Exception as exc:
                errors.append({"material_id":enriched.material_id,"error":f"{type(exc).__name__}: {exc}"})
        metrics=evaluate(results,input_map,expectations)
        report["passes"][label]={"elapsed_seconds":time.perf_counter()-started,
            "cache_semantics":"forced inference; no model cold-load claim" if force else "reuse successful AI operation cache",
            "metrics":metrics,"errors":errors,"material_ids":[item.record.id for item in results]}
    first=report["passes"]["forced_inference"]["metrics"]
    cached=report["passes"]["cached_replay"]["metrics"]
    report["comparison"]={"first_model_calls":first["model_calls"],"cached_model_calls":cached["model_calls"],
        "first_cache_hits":first["cache_hits"],"cached_cache_hits":cached["cache_hits"],
        "first_tokens_current":first["tokens_current"],"cached_tokens_current":cached["tokens_current"],
        "cached_usage_is_reported_as_historical":True}
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path,default=Path("configs/local.yaml"))
    parser.add_argument("--enriched-dir",type=Path,default=Path("tests/fixtures/material_analysis/enriched"))
    parser.add_argument("--expectations",type=Path,default=Path("tests/fixtures/material_analysis/reference_expectations.json"))
    parser.add_argument("--output",type=Path,default=Path("docs/demo_material_analysis/benchmark_latest.json"))
    parser.add_argument("--limit",type=int)
    parser.add_argument("--budget-seconds",type=int)
    parser.add_argument("--no-force-first",action="store_true",help="Allow successful AI operation cache hits in the first pass")
    parser.add_argument("--case",action="append",dest="cases",help="Run a selected material ID or fixture filename stem; repeatable")
    args=parser.parse_args()
    run(args.config,args.enriched_dir,args.expectations,args.output,limit=args.limit,
        budget_seconds=args.budget_seconds,force_first=not args.no_force_first,cases=args.cases)
