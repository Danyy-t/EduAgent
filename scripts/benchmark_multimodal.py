"""Measure local enrichment against existing envelopes; never invent metrics or outputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from pathlib import Path

from eduagent.ai_models import MaterialEnvelope
from eduagent.config import load_config
from eduagent.enrichment import MultimodalEnrichmentEngine
from eduagent.enrichment import merge_overlapping_transcripts


def sha256_file(path:Path)->str:
    digest=hashlib.sha256()
    with path.open("rb") as stream:
        while chunk:=stream.read(1024*1024):digest.update(chunk)
    return digest.hexdigest()


def load_envelopes(directory:Path,limit:int|None):
    result=[];errors=[]
    for path in sorted(directory.glob("*.json")):
        try:result.append(MaterialEnvelope.model_validate_json(path.read_text(encoding="utf-8")))
        except Exception as exc:errors.append({"path":str(path),"error":f"{type(exc).__name__}: {exc}"})
        if limit and len(result)>=limit:break
    return result,errors


def aggregate(records):
    ops=[item for record in records for item in [*record.ocr_results,*record.asr_results,*record.vision_results]]
    warnings=[];cached_historical_warnings=[]
    for item in ops:
        for warning in item.warnings:
            if item.cache_status=="hit" and warning.startswith("ai_cache_miss:"):
                cached_historical_warnings.append(warning)
            else:warnings.append(warning)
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
    by_modality={}
    for key,items in (("ocr",[x for record in records for x in record.ocr_results]),
                      ("asr",[x for record in records for x in record.asr_results]),
                      ("vision",[x for record in records for x in record.vision_results])):
        by_modality[key]={"operations":len(items),
            "statuses":{status:sum(item.status==status for item in items)
                        for status in sorted({item.status for item in items})},
            "cache_hits":sum(item.cache_status=="hit" for item in items),
            "cache_misses":sum(item.cache_status=="miss" for item in items)}
    return {"materials":len(records),"statuses":{name:sum(x.processing_status==name for x in records) for name in ("success","partial","failed")},
        "artifacts_seen":coverage.get("artifacts_total",0),"operations":{"ocr":len([x for x in ops if x.__class__.__name__=="OCRResult"]),
        "asr":len([x for x in ops if x.__class__.__name__=="ASRResult"]),"vision":len([x for x in ops if x.__class__.__name__=="VisionResult"]),
        "vision_model_calls":coverage.get("vision_model_calls",0),"cache_hits":coverage.get("cache_hits",0),"cache_misses":coverage.get("cache_misses",0),
        "by_modality":by_modality},
        "cache_hits":coverage.get("cache_hits",0),"cache_misses":coverage.get("cache_misses",0),
        "audio_duration_seconds":audio_seconds,"asr_processing_seconds":asr_seconds,
        "asr_real_time_factor":asr_seconds/audio_seconds if audio_seconds>0 else None,
        "coverage":coverage,"errors":[error for item in ops for error in item.errors],
        "warnings":warnings,"cached_historical_warnings":cached_historical_warnings}


def _edit_distance(reference:list[str],hypothesis:list[str])->int:
    previous=list(range(len(hypothesis)+1))
    for i,left in enumerate(reference,1):
        current=[i]
        for j,right in enumerate(hypothesis,1):
            current.append(min(current[-1]+1,previous[j]+1,previous[j-1]+(left!=right)))
        previous=current
    return previous[-1]


def reference_metrics(records, ground_truth_path:Path|None=None):
    fixture=ground_truth_path or Path("tests/fixtures/multimodal/ground_truth.json")
    if not fixture.is_file():return {"wer":None,"cer":None,"status":"no_ground_truth_fixture"}
    ground=json.loads(fixture.read_text(encoding="utf-8"));digest=ground.get("audio_sha256")
    if not digest:return {"wer":None,"cer":None,"status":"no_reference_speech_audio_was_created_or_supplied"}
    reference=ground.get("known_russian_phrase","")
    transcripts=[];matched=False
    for record in records:
        record_matches=any(source.get("sha256") and source["sha256"].lower()==digest.lower()
                           for source in record.original_envelope.get("source_files",[]))
        if record_matches:matched=True;transcripts.extend(record.asr_results)
    if not matched:return {"wer":None,"cer":None,"status":"no_envelope_source_matches_reference_audio_sha256"}
    if not any(item.status in {"success","no_speech","low_confidence"} for item in transcripts):
        return {"wer":None,"cer":None,"status":"asr_did_not_complete_for_reference_audio"}
    hypothesis=merge_overlapping_transcripts(transcripts)["text"]
    ref_words=re.findall(r"\w+",reference.casefold(),flags=re.UNICODE)
    hyp_words=re.findall(r"\w+",hypothesis.casefold(),flags=re.UNICODE)
    ref_chars=[char for char in reference.casefold() if char.isalnum()]
    hyp_chars=[char for char in hypothesis.casefold() if char.isalnum()]
    return {"wer":_edit_distance(ref_words,hyp_words)/len(ref_words) if ref_words else None,
        "cer":_edit_distance(ref_chars,hyp_chars)/len(ref_chars) if ref_chars else None,
        "reference_text":reference,"hypothesis_text":hypothesis,"status":"measured"}


def run(config_path:Path,envelopes_dir:Path,output:Path,*,limit:int|None=None,budget_seconds:int|None=None,
        force:bool=False,require_audio:bool=False,ground_truth_path:Path|None=None):
    cfg=load_config(config_path)
    # Audio-required runs inspect the complete input directory; a numeric limit
    # must not accidentally hide the speech envelope due to filename ordering.
    envelopes,invalid=load_envelopes(envelopes_dir,None if require_audio else limit)
    audio_types={"audio","audio_segment"}
    audio_materials=[env for env in envelopes if any(a.artifact_type in audio_types for a in env.artifacts)]
    if require_audio and not audio_materials:
        raise ValueError(f"No envelope with audio/audio_segment artifacts found under {envelopes_dir}")
    if require_audio and not cfg.multimodal.asr.enabled:
        raise ValueError("--require-audio was set, but multimodal.asr.enabled is false")
    if require_audio:
        fixture=ground_truth_path or Path("tests/fixtures/multimodal/ground_truth.json")
        ground=json.loads(fixture.read_text(encoding="utf-8-sig"))
        reference_path=Path(ground.get("audio_file") or "")
        reference_hash=ground.get("audio_sha256")
        if not reference_hash or not reference_path.is_file():
            raise ValueError("Audio-required benchmark needs a real reference WAV recorded/generated and hashed in ground_truth.json")
        digest=sha256_file(reference_path)
        if digest.lower()!=reference_hash.lower():
            raise ValueError("Reference WAV SHA-256 does not match ground_truth.json; regenerate fixtures after recording")
        if not any(source.sha256 and source.sha256.lower()==reference_hash.lower()
                   for env in audio_materials for source in env.source_files):
            raise ValueError("No selected audio material source matches the ground-truth WAV SHA-256; rerun inventory/extract/group/prepare")
    # Enrichment writes per-material JSON files under its output directory. Keep
    # those files separate from the benchmark summary JSON itself.
    run_output_dir=output.with_name(f"{output.stem}_runs")
    result={"benchmark_version":1,"config":str(config_path),"envelopes_dir":str(envelopes_dir),
        "input_materials":len(envelopes),"audio_materials":len(audio_materials),
        "invalid_envelopes":invalid,"require_audio":require_audio,
        "run_artifacts_dir":str(run_output_dir),"runs":{},"reference_metrics":{}}
    engine=MultimodalEnrichmentEngine(cfg)
    first_records=[]
    for label,force_run in (("first",force),("repeat",False)):
        start=time.perf_counter();records=[];material_errors=[]
        for envelope in envelopes:
            try:records.append(engine.enrich(envelope,output_dir=run_output_dir/label,force=force_run,budget_seconds=budget_seconds))
            except Exception as exc:material_errors.append({"material_id":envelope.material_id,"error":f"{type(exc).__name__}: {exc}"})
        if label=="first":first_records=records
        result["runs"][label]={"elapsed_seconds":time.perf_counter()-start,"metrics":aggregate(records),
                                "material_errors":material_errors,
                                "material_ids":[record.material_id for record in records]}
    result["reference_metrics"]=reference_metrics(first_records,ground_truth_path)
    first=result["runs"]["first"]["metrics"];repeat=result["runs"]["repeat"]["metrics"]
    result["cache_comparison"]={"first_hits":first["cache_hits"],"repeat_hits":repeat["cache_hits"],
        "first_misses":first["cache_misses"],"repeat_misses":repeat["cache_misses"],
        "by_modality":{name:{"first_hits":first["operations"]["by_modality"][name]["cache_hits"],
            "first_misses":first["operations"]["by_modality"][name]["cache_misses"],
            "repeat_hits":repeat["operations"]["by_modality"][name]["cache_hits"],
            "repeat_misses":repeat["operations"]["by_modality"][name]["cache_misses"]}
            for name in ("ocr","asr","vision")},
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
    parser.add_argument("--require-audio",action="store_true",
                        help="Fail unless loaded envelopes contain an audio/audio_segment artifact and ASR is enabled")
    parser.add_argument("--ground-truth",type=Path,
                        help="Independent JSON reference for the supplied acceptance recording")
    args=parser.parse_args()
    run(args.config,args.envelopes_dir,args.output,limit=args.limit,budget_seconds=args.budget_seconds,
        force=args.force,require_audio=args.require_audio,ground_truth_path=args.ground_truth)
