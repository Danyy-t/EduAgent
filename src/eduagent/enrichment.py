"""Local OCR/ASR/Vision orchestration over existing MaterialEnvelope artifacts."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .ai_engine import AIOperationCache, analyze_image_operation, make_provider
from .ai_models import MaterialEnvelope
from .asr import FasterWhisperASR
from .config import EduAgentConfig
from .multimodal_cache import OperationCache
from .multimodal_models import ASRResult, EnrichedMaterial, OCRResult, VisionResult
from .ocr import TesseractOCR
from .prompts import prompt_path

VISION_PROMPT_VERSION="v2/educational-vision"
VISION_SCHEMA_VERSION="educational-vision-v1"


class EducationalImageAnalysis(BaseModel):
    model_config=ConfigDict(extra="forbid")
    image_type:Literal["illustration","photo","graph","chart","diagram","table","formula","screenshot","scan","video_frame","other","unreadable"]
    description:str
    visible_text:list[str]
    educational_information:str
    key_concepts:list[str]
    limitations:list[str]


def _norm_word(text:str)->str:
    return re.sub(r"[^\w]+","",text,flags=re.UNICODE).casefold()


def merge_overlapping_transcripts(results:list[ASRResult])->dict:
    """Merge only identical word tokens whose word-level timestamps actually overlap."""
    words=[];duplicates=[]
    for result in sorted(results,key=lambda item:item.source_start_seconds):
        for segment in result.segments:
            if segment.words:
                candidates=[word.model_dump(mode="json")|{"source_id":result.source_id,
                    "artifact_id":result.artifact_id} for word in segment.words]
            else:
                candidates=[{"text":token,"start_seconds":segment.start_seconds,
                    "end_seconds":segment.end_seconds,"probability":None,
                    "source_id":result.source_id,"artifact_id":result.artifact_id}
                    for token in segment.text.split()]
            for candidate in candidates:
                normalized=_norm_word(candidate["text"])
                duplicate=next((prior for prior in reversed(words[-100:])
                    if normalized and _norm_word(prior["text"])==normalized
                    and max(prior["start_seconds"],candidate["start_seconds"])<
                        min(prior["end_seconds"],candidate["end_seconds"])),None)
                if duplicate:
                    duplicates.append({"text":candidate["text"],"kept_source_id":duplicate["source_id"],
                        "duplicate_source_id":candidate["source_id"],"overlap_seconds":
                        max(0,min(duplicate["end_seconds"],candidate["end_seconds"])-
                              max(duplicate["start_seconds"],candidate["start_seconds"]))})
                    continue
                words.append(candidate)
    words.sort(key=lambda word:(word["start_seconds"],word["end_seconds"]))
    return {"text":" ".join(word["text"].strip() for word in words).strip(),
            "words":words,"overlap_duplicates_removed":duplicates}


def _read_subtitle_cues(path:Path,artifact)->list[dict]:
    text=path.read_text(encoding="utf-8-sig",errors="replace")
    timestamp=re.compile(r"(?P<a>\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(?P<b>\d{2}:\d{2}:\d{2}[,.]\d{3})")
    def seconds(value):
        h,m,rest=value.replace(",",".").split(":");return int(h)*3600+int(m)*60+float(rest)
    cues=[]
    for block in re.split(r"\r?\n\s*\r?\n",text):
        lines=block.splitlines();match=next((timestamp.search(line) for line in lines if timestamp.search(line)),None)
        if not match:continue
        index=lines.index(match.group(0)) if match.group(0) in lines else next(i for i,line in enumerate(lines) if timestamp.search(line))
        value=" ".join(line.strip() for line in lines[index+1:] if line.strip() and not line.strip().isdigit())
        if value:cues.append({"start_seconds":seconds(match.group("a")),"end_seconds":seconds(match.group("b")),
            "text":value,"source_id":artifact.source_id,"artifact_id":artifact.artifact_id,
            "provenance":dict(artifact.provenance)|{"path":str(path)}})
    return cues


def merge_audio_subtitle_timeline(results:list[ASRResult],subtitle_cues:list[dict])->list[dict]:
    events=[]
    for result in results:
        for segment in result.segments:
            events.append({"kind":"speech","start_seconds":segment.start_seconds,
                "end_seconds":segment.end_seconds,"text":segment.text,
                "provenance_refs":[{"source_id":result.source_id,"artifact_id":result.artifact_id,
                                     "provenance":result.provenance}]})
    for cue in subtitle_cues:
        normalized=_norm_word(cue["text"])
        match=next((event for event in events if event["kind"]=="speech" and
            max(event["start_seconds"],cue["start_seconds"])<min(event["end_seconds"],cue["end_seconds"])
            and _norm_word(event["text"])==normalized),None)
        ref={key:cue[key] for key in ("source_id","artifact_id","provenance")}
        if match:
            match["provenance_refs"].append(ref)
        else:
            events.append({"kind":"subtitle","start_seconds":cue["start_seconds"],
                "end_seconds":cue["end_seconds"],"text":cue["text"],"provenance_refs":[ref]})
    return sorted(events,key=lambda event:(event["start_seconds"],event["end_seconds"],event["kind"]))


def _average_hash(path:Path,max_pixels:int=40_000_000)->int:
    from PIL import Image,ImageOps
    with Image.open(path) as image:
        if image.width*image.height>max_pixels:raise ValueError("image exceeds configured pixel limit")
        image=ImageOps.exif_transpose(image).convert("L").resize((8,8))
        values=list(image.getdata());mean=sum(values)/len(values)
        result=0
        for value in values:result=(result<<1)|(value>=mean)
        return result


def _hamming(left:int,right:int)->int:return (left^right).bit_count()


def _file_sha256(path:Path)->str:
    digest=hashlib.sha256()
    with path.open("rb") as stream:
        while chunk:=stream.read(1024*1024):digest.update(chunk)
    return digest.hexdigest()


def _physical_visual_duplicates(artifacts):
    """Map exact-content aliases to one canonical artifact without dropping their links."""
    canonical_by_digest={}
    aliases={}
    for artifact in artifacts:
        path=Path(artifact.path)
        try:
            if not path.is_file():
                continue
            digest=_file_sha256(path)
        except OSError:
            continue
        canonical=canonical_by_digest.setdefault(digest,artifact)
        if canonical.artifact_id!=artifact.artifact_id:
            aliases[artifact.artifact_id]=(canonical,digest)
    return aliases


class MultimodalEnrichmentEngine:
    def __init__(self,config:EduAgentConfig,*,provider=None,ocr=None,asr=None):
        self.config=config
        mm=config.multimodal
        self.cache=OperationCache(mm.cache_dir) if mm.cache_enabled else None
        self.ai_cache=AIOperationCache(config.ai.cache_dir) if config.ai.cache_enabled else None
        self.provider=provider
        self.ocr=ocr or TesseractOCR(mm.ocr,cache=OperationCache(mm.cache_dir/"ocr") if mm.cache_enabled else None)
        self.asr=asr or FasterWhisperASR(mm.asr,cache=OperationCache(mm.cache_dir/"asr") if mm.cache_enabled else None)
        self._vision_prompt=prompt_path("v2","educational_vision.txt").read_text(encoding="utf-8")

    def _provider(self):
        if self.provider is None:self.provider=make_provider(self.config.ai)
        return self.provider

    @staticmethod
    def _record_path(output_dir:Path,material_id:str)->Path:
        safe=re.sub(r"[^A-Za-z0-9._-]+","_",material_id)[:80] or hashlib.sha256(material_id.encode()).hexdigest()[:20]
        return output_dir/f"{safe}.json"

    @staticmethod
    def _text_for_page(envelope:MaterialEnvelope,page:int)->str:
        return " ".join(str(block.get("text","")) for block in envelope.blocks
                        if block.get("page")==page and block.get("type")=="page_text")

    def enrich(self,envelope:MaterialEnvelope,*,output_dir:Path,force:bool=False,
               budget_seconds:int|None=None)->EnrichedMaterial:
        started=time.monotonic();budget=min(budget_seconds or self.config.multimodal.overall_budget_seconds,
                                             self.config.multimodal.overall_budget_seconds)
        deadline=started+budget;warnings=list(envelope.warnings);errors=[]
        ocr_results:list[OCRResult]=[];asr_results:list[ASRResult]=[];vision_results:list[VisionResult]=[]
        artifacts=list(envelope.artifacts)
        visual=[a for a in artifacts if a.artifact_type in {"image","embedded_image","image_page","page_render","normalized_image","video_frame"}]
        visual_aliases=_physical_visual_duplicates(visual)
        audio=[a for a in artifacts if a.artifact_type in {"audio_segment","audio"}]
        subtitles=[{"source_id":a.source_id,"artifact_id":a.artifact_id,"path":a.path,
                    "start_time_seconds":a.start_time_seconds,"end_time_seconds":a.end_time_seconds,
                    "provenance":a.provenance,
                    "cues":_read_subtitle_cues(Path(a.path),a) if Path(a.path).is_file() else []}
                   for a in envelope.subtitles]
        coverage={"artifacts_total":len(artifacts),"visual_total":len(visual),"audio_total":len(audio),
                  "ocr_attempted":0,"asr_attempted":0,"vision_attempted":0,
                  "vision_skipped_frame_limit":0,"vision_skipped_duplicate":0,
                  "vision_skipped_budget":0,"cache_hits":0,"cache_misses":0}

        def artifact_provenance(artifact):
            return dict(artifact.provenance)|{"path":artifact.path,"sha256":artifact.sha256,
                "size_bytes":artifact.size_bytes,"artifact_type":artifact.artifact_type,
                "source_id":artifact.source_id,"parent_id":artifact.parent_id,"root_id":artifact.root_id,
                "start_time_seconds":artifact.start_time_seconds,
                "end_time_seconds":artifact.end_time_seconds}

        # OCR only raster artifacts. Scanned/vector page renders are OCR'd; a page with
        # an existing text layer is skipped as a page image, while embedded pictures remain eligible.
        for artifact in visual:
            alias=visual_aliases.get(artifact.artifact_id)
            if alias:
                canonical,digest=alias
                reason=f"exact duplicate physical media; canonical artifact {canonical.artifact_id}"
                ocr_results.append(OCRResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
                    source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                    parent_id=artifact.parent_id,status="skipped",warnings=[reason],
                    provenance=artifact_provenance(artifact)|{"duplicate_of_artifact_id":canonical.artifact_id,
                        "duplicate_of_source_id":canonical.source_id,"physical_content_sha256":digest}))
                continue
            if not self.config.multimodal.ocr.enabled:
                ocr_results.append(OCRResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
                    source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                    parent_id=artifact.parent_id,status="skipped",warnings=["OCR is disabled in configuration"],
                    provenance=artifact_provenance(artifact)))
                continue
            if artifact.artifact_type=="page_render":
                page=artifact.provenance.get("page")
                if isinstance(page,int) and len(self._text_for_page(envelope,page).strip())>=self.config.extraction.min_page_text_chars:
                    ocr_results.append(OCRResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
                        source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                        parent_id=artifact.parent_id,status="skipped",warnings=["page has an adequate extracted text layer"],
                        provenance=artifact_provenance(artifact)))
                    continue
            if time.monotonic()>=deadline:
                ocr_results.append(OCRResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
                    source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                    parent_id=artifact.parent_id,status="skipped",warnings=["overall multimodal deadline exhausted"],
                    provenance=artifact_provenance(artifact)))
                continue
            coverage["ocr_attempted"]+=1
            record=self.ocr.recognize(Path(artifact.path),material_id=envelope.material_id,
                source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                parent_id=artifact.parent_id,provenance=artifact_provenance(artifact),force=force,deadline=deadline)
            ocr_results.append(record)
            if record.cache_status=="hit":coverage["cache_hits"]+=1
            elif record.cache_status=="miss":coverage["cache_misses"]+=1

        for artifact in audio:
            if not self.config.multimodal.asr.enabled:
                asr_results.append(ASRResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
                    source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                    parent_id=artifact.parent_id,status="skipped",source_start_seconds=artifact.start_time_seconds or 0,
                    source_end_seconds=artifact.end_time_seconds,warnings=["ASR is disabled in configuration"],
                    provenance=artifact_provenance(artifact)))
                continue
            if time.monotonic()>=deadline:
                asr_results.append(ASRResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
                    source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                    parent_id=artifact.parent_id,status="skipped",source_start_seconds=artifact.start_time_seconds or 0,
                    source_end_seconds=artifact.end_time_seconds,warnings=["overall multimodal deadline exhausted"],
                    provenance=artifact_provenance(artifact)))
                continue
            coverage["asr_attempted"]+=1
            record=self.asr.transcribe(Path(artifact.path),material_id=envelope.material_id,
                source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                parent_id=artifact.parent_id,source_start_seconds=artifact.start_time_seconds or 0,
                source_end_seconds=artifact.end_time_seconds,provenance=artifact_provenance(artifact),force=force,deadline=deadline)
            asr_results.append(record)
            if record.cache_status=="hit":coverage["cache_hits"]+=1
            elif record.cache_status=="miss":coverage["cache_misses"]+=1

        selected=[];video_seen:dict[str,list[dict]]={};video_counts:dict[str,int]={}
        frame_limit=self.config.multimodal.vision.max_frames_per_video
        for artifact in sorted(visual,key=lambda a:(a.artifact_type=="video_frame",a.provenance.get("timestamp_seconds",a.start_time_seconds or 0))):
            if artifact.artifact_type=="video_frame":
                group=artifact.parent_id or artifact.source_id
                video_counts[group]=video_counts.get(group,0)+1
        frame_indexes:dict[str,set[int]]={}
        for group,count in video_counts.items():
            indexes=set()
            if frame_limit:
                for i in range(min(frame_limit,count)):
                    indexes.add(round(i*(count-1)/max(1,min(frame_limit,count)-1)))
            frame_indexes[group]=indexes
        vision_budget=self.config.multimodal.vision.max_artifacts_per_material
        vision_processed_count=0;vision_unavailable_error=None
        ordered_visual=sorted(visual,key=lambda a:(a.artifact_type=="video_frame",
                a.provenance.get("timestamp_seconds",a.start_time_seconds or 0)))
        frame_position={};frame_counters={}
        for artifact in ordered_visual:
            if artifact.artifact_type=="video_frame":
                group=artifact.parent_id or artifact.source_id
                frame_position[id(artifact)]=frame_counters.get(group,0)
                frame_counters[group]=frame_counters.get(group,0)+1
        for index,artifact in enumerate(ordered_visual):
            group=artifact.parent_id or artifact.source_id
            if artifact.artifact_type=="video_frame":
                frame_index=frame_position[id(artifact)]
                if frame_index not in frame_indexes.get(group,set()):
                    vision_results.append(self._skipped_vision(envelope,artifact,"per-video frame limit"));coverage["vision_skipped_frame_limit"]+=1;continue
            alias=visual_aliases.get(artifact.artifact_id)
            if alias:
                canonical,digest=alias
                reason=f"exact duplicate physical media; canonical artifact {canonical.artifact_id}"
                vision_results.append(self._skipped_vision(envelope,artifact,reason,
                    duplicate_of=canonical,content_sha256=digest))
                coverage["vision_skipped_duplicate"]+=1
                continue
            if not self.config.multimodal.vision.enabled:
                vision_results.append(self._skipped_vision(envelope,artifact,"Vision is disabled in configuration"));continue
            if vision_processed_count>=vision_budget:
                vision_results.append(self._skipped_vision(envelope,artifact,"per-material visual artifact limit"));coverage["vision_skipped_budget"]+=1;continue
            if time.monotonic()>=deadline:
                vision_results.append(self._skipped_vision(envelope,artifact,"overall multimodal deadline exhausted"));coverage["vision_skipped_budget"]+=1;continue
            if vision_unavailable_error:
                vision_results.append(VisionResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
                    source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                    parent_id=artifact.parent_id,status="unavailable",errors=[vision_unavailable_error],
                    provenance=artifact_provenance(artifact)))
                continue
            vision_processed_count+=1
            try:
                image_path=Path(artifact.path)
                if image_path.stat().st_size>self.config.multimodal.vision.max_bytes:
                    vision_results.append(self._failed_vision(envelope,artifact,"image artifact exceeds configured byte limit"));continue
                digest=_file_sha256(image_path)
                if artifact.sha256 and digest.lower()!=artifact.sha256.lower():
                    vision_results.append(self._failed_vision(envelope,artifact,"artifact SHA-256 mismatch"));continue
                ocr=next((result for result in ocr_results if result.artifact_id==artifact.artifact_id and result.text),None)
                ocr_text=" ".join((ocr.text if ocr else "").casefold().split())
                if artifact.artifact_type=="video_frame":
                    frame_hash=_average_hash(Path(artifact.path),self.config.multimodal.vision.max_pixels);previous=video_seen.setdefault(group,[])
                    if ocr_text and any(item["ocr_text"]==ocr_text and
                        _hamming(frame_hash,item["hash"])<=self.config.multimodal.vision.near_duplicate_hash_distance
                        for item in previous):
                        vision_results.append(self._skipped_vision(envelope,artifact,"near-duplicate sampled video frame"));coverage["vision_skipped_duplicate"]+=1;continue
                    previous.append({"hash":frame_hash,"ocr_text":ocr_text})
                ocr_hint=f"\nOCR candidate text (verify visually; may contain recognition errors): {ocr.text}" if ocr else ""
                prompt=(self._vision_prompt+"\n\n"+("Это кадр видеоматериала. " if artifact.artifact_type=="video_frame" else "")+
                    ocr_hint+"\nУчитывай только содержимое изображения.")
                model=self.config.multimodal.vision.model or self.config.ai.model_roles.get("image_analysis") or self.config.ai.models.get("vision") or self.config.ai.models.get("default")
                operation=analyze_image_operation(self._provider(),Path(artifact.path),model=model,
                    schema=EducationalImageAnalysis,prompt=prompt,artifact_id=artifact.artifact_id,
                    source_id=artifact.source_id,system="Ты осторожный русскоязычный анализатор учебных изображений.",
                    cache=self.ai_cache,max_edge=self.config.multimodal.vision.max_edge,
                    max_bytes=self.config.multimodal.vision.max_bytes,max_pixels=self.config.multimodal.vision.max_pixels,
                    expected_sha256=artifact.sha256,force=force,prompt_version=VISION_PROMPT_VERSION,
                    schema_version=VISION_SCHEMA_VERSION,deadline=deadline)
                if operation.status=="unavailable":vision_unavailable_error="Local Vision provider is unavailable; remaining images were not sent"
                vision_results.append(VisionResult(operation_id=operation.operation_id,material_id=envelope.material_id,
                    source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
                    parent_id=artifact.parent_id,status=operation.status if operation.status in {"success","partial","unavailable","failed"} else "failed",
                    structural_validation_status=operation.structural_validation_status,
                    quality_status=operation.quality_status,
                    image_type=(operation.structured_result or {}).get("image_type","unknown"),
                    description=(operation.structured_result or {}).get("description",""),
                    visible_text=(operation.structured_result or {}).get("visible_text",[]),
                    educational_information=(operation.structured_result or {}).get("educational_information",""),
                    key_concepts=(operation.structured_result or {}).get("key_concepts",[]),
                    limitations=(operation.structured_result or {}).get("limitations",[]),
                    model=operation.model,model_digest=operation.model_digest,
                    duration_seconds=operation.duration_seconds,model_call_count=operation.model_call_count,usage=operation.usage,
                    raw_response=operation.raw_response,provenance=artifact_provenance(artifact)|operation.provenance,
                    warnings=operation.warnings,errors=operation.errors,cache_status=operation.cache_status))
                coverage["vision_attempted"]+=1
                if operation.cache_status=="hit":coverage["cache_hits"]+=1
                elif operation.cache_status=="miss":coverage["cache_misses"]+=1
            except Exception as exc:
                vision_unavailable_error=f"{type(exc).__name__}: {exc}"
                vision_results.append(self._failed_vision(envelope,artifact,vision_unavailable_error))

        merged_asr=merge_overlapping_transcripts(asr_results)
        subtitle_cues=[cue for subtitle in subtitles for cue in subtitle.get("cues",[])]
        speech_timeline=merge_audio_subtitle_timeline(asr_results,subtitle_cues)
        merged=[]
        for block in envelope.blocks:
            merged.append({"kind":"original_text","source_id":block.get("source_id"),
                "location":{key:block[key] for key in ("page","slide","sheet","row","column") if key in block},
                "text":block.get("text","")})
        for result in ocr_results:
            if result.text:merged.append({"kind":"ocr_text","source_id":result.source_id,
                "artifact_id":result.artifact_id,"text":result.text,"status":result.status,
                "provenance":result.provenance})
        if merged_asr["text"]:
            merged.append({"kind":"transcript","text":merged_asr["text"],"words":merged_asr["words"],
                "overlap_duplicates_removed":merged_asr["overlap_duplicates_removed"]})
        if speech_timeline:merged.append({"kind":"speech_timeline","events":speech_timeline})
        for result in vision_results:
            if result.description:merged.append({"kind":"vision_description","source_id":result.source_id,
                "artifact_id":result.artifact_id,"text":result.description,"time_seconds":result.provenance.get("start_time_seconds"),
                "provenance":result.provenance})
        failures=[*errors,*[error for item in [*ocr_results,*asr_results,*vision_results] for error in item.errors]]
        statuses=[item.status for item in [*ocr_results,*asr_results,*vision_results]]
        warnings.extend(warning for item in [*ocr_results,*asr_results,*vision_results] for warning in item.warnings)
        needs_attention=[item for item in [*ocr_results,*asr_results,*vision_results]
            if item.status in {"skipped","unavailable","timeout","failed","low_quality","low_confidence"}
            and not item.provenance.get("duplicate_of_artifact_id")]
        skipped=bool(needs_attention)
        processing_status="partial" if skipped or failures else "success"
        coverage.update({"ocr_status_counts":self._counts(ocr_results),"asr_status_counts":self._counts(asr_results),
            "vision_status_counts":self._counts(vision_results),"vision_skipped_budget":coverage["vision_skipped_budget"],
            "vision_model_calls":sum(item.model_call_count for item in vision_results),
            "transcript_overlap_duplicates_removed":len(merged_asr["overlap_duplicates_removed"])})
        enriched=EnrichedMaterial(material_id=envelope.material_id,title=envelope.title,source_ids=envelope.source_ids,
            original_envelope=envelope.model_dump(mode="json"),original_text=envelope.text,
            ocr_results=ocr_results,asr_results=asr_results,vision_results=vision_results,subtitles=subtitles,
            merged_content=merged,artifact_coverage=coverage,processing_status=processing_status,
            duration_seconds=time.monotonic()-started,warnings=warnings,errors=failures)
        output_dir=Path(output_dir);output_dir.mkdir(parents=True,exist_ok=True)
        destination=self._record_path(output_dir,envelope.material_id);temporary=destination.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w",encoding="utf-8",newline="\n") as stream:
                json.dump(enriched.model_dump(mode="json"),stream,ensure_ascii=False,indent=2);stream.flush()
            temporary.replace(destination)
        finally:temporary.unlink(missing_ok=True)
        return enriched

    @staticmethod
    def _counts(records)->dict[str,int]:
        result={}
        for item in records:result[item.status]=result.get(item.status,0)+1
        return result

    @staticmethod
    def _skipped_vision(envelope,artifact,reason,*,duplicate_of=None,content_sha256=None):
        provenance=dict(artifact.provenance)|{"path":artifact.path,"start_time_seconds":artifact.start_time_seconds,
            "end_time_seconds":artifact.end_time_seconds}
        if duplicate_of is not None:
            provenance.update({"duplicate_of_artifact_id":duplicate_of.artifact_id,
                "duplicate_of_source_id":duplicate_of.source_id,"physical_content_sha256":content_sha256})
        return VisionResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
            source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
            parent_id=artifact.parent_id,status="skipped",limitations=[reason],warnings=[reason],
            provenance=provenance)

    @staticmethod
    def _failed_vision(envelope,artifact,error):
        return VisionResult(operation_id=uuid.uuid4().hex,material_id=envelope.material_id,
            source_id=artifact.source_id,artifact_id=artifact.artifact_id,root_id=artifact.root_id,
            parent_id=artifact.parent_id,status="failed",errors=[error],
            provenance=dict(artifact.provenance)|{"path":artifact.path,"start_time_seconds":artifact.start_time_seconds,
            "end_time_seconds":artifact.end_time_seconds})


def load_material_envelopes(directory:Path,material_id:str|None=None)->list[MaterialEnvelope]:
    paths=sorted(Path(directory).glob("*.json"))
    envelopes=[]
    for path in paths:
        try:
            data=json.loads(path.read_text(encoding="utf-8"))
            envelope=MaterialEnvelope.model_validate(data)
            if material_id is None or envelope.material_id==material_id:envelopes.append(envelope)
        except Exception:
            # Invalid envelopes are skipped by the loader; CLI reports count and continues per file.
            continue
    return envelopes

