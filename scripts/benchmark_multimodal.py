"""Measure local enrichment against existing envelopes; never invent metrics or outputs."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from eduagent.ai_models import MaterialEnvelope
from eduagent.config import load_config
from eduagent.enrichment import MultimodalEnrichmentEngine


def load_envelopes(directory:Path,limit:int|None):
    result=[];errors=[]
    for path in sorted(directory.glob("*.json")):
        try:result.append(MaterialEnvelope.model_validate_json(path.read_text(encoding="utf-8")))
        except Exception as exc:errors.append({"path":str(path),"error":f"{type(exc).__name__}: {exc}"})
        if limit and len(result)>=limit:break
    return result,errors


def aggregate(records):
    ops=[item for record in records for item in [*record.ocr_results,*record.asr_results,*record.vision_results]]
    asr=[item for item in ops if hasattr(item,"audio_duration_seconds") and item.status in {"success","low_confidence"}]
    audio_seconds=sum(item.audio_duration_seconds or 0 for item in asr)
    asr_seconds=sum(item.duration_seconds for item in asr)
    coverage={}
    for record in records:
        for key,value in record.artifact_coverage.items():
            if key.endswith("_status_counts"):
                aggregate=coverage.setdefault(key,{})
                for status,count in value.items():aggregate[status]=aggregate.get(status,0)+count
            elif isinstance(value,int):coverage[key]=coverage.get(key,0)+value
    return {"materials":len(records),"statuses":{name:sum(x.processing_status==name for x in records) for name in ("success","partial","failed")},
        "artifacts_seen":coverage.get("artifacts_total",0),"operations":{"ocr":len([x for x in ops if x.__class__.__name__=="OCRResult"]),
        "asr":len([x for x in ops if x.__class__.__name__=="ASRResult"]),"vision":len([x for x in ops if x.__class__.__name__=="VisionResult"]),
        "vision_model_calls":coverage.get("vision_model_calls",0),"cache_hits":coverage.get("cache_hits",0),"cache_misses":coverage.get("cache_misses",0)},
        "cache_hits":coverage.get("cache_hits",0),"cache_misses":coverage.get("cache_misses",0),
        "audio_duration_seconds":audio_seconds,"asr_processing_seconds":asr_seconds,
        "asr_real_time_factor":asr_seconds/audio_seconds if audio_seconds>0 else None,
        "coverage":coverage,"errors":[error for item in ops for error in item.errors],
        "warnings":[warning for item in ops for warning in item.warnings]}


def run(config_path:Path,envelopes_dir:Path,output:Path,*,limit:int|None=None,budget_seconds:int|None=None,force:bool=False):
    cfg=load_config(config_path);envelopes,invalid=load_envelopes(envelopes_dir,limit)
    result={"benchmark_version":1,"config":str(config_path),"envelopes_dir":str(envelopes_dir),
        "input_materials":len(envelopes),"invalid_envelopes":invalid,"runs":{},"reference_metrics":
        {"wer":None,"cer":None,"status":"not_available_until_reference_audio_is_included_in_envelopes"}}
    engine=MultimodalEnrichmentEngine(cfg)
    for label,force_run in (("first",force),("repeat",False)):
        start=time.perf_counter();records=[];material_errors=[]
        for envelope in envelopes:
            try:records.append(engine.enrich(envelope,output_dir=output/label,force=force_run,budget_seconds=budget_seconds))
            except Exception as exc:material_errors.append({"material_id":envelope.material_id,"error":f"{type(exc).__name__}: {exc}"})
        result["runs"][label]={"elapsed_seconds":time.perf_counter()-start,"metrics":aggregate(records),
                                "material_errors":material_errors,
                                "material_ids":[record.material_id for record in records]}
    first=result["runs"]["first"]["metrics"];repeat=result["runs"]["repeat"]["metrics"]
    result["cache_comparison"]={"first_hits":first["cache_hits"],"repeat_hits":repeat["cache_hits"],
        "first_misses":first["cache_misses"],"repeat_misses":repeat["cache_misses"],
        "first_model_calls":first["operations"]["vision_model_calls"],
        "repeat_model_calls":repeat["operations"]["vision_model_calls"],
        "elapsed_speedup":(result["runs"]["first"]["elapsed_seconds"]/result["runs"]["repeat"]["elapsed_seconds"]
            if result["runs"]["repeat"]["elapsed_seconds"]>0 else None)}
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",type=Path,default=Path("configs/local.yaml"))
    parser.add_argument("--envelopes-dir",type=Path,default=Path("docs/demo_local_ai/material_envelopes"))
    parser.add_argument("--output",type=Path,default=Path("docs/demo_multimodal/benchmark_latest.json"))
    parser.add_argument("--limit",type=int)
    parser.add_argument("--budget-seconds",type=int)
    parser.add_argument("--force",action="store_true")
    args=parser.parse_args()
    run(args.config,args.envelopes_dir,args.output,limit=args.limit,budget_seconds=args.budget_seconds,force=args.force)
