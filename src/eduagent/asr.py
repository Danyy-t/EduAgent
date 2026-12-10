"""CPU Faster Whisper adapter that never downloads a model and can be hard-stopped."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import multiprocessing as mp
import os
import time
import uuid
from pathlib import Path
from typing import Any

from .config import ASRConfig
from .multimodal_cache import OperationCache
from .multimodal_models import ASRResult, ASRSegment, ASRWord

ASR_ADAPTER_VERSION="eduagent-faster-whisper-adapter-v1"
PYAV_MIN_VERSION=(11,0)
PYAV_MAX_MAJOR=19


def pyav_compatibility(version:str)->tuple[bool,str|None]:
    """Return whether the installed PyAV exposes the API Faster Whisper 1.2.1 needs."""
    try:
        parts=tuple(int(part) for part in version.split(".")[:2])
        major,minor=(parts+(0,0))[:2]
    except (TypeError,ValueError):
        return False,f"Cannot determine PyAV version from {version!r}"
    if major<PYAV_MIN_VERSION[0]:
        return False,f"PyAV {version} is too old; install av>={PYAV_MIN_VERSION[0]},<{PYAV_MAX_MAJOR}"
    if major>=PYAV_MAX_MAJOR:
        return False,(f"PyAV {version} is incompatible with Faster Whisper 1.2.1 audio decoding; "
                      f"av.open no longer accepts metadata_errors. Install av>={PYAV_MIN_VERSION[0]},<{PYAV_MAX_MAJOR}.")
    return True,None


def decode_audio_smoke(path:Path)->dict[str,Any]:
    """Decode a short local audio file through Faster Whisper without loading its model."""
    path=Path(path)
    if not path.is_file():raise FileNotFoundError(f"Audio file does not exist: {path}")
    import faster_whisper
    av_version=importlib.metadata.version("av")
    compatible,error=pyav_compatibility(av_version)
    if not compatible:raise RuntimeError(error)
    from faster_whisper.audio import decode_audio
    started=time.perf_counter()
    samples=decode_audio(str(path),sampling_rate=16000)
    return {"status":"success","path":str(path),"faster_whisper_version":getattr(faster_whisper,"__version__","unknown"),
        "av_version":av_version,"sample_rate":16000,"sample_count":len(samples),
        "duration_seconds":len(samples)/16000,"processing_seconds":time.perf_counter()-started}


def _worker(queue, model_path:str, audio_path:str, options:dict[str,Any])->None:
    try:
        from faster_whisper import WhisperModel
        model=WhisperModel(model_path,device="cpu",compute_type=options["compute_type"],
            cpu_threads=options["cpu_threads"],num_workers=1,local_files_only=True)
        segments,info=model.transcribe(audio_path,language=options.get("language"),
            beam_size=options["beam_size"],word_timestamps=True,vad_filter=True,
            condition_on_previous_text=False)
        rows=[]
        for segment in segments:
            words=[]
            for word in segment.words or []:
                words.append({"text":word.word,"start":word.start,"end":word.end,
                              "probability":getattr(word,"probability",None)})
            rows.append({"text":segment.text,"start":segment.start,"end":segment.end,"words":words,
                "avg_logprob":getattr(segment,"avg_logprob",None),
                "no_speech_probability":getattr(segment,"no_speech_prob",None)})
        queue.put({"ok":True,"segments":rows,"language":info.language,
                   "language_probability":getattr(info,"language_probability",None),
                   "audio_duration":getattr(info,"duration",None)})
    except BaseException as exc:
        queue.put({"ok":False,"error":f"{type(exc).__name__}: {exc}"})


def _sha256(path:Path)->str:
    h=hashlib.sha256()
    with path.open("rb") as stream:
        while chunk:=stream.read(1024*1024):h.update(chunk)
    return h.hexdigest()


def _model_fingerprint(path:Path,deadline:float|None=None)->str:
    h=hashlib.sha256()
    for file in sorted(x for x in path.rglob("*") if x.is_file()):
        relative=str(file.relative_to(path)).replace("\\","/")
        h.update(relative.encode());h.update(str(file.stat().st_size).encode())
        with file.open("rb") as stream:
            while chunk:=stream.read(1024*1024):
                if deadline is not None and time.monotonic()>=deadline:raise TimeoutError("ASR model fingerprint exceeded the operation deadline")
                h.update(chunk)
    return h.hexdigest()


class FasterWhisperASR:
    def __init__(self,config:ASRConfig,*,cache:OperationCache|None=None):
        self.config=config;self.cache=cache;self._fingerprint:str|None=None

    def probe(self)->dict[str,Any]:
        if not self.config.enabled:return {"available":False,"status":"disabled","error":"ASR is disabled in configuration"}
        if self.config.model_path is None or not self.config.model_path.is_dir():
            return {"available":False,"status":"model_missing","error":f"Local ASR model directory is missing: {self.config.model_path}"}
        # A local CTranslate2 model directory alone can still trigger a tokenizer
        # lookup by some Faster Whisper versions if tokenizer.json is absent.
        # Require the local tokenizer as well so runtime cannot fall back to Hub.
        required_files=(self.config.model_path/"config.json",self.config.model_path/"model.bin",
                        self.config.model_path/"tokenizer.json")
        missing_files=[str(path) for path in required_files if not path.is_file()]
        if missing_files:
            return {"available":False,"status":"model_incomplete",
                    "error":"Local Faster Whisper model is incomplete; missing: "+", ".join(missing_files),
                    "model_path":str(self.config.model_path)}
        try:
            import faster_whisper
            try:av_version=importlib.metadata.version("av")
            except importlib.metadata.PackageNotFoundError:
                return {"available":False,"status":"dependency_missing","error":"PyAV is required by Faster Whisper"}
            compatible,error=pyav_compatibility(av_version)
            if not compatible:
                return {"available":False,"status":"incompatible_dependency","version":getattr(faster_whisper,"__version__","unknown"),
                    "faster_whisper_version":getattr(faster_whisper,"__version__","unknown"),"av_version":av_version,
                    "model_path":str(self.config.model_path),"error":error}
            return {"available":True,"status":"ready","version":getattr(faster_whisper,"__version__","unknown"),
                    "faster_whisper_version":getattr(faster_whisper,"__version__","unknown"),"av_version":av_version,
                    "model_path":str(self.config.model_path),"model_id":self.config.model_id,
                    "compute_type":self.config.compute_type,"device":"cpu"}
        except ImportError:
            return {"available":False,"status":"dependency_missing","error":"faster-whisper is not installed"}

    def transcribe(self,path:Path,*,material_id:str,source_id:str,artifact_id:str,
                   root_id:str|None=None,parent_id:str|None=None,source_start_seconds:float=0,
                   source_end_seconds:float|None=None,provenance:dict|None=None,force:bool=False,
                   deadline:float|None=None)->ASRResult:
        started=time.perf_counter();path=Path(path);prov=dict(provenance or {})
        prov.update({"path":str(path),"root_id":root_id,"parent_id":parent_id,
                     "source_start_seconds":source_start_seconds,"source_end_seconds":source_end_seconds})
        base={"operation_id":uuid.uuid4().hex,"material_id":material_id,"source_id":source_id,
              "artifact_id":artifact_id,"root_id":root_id,"parent_id":parent_id,
              "model_id":self.config.model_id,"parameters":{"device":"cpu","compute_type":self.config.compute_type,
              "beam_size":self.config.beam_size,"language":self.config.language,
              "timeout_seconds":self.config.timeout_seconds,"isolate_process":self.config.isolate_process},
              "source_start_seconds":source_start_seconds,"source_end_seconds":source_end_seconds,
              "provenance":prov}
        probe=self.probe()
        if not probe["available"]:
            status="skipped" if probe["status"]=="disabled" else "unavailable"
            return ASRResult(**base,status=status,errors=[probe["error"]],duration_seconds=time.perf_counter()-started)
        base["parameters"].update({"faster_whisper_version":probe.get("faster_whisper_version"),
            "av_version":probe.get("av_version")})
        try:
            if not path.is_file():raise FileNotFoundError(f"ASR audio artifact does not exist: {path}")
            operation_timeout=self.config.timeout_seconds if deadline is None else min(self.config.timeout_seconds,deadline-time.monotonic())
            if operation_timeout<=0:return ASRResult(**base,status="skipped",errors=[],warnings=["overall multimodal deadline exhausted"],duration_seconds=time.perf_counter()-started)
            audio_sha=_sha256(path)
            assert self.config.model_path is not None
            if self._fingerprint is None:self._fingerprint=_model_fingerprint(self.config.model_path,deadline or (started+operation_timeout))
            package_version=probe["version"]
            key=OperationCache.key({"audio_sha256":audio_sha,"adapter":ASR_ADAPTER_VERSION,
                "package_version":package_version,"av_version":probe["av_version"],"model_id":self.config.model_id,
                "model_fingerprint":self._fingerprint,"language":self.config.language,
                "compute_type":self.config.compute_type,"beam_size":self.config.beam_size,
                "cpu_threads":self.config.cpu_threads,"timeout_seconds":operation_timeout,
                "word_timestamps":True,"vad_filter":True})
            if self.cache and not force:
                cached=self.cache.get(key,ASRResult,material_id=material_id,source_id=source_id,
                    artifact_id=artifact_id,provenance=prov)
                if cached:return cached
            options={"compute_type":self.config.compute_type,"cpu_threads":self.config.cpu_threads,
                     "beam_size":self.config.beam_size,"language":self.config.language}
            if self.config.isolate_process:
                ctx=mp.get_context("spawn");queue=ctx.Queue(maxsize=1)
                worker=ctx.Process(target=_worker,args=(queue,str(self.config.model_path),str(path),options),daemon=True)
                worker.start();expires=time.monotonic()+operation_timeout;payload=None
                while time.monotonic()<expires and payload is None:
                    try:payload=queue.get(timeout=min(.2,max(.01,expires-time.monotonic())))
                    except Exception:
                        if not worker.is_alive():break
                worker.join(max(0,expires-time.monotonic()))
                if worker.is_alive():
                    worker.terminate();worker.join(5)
                    return ASRResult(**base,status="timeout",errors=[f"ASR worker exceeded {operation_timeout:.2f}s and was terminated"],duration_seconds=time.perf_counter()-started)
                if payload is None:
                    try:payload=queue.get(timeout=1)
                    except Exception as exc:raise RuntimeError(f"ASR worker exited with code {worker.exitcode} without a result") from exc
                queue.close()
            else:
                from faster_whisper import WhisperModel
                model=WhisperModel(str(self.config.model_path),device="cpu",compute_type=self.config.compute_type,
                    cpu_threads=self.config.cpu_threads,num_workers=1,local_files_only=True)
                segments,info=model.transcribe(str(path),language=self.config.language,beam_size=self.config.beam_size,
                    word_timestamps=True,vad_filter=True,condition_on_previous_text=False)
                payload={"ok":True,"segments":[],"language":info.language,
                    "language_probability":getattr(info,"language_probability",None),
                    "audio_duration":getattr(info,"duration",None)}
                for seg in segments:
                    payload["segments"].append({"text":seg.text,"start":seg.start,"end":seg.end,
                        "avg_logprob":getattr(seg,"avg_logprob",None),"no_speech_probability":getattr(seg,"no_speech_prob",None),
                        "words":[{"text":w.word,"start":w.start,"end":w.end,"probability":getattr(w,"probability",None)} for w in (seg.words or [])]})
            if not payload.get("ok"):raise RuntimeError(payload.get("error","ASR worker failed"))
            offset=float(source_start_seconds)
            segments=[]
            for row in payload["segments"]:
                words=[ASRWord(text=w["text"],start_seconds=offset+float(w["start"]),
                    end_seconds=offset+float(w["end"]),probability=w.get("probability")) for w in row.get("words",[])]
                segments.append(ASRSegment(text=row["text"].strip(),start_seconds=offset+float(row["start"]),
                    end_seconds=offset+float(row["end"]),words=words,avg_logprob=row.get("avg_logprob"),
                    no_speech_probability=row.get("no_speech_probability")))
            probabilities=[s.avg_logprob for s in segments if s.avg_logprob is not None]
            status="no_speech" if not segments else ("low_confidence" if probabilities and sum(probabilities)/len(probabilities)<self.config.low_confidence_logprob else "success")
            result_data=base|{"provenance":prov|{"sha256":audio_sha}}
            result=ASRResult(**result_data,status=status,text=" ".join(s.text for s in segments),segments=segments,
                language=payload.get("language"),language_probability=payload.get("language_probability"),
                audio_duration_seconds=payload.get("audio_duration") or (max((s.end_seconds for s in segments),default=offset)-offset),
                model_version=f"{self.config.model_id}:{self._fingerprint}",duration_seconds=time.perf_counter()-started,
                )
            if self.cache:self.cache.put(key,result);result=result.model_copy(update={"cache_status":"miss"})
            return result
        except TimeoutError as exc:
            return ASRResult(**base,status="timeout",errors=[f"{type(exc).__name__}: {exc}"],duration_seconds=time.perf_counter()-started)
        except Exception as exc:
            return ASRResult(**base,status="failed",errors=[f"{type(exc).__name__}: {exc}"],duration_seconds=time.perf_counter()-started)

