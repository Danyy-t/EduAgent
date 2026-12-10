"""Offline Faster Whisper decoder and transcription smoke checks."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

from eduagent.asr import FasterWhisperASR, decode_audio_smoke
from eduagent.config import load_config


def sha256_file(path:Path)->str:
    digest=hashlib.sha256()
    with path.open("rb") as stream:
        while chunk:=stream.read(1024*1024):digest.update(chunk)
    return digest.hexdigest()


def distance(left:list[str],right:list[str])->int:
    row=list(range(len(right)+1))
    for i,a in enumerate(left,1):
        current=[i]
        for j,b in enumerate(right,1):current.append(min(current[-1]+1,row[j]+1,row[j-1]+(a!=b)))
        row=current
    return row[-1]


def reference_metrics(text:str,path:Path,asr_status:str)->dict:
    if asr_status not in {"success","low_confidence"} or not text.strip():
        return {"status":"not_measured_asr_not_successful_or_empty","wer":None,"cer":None}
    fixture=Path("tests/fixtures/multimodal/ground_truth.json")
    if not fixture.is_file():return {"status":"ground_truth_missing","wer":None,"cer":None}
    ground=json.loads(fixture.read_text(encoding="utf-8-sig"))
    if ground.get("audio_sha256"," ").lower()!=sha256_file(path).lower():
        return {"status":"audio_hash_does_not_match_ground_truth","wer":None,"cer":None}
    reference=ground.get("known_russian_phrase","")
    ref_words=re.findall(r"\w+",reference.casefold(),flags=re.UNICODE)
    hyp_words=re.findall(r"\w+",text.casefold(),flags=re.UNICODE)
    ref_chars=[char for char in reference.casefold() if char.isalnum()]
    hyp_chars=[char for char in text.casefold() if char.isalnum()]
    return {"status":"measured","reference_text":reference,
        "wer":distance(ref_words,hyp_words)/len(ref_words) if ref_words else None,
        "cer":distance(ref_chars,hyp_chars)/len(ref_chars) if ref_chars else None}


def run(audio:Path,config_path:Path,mode:str,output:Path)->dict:
    audio=audio.resolve();output.parent.mkdir(parents=True,exist_ok=True)
    if mode=="decode":
        result=decode_audio_smoke(audio)
    else:
        cfg=load_config(config_path)
        asr=FasterWhisperASR(cfg.multimodal.asr)
        before=time.perf_counter()
        record=asr.transcribe(audio,material_id="known-russian-speech",source_id="host-audio",
            artifact_id=sha256_file(audio),root_id="host-audio",
            provenance={"kind":"host_acceptance_reference","sha256":sha256_file(audio)})
        elapsed=time.perf_counter()-before
        result={"status":record.status,"audio_path":str(audio),"audio_sha256":sha256_file(audio),
            "processing_seconds":elapsed,"audio_duration_seconds":record.audio_duration_seconds,
            "real_time_factor":(record.duration_seconds/record.audio_duration_seconds
                if record.audio_duration_seconds else None),"transcript":record.text,
            "segments":[segment.model_dump(mode="json") for segment in record.segments],
            "provenance":record.provenance,"cache_status":record.cache_status,
            "errors":record.errors,"warnings":record.warnings,
            "reference_metrics":reference_metrics(record.text,audio,record.status)}
    result["mode"]=mode;result["created_at_local"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio",type=Path,default=Path("data/host_acceptance/known_russian_speech.wav"))
    parser.add_argument("--config",type=Path,default=Path("configs/local.yaml"))
    parser.add_argument("--mode",choices=("decode","transcribe"),default="decode",
        help="decode checks Faster Whisper/PyAV without loading model weights; transcribe runs local CPU ASR")
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    target=args.output or Path("docs/demo_multimodal")/("asr_decode_smoke.json" if args.mode=="decode" else "asr_host_smoke.json")
    try:
        result=run(args.audio,args.config,args.mode,target)
        if result.get("status") not in {"success","no_speech","low_confidence"}:sys.exit(1)
    except Exception as exc:
        error={"status":"failed","mode":args.mode,"audio_path":str(args.audio),
            "error_type":type(exc).__name__,"error":str(exc)}
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(json.dumps(error,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps(error,ensure_ascii=False,indent=2));sys.exit(1)
