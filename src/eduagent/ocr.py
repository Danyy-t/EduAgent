"""Offline Tesseract OCR adapter with explicit statuses and an atomic cache."""
from __future__ import annotations

import csv
import hashlib
import io
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .config import OCRConfig
from .multimodal_cache import OperationCache
from .multimodal_models import OCRBlock, OCRResult

OCR_ENGINE_VERSION = "eduagent-tesseract-adapter-v1"


class TesseractOCR:
    def __init__(self, config: OCRConfig, *, cache: OperationCache | None = None):
        self.config=config;self.cache=cache;self._version:str|None=None;self._languages:set[str]|None=None;self._probe_result=None
        self._language_fingerprints:dict[str,str]|None=None

    def executable(self) -> str | None:
        configured=self.config.executable or (Path(os.environ["EDUAGENT_TESSERACT"]) if os.getenv("EDUAGENT_TESSERACT") else None)
        if configured:
            return str(configured) if Path(configured).is_file() else None
        return shutil.which("tesseract")

    def probe(self,timeout_seconds:float|None=None) -> dict[str, Any]:
        if self._probe_result is not None:return dict(self._probe_result)
        exe=self.executable()
        if not exe:
            self._probe_result={"available":False,"executable":None,"error":"Tesseract executable was not found"}
            return dict(self._probe_result)
        try:
            timeout=min(10.0,timeout_seconds or float(self.config.timeout_seconds))
            version=subprocess.run([exe,"--version"],capture_output=True,timeout=timeout,check=False)
            if version.returncode:return {"available":False,"executable":exe,"error":version.stderr.decode("utf-8","replace")[:1000]}
            list_command=[exe,"--list-langs"]
            if self.config.tessdata_dir:list_command.extend(["--tessdata-dir",str(self.config.tessdata_dir)])
            listing=subprocess.run(list_command,capture_output=True,timeout=timeout,check=False)
            languages={line.strip() for line in listing.stdout.decode("utf-8","replace").splitlines()
                       if line.strip() and not line.startswith("List of available")}
            self._version=version.stdout.decode("utf-8","replace").splitlines()[0].strip()
            self._languages=languages
            missing=sorted(set(self.config.languages)-languages)
            self._probe_result={"available":not missing,"executable":exe,"version":self._version,
                    "languages":sorted(languages),"missing_languages":missing,
                    "error":f"Missing language data: {', '.join(missing)}" if missing else None}
            return dict(self._probe_result)
        except (OSError,subprocess.TimeoutExpired) as exc:
            self._probe_result={"available":False,"executable":exe,"error":f"{type(exc).__name__}: {exc}"}
            return dict(self._probe_result)

    def _preprocess(self,path:Path)->tuple[bytes,tuple[int,int]]:
        from PIL import Image,ImageEnhance,ImageOps
        with Image.open(path) as original:
            image=ImageOps.exif_transpose(original).convert("L")
            if image.width*image.height>80_000_000:raise ValueError("OCR image pixel limit exceeded")
            if self.config.scale>1:image=image.resize((int(image.width*self.config.scale),int(image.height*self.config.scale)))
            if self.config.preprocess in {"contrast","binarize"}:image=ImageEnhance.Contrast(image).enhance(1.7)
            if self.config.preprocess=="binarize":image=image.point(lambda value:255 if value>165 else 0)
            output=io.BytesIO();image.save(output,format="PNG")
            return output.getvalue(),(original.width,original.height)

    def _language_data_fingerprints(self,exe:str)->dict[str,str]:
        if self._language_fingerprints is not None:return self._language_fingerprints
        tessdata=self.config.tessdata_dir or (Path(os.environ["TESSDATA_PREFIX"]) if os.getenv("TESSDATA_PREFIX") else Path(exe).parent/"tessdata")
        values={}
        for language in sorted(set(self.config.languages)):
            path=tessdata/f"{language}.traineddata"
            if not path.is_file():values[language]="unresolved-by-path"
            else:
                digest=hashlib.sha256()
                with path.open("rb") as stream:
                    while chunk:=stream.read(1024*1024):digest.update(chunk)
                values[language]=digest.hexdigest()
        self._language_fingerprints=values
        return values

    def recognize(self, path:Path, *, material_id:str, source_id:str, artifact_id:str,
                  root_id:str|None=None,parent_id:str|None=None,provenance:dict|None=None,
                  force:bool=False,deadline:float|None=None) -> OCRResult:
        started=time.perf_counter();path=Path(path);prov=dict(provenance or {})
        prov.update({"path":str(path),"root_id":root_id,"parent_id":parent_id})
        base={"operation_id":uuid.uuid4().hex,"material_id":material_id,"source_id":source_id,
              "artifact_id":artifact_id,"root_id":root_id,"parent_id":parent_id,
              "languages":self.config.languages,
              "parameters":{"preprocess":self.config.preprocess,"scale":self.config.scale,
                            "timeout_seconds":self.config.timeout_seconds,
                            "max_image_bytes":self.config.max_image_bytes},"provenance":prov}
        try:
            if not self.config.enabled:
                return OCRResult(**base,status="skipped",warnings=["OCR is disabled in configuration"])
            if not path.is_file():raise FileNotFoundError(f"OCR artifact does not exist: {path}")
            if path.stat().st_size>self.config.max_image_bytes:
                raise ValueError(f"OCR image exceeds byte limit ({path.stat().st_size} > {self.config.max_image_bytes})")
            remaining=self.config.timeout_seconds if deadline is None else min(self.config.timeout_seconds,deadline-time.monotonic())
            if remaining<=0:return OCRResult(**base,status="skipped",warnings=["overall multimodal deadline exhausted"],duration_seconds=time.perf_counter()-started)
            digest=hashlib.sha256()
            with path.open("rb") as stream:
                while chunk:=stream.read(1024*1024):digest.update(chunk)
            raw_hash=digest.hexdigest()
            probe=self.probe(remaining)
            if not probe["available"]:
                return OCRResult(**base,status="unavailable",version=probe.get("version"),
                    errors=[probe.get("error") or "Tesseract unavailable"],duration_seconds=time.perf_counter()-started)
            assert probe.get("version")
            languages=sorted(set(self.config.languages))
            language_data=self._language_data_fingerprints(probe["executable"])
            key=OperationCache.key({"sha256":raw_hash,"adapter":OCR_ENGINE_VERSION,"tesseract":probe["version"],
                "languages":languages,"preprocess":self.config.preprocess,"scale":self.config.scale,
                "min_mean_confidence":self.config.min_mean_confidence,
                "max_image_bytes":self.config.max_image_bytes,"language_data":language_data})
            if self.cache and not force:
                cached=self.cache.get(key,OCRResult,material_id=material_id,source_id=source_id,
                    artifact_id=artifact_id,provenance=prov)
                if cached:return cached
            input_bytes,dimensions=self._preprocess(path)
            command=[probe["executable"],"stdin","stdout","-l","+".join(languages),"--psm","3","tsv"]
            if self.config.tessdata_dir:command.extend(["--tessdata-dir",str(self.config.tessdata_dir)])
            remaining=self.config.timeout_seconds if deadline is None else min(self.config.timeout_seconds,deadline-time.monotonic())
            if remaining<=0:return OCRResult(**base,status="skipped",warnings=["overall multimodal deadline exhausted"],duration_seconds=time.perf_counter()-started)
            completed=subprocess.run(command,input=input_bytes,capture_output=True,timeout=remaining,check=False)
            if completed.returncode:
                raise RuntimeError(f"Tesseract exited {completed.returncode}: {completed.stderr.decode('utf-8','replace')[:1000]}")
            rows=csv.DictReader(io.StringIO(completed.stdout.decode("utf-8","replace")),delimiter="\t")
            blocks=[]
            for row in rows:
                text=(row.get("text") or "").strip()
                if not text:continue
                try:confidence=float(row.get("conf",""))
                except ValueError:confidence=None
                scale=self.config.scale
                blocks.append(OCRBlock(text=text,left=round(int(row["left"])/scale),top=round(int(row["top"])/scale),
                    width=round(int(row["width"])/scale),height=round(int(row["height"])/scale),
                    confidence=confidence if confidence is not None and confidence>=0 else None))
            scores=[block.confidence for block in blocks if block.confidence is not None]
            mean=sum(scores)/len(scores) if scores else None
            text="\n".join(block.text for block in blocks)
            status="empty" if not text else ("low_quality" if mean is not None and mean<self.config.min_mean_confidence else "success")
            result_data=base|{"provenance":prov|{"sha256":raw_hash,"dimensions":dimensions}}
            result=OCRResult(**result_data,status=status,text=text,blocks=blocks,version=probe["version"],
                confidence=mean,duration_seconds=time.perf_counter()-started,
                warnings=[] if mean is not None or not blocks else ["Tesseract returned text without confidence values"])
            if self.cache:self.cache.put(key,result);result=result.model_copy(update={"cache_status":"miss"})
            return result
        except subprocess.TimeoutExpired as exc:
            return OCRResult(**base,status="failed",errors=[f"OCR timed out after {self.config.timeout_seconds}s"],duration_seconds=time.perf_counter()-started)
        except Exception as exc:
            return OCRResult(**base,status="failed",errors=[f"{type(exc).__name__}: {exc}"],duration_seconds=time.perf_counter()-started)

