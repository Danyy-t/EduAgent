import hashlib
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import httpx
from PIL import Image, ImageDraw

from eduagent.ai_models import ArtifactRef, MaterialEnvelope, SourceRef
from eduagent.asr import FasterWhisperASR, pyav_compatibility
from eduagent.config import ASRConfig, OCRConfig, load_config
from eduagent.enrichment import MultimodalEnrichmentEngine, merge_audio_subtitle_timeline, merge_overlapping_transcripts
from eduagent.multimodal_models import ASRResult, ASRSegment, ASRWord, OCRResult
from eduagent.ocr import TesseractOCR
from eduagent.providers.ollama import OllamaProvider


def make_image(path:Path):
    image=Image.new("RGB",(480,260),"white");draw=ImageDraw.Draw(image)
    draw.rectangle((30,30,450,230),outline="black",width=3)
    draw.text((50,60),"linear model",fill="black")
    image.save(path)


def make_envelope(path:Path,*,artifact_type="image",start=0.0,end=None):
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    source=SourceRef(source_id="source-1",uri="local://lesson",sha256="f"*64,size_bytes=12,filename="lesson")
    artifact=ArtifactRef(artifact_id="artifact-1",artifact_type=artifact_type,source_id="source-1",
        root_id="source-1",parent_id="source-1",path=str(path),sha256=digest,size_bytes=path.stat().st_size,
        start_time_seconds=start,end_time_seconds=end,provenance={"page":2,"slide":None,"source_path":"lesson.pdf"})
    return MaterialEnvelope(material_id="material-1",title="Test lesson",grouping_mode="file",
        source_ids=["source-1"],source_files=[source],text="Existing extracted prose.",
        blocks=[{"type":"page_text","page":2,"text":"Existing page text."}],
        artifacts=[artifact],images=[artifact] if artifact_type!="video_frame" else [],
        video_frames=[artifact] if artifact_type=="video_frame" else [],requires_analysis=[artifact.artifact_id],
        processing_status="success")


def test_real_local_multimodal_config_is_strict_and_typed():
    cfg=load_config("configs/local.yaml")
    assert cfg.multimodal.ocr.enabled and cfg.multimodal.ocr.languages==["rus","eng"]
    assert cfg.multimodal.ocr.executable is None
    assert cfg.multimodal.ocr.tessdata_dir is None
    assert cfg.multimodal.asr.device=="cpu" and cfg.multimodal.asr.compute_type=="int8"
    assert cfg.multimodal.asr.enabled is True
    assert cfg.multimodal.asr.model_path.name=="faster-whisper-base"
    assert cfg.multimodal.asr.language=="ru"
    assert cfg.multimodal.vision.model=="qwen3.5:4b"
    assert cfg.multimodal.vision.enabled
    assert cfg.source.grouping_mode=="file"
    assert cfg.source.locations==["../demo/input"]
    assert cfg.app.results_dir.name=="multimodal_acceptance"
    bad=cfg.model_dump(mode="python");bad["multimodal"]["asr"]["unexpected"]=True
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):type(cfg).model_validate(bad)


def test_tesseract_unavailable_is_explicit_and_nonfatal(tmp_path):
    image=tmp_path/"page.png";make_image(image)
    ocr=TesseractOCR(OCRConfig(enabled=True,executable=tmp_path/"missing-tesseract.exe"))
    probe=ocr.probe();assert probe["available"] is False
    result=ocr.recognize(image,material_id="m",source_id="s",artifact_id="a",root_id="s")
    assert result.status=="unavailable" and "not found" in result.errors[0]
    assert result.provenance["root_id"]=="s"


def test_ocr_extracts_blocks_confidence_cache_and_rebinds_origin(tmp_path,monkeypatch):
    image=tmp_path/"text.png";make_image(image);calls=[]
    tsv=("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
         "5\t1\t1\t1\t1\t1\t60\t90\t130\t30\t94.5\tПривет\n")
    def fake_run(command,**kwargs):
        calls.append(command)
        if "--version" in command:return SimpleNamespace(returncode=0,stdout=b"tesseract 5.4.0\n",stderr=b"")
        if "--list-langs" in command:return SimpleNamespace(returncode=0,stdout=b"List of available languages (2):\neng\nrus\n",stderr=b"")
        assert kwargs["input"].startswith(b"\x89PNG") and "tsv" in command
        return SimpleNamespace(returncode=0,stdout=tsv.encode(),stderr=b"")
    monkeypatch.setattr("eduagent.ocr.subprocess.run",fake_run)
    from eduagent.multimodal_cache import OperationCache
    executable=tmp_path/"tesseract.exe";executable.write_bytes(b"mock executable")
    adapter=TesseractOCR(OCRConfig(enabled=True,executable=executable,languages=["rus","eng"],scale=2),cache=OperationCache(tmp_path/"cache"))
    first=adapter.recognize(image,material_id="m",source_id="s1",artifact_id="a1",root_id="root1")
    second=adapter.recognize(image,material_id="m",source_id="s2",artifact_id="a2",root_id="root2")
    assert first.status=="success" and first.text=="Привет"
    assert first.blocks[0].confidence==94.5 and first.blocks[0].left==30
    assert second.cache_status=="hit" and second.source_id=="s2" and second.provenance["root_id"]=="root2"
    assert len(calls)==3


def test_asr_missing_model_is_reported_without_download(tmp_path):
    cfg=ASRConfig(enabled=True,model_path=tmp_path/"not-installed",model_id="base")
    adapter=FasterWhisperASR(cfg)
    assert adapter.probe()["status"]=="model_missing"
    audio=tmp_path/"audio.wav";audio.write_bytes(b"not a real recording")
    result=adapter.transcribe(audio,material_id="m",source_id="s",artifact_id="a")
    assert result.status=="unavailable" and "missing" in result.errors[0].lower()


def test_asr_incomplete_local_model_is_reported(tmp_path):
    model_dir=tmp_path/"incomplete-model";model_dir.mkdir()
    (model_dir/"config.json").write_text("{}",encoding="utf-8")
    adapter=FasterWhisperASR(ASRConfig(enabled=True,model_path=model_dir))
    assert adapter.probe()["status"]=="model_incomplete"
    assert "model.bin" in adapter.probe()["error"]
    (model_dir/"model.bin").write_bytes(b"placeholder")
    assert adapter.probe()["status"]=="model_incomplete"
    assert "tokenizer.json" in adapter.probe()["error"]


def test_asr_doctor_rejects_pyav_19_before_model_load(tmp_path,monkeypatch):
    model_dir=tmp_path/"whisper-base";model_dir.mkdir()
    for name in ("config.json","model.bin","tokenizer.json"):(model_dir/name).write_bytes(b"local")
    fake=types.ModuleType("faster_whisper");fake.__version__="1.2.1"
    monkeypatch.setitem(sys.modules,"faster_whisper",fake)
    monkeypatch.setattr("eduagent.asr.importlib.metadata.version",lambda name:"19.0.2")
    probe=FasterWhisperASR(ASRConfig(enabled=True,model_path=model_dir)).probe()
    assert probe["available"] is False and probe["status"]=="incompatible_dependency"
    assert probe["av_version"]=="19.0.2" and "metadata_errors" in probe["error"]
    assert pyav_compatibility("18.1.1")== (True,None)
    assert pyav_compatibility("19.0.2")[0] is False


def test_asr_fake_local_model_timestamps_cache_and_no_speech(tmp_path,monkeypatch):
    model_dir=tmp_path/"whisper-base";model_dir.mkdir();(model_dir/"config.json").write_text('{"model":"test"}',encoding="utf-8")
    (model_dir/"model.bin").write_bytes(b"small test weights placeholder")
    (model_dir/"tokenizer.json").write_text("{}",encoding="utf-8")
    audio=tmp_path/"clip.wav";audio.write_bytes(b"wav bytes")
    class FakeWhisper:
        calls=0
        def __init__(self,*args,**kwargs):pass
        def transcribe(self,*args,**kwargs):
            FakeWhisper.calls+=1
            words=[SimpleNamespace(word=" Привет",start=.1,end=.4,probability=.98),SimpleNamespace(word=" мир",start=.45,end=.8,probability=.97)]
            seg=SimpleNamespace(text=" Привет мир",start=.1,end=.8,words=words,avg_logprob=-.1,no_speech_prob=.01)
            return iter([seg]),SimpleNamespace(language="ru",language_probability=.99,duration=2.0)
    fake=types.ModuleType("faster_whisper");fake.__version__="test-version";fake.WhisperModel=FakeWhisper
    monkeypatch.setitem(sys.modules,"faster_whisper",fake)
    av_version={"value":"18.1.1"}
    monkeypatch.setattr("eduagent.asr.importlib.metadata.version",lambda name:av_version["value"])
    from eduagent.multimodal_cache import OperationCache
    adapter=FasterWhisperASR(ASRConfig(enabled=True,model_path=model_dir,model_id="local-base",isolate_process=False),cache=OperationCache(tmp_path/"asr-cache"))
    args=dict(material_id="m",source_id="s",artifact_id="a",root_id="root",source_start_seconds=4,source_end_seconds=6)
    first=adapter.transcribe(audio,**args);second=adapter.transcribe(audio,**(args|{"source_id":"s2","artifact_id":"a2"}))
    assert first.status=="success" and first.text=="Привет мир"
    assert first.segments[0].words[0].start_seconds==4.1 and first.segments[0].words[-1].end_seconds==4.8
    assert first.audio_duration_seconds==2.0
    assert second.cache_status=="hit" and second.source_id=="s2" and FakeWhisper.calls==1
    av_version["value"]="17.0.0"
    third=adapter.transcribe(audio,**args)
    assert third.cache_status=="miss" and FakeWhisper.calls==2


def test_overlap_merge_uses_word_times_and_keeps_real_repetition():
    def result(aid,start,words):
        tokens=[ASRWord(text=text,start_seconds=a,end_seconds=b) for text,a,b in words]
        seg=ASRSegment(text=" ".join(w.text for w in tokens),start_seconds=tokens[0].start_seconds,
            end_seconds=tokens[-1].end_seconds,words=tokens)
        return ASRResult(operation_id=aid,material_id="m",source_id="s",artifact_id=aid,status="success",
            segments=[seg],source_start_seconds=start,model_id="local")
    a=result("a",0,[("привет",1,1.3),("мир",1.4,1.8)])
    b=result("b",1,[("мир",1.4,1.8),("мир",2.1,2.4),("снова",2.5,2.8)])
    merged=merge_overlapping_transcripts([a,b])
    assert merged["text"]=="привет мир мир снова"
    assert len(merged["overlap_duplicates_removed"])==1


def test_subtitles_merge_without_losing_subtitle_provenance():
    asr=ASRResult(operation_id="o",material_id="m",source_id="audio",artifact_id="aud",status="success",
        segments=[ASRSegment(text="Привет мир",start_seconds=1,end_seconds=2)],source_start_seconds=0)
    cues=[{"start_seconds":1.2,"end_seconds":1.8,"text":"Привет, мир!","source_id":"video",
        "artifact_id":"sub","provenance":{"stream":2}}]
    timeline=merge_audio_subtitle_timeline([asr],cues)
    assert len(timeline)==1 and len(timeline[0]["provenance_refs"])==2


def test_vision_enrichment_cache_and_provenance(tmp_path):
    image=tmp_path/"diagram.png";make_image(image);env=make_envelope(image)
    chat_calls=[]
    result_json=json.dumps({"image_type":"diagram","description":"Схема линейной модели.",
        "visible_text":["linear model"],"educational_information":"Показана связь входных признаков и результата.",
        "key_concepts":["признак","модель"],"limitations":[]},ensure_ascii=False)
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"qwen3.5:4b","digest":"fixture-digest"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion","vision"]})
        chat_calls.append(request)
        return httpx.Response(200,json={"done":True,"done_reason":"stop",
            "eval_count":20,"eval_duration":1_000_000_000,"message":{"content":result_json}})
    cfg=load_config("configs/local.yaml")
    mm=cfg.multimodal.model_copy(update={"cache_dir":tmp_path/"mm-cache","ocr":cfg.multimodal.ocr.model_copy(update={"enabled":False}),
        "asr":cfg.multimodal.asr.model_copy(update={"enabled":False}),
        "vision":cfg.multimodal.vision.model_copy(update={"enabled":True,"max_frames_per_video":4})})
    ai=cfg.ai.model_copy(update={"cache_dir":tmp_path/"ai-cache"})
    cfg=cfg.model_copy(update={"multimodal":mm,"ai":ai})
    provider=OllamaProvider(transport=httpx.MockTransport(handler))
    engine=MultimodalEnrichmentEngine(cfg,provider=provider)
    first=engine.enrich(env,output_dir=tmp_path/"out")
    second=engine.enrich(env,output_dir=tmp_path/"out")
    assert first.processing_status=="partial" and first.original_text==env.text
    assert first.ocr_results[0].status=="skipped"
    assert first.vision_results[0].structural_validation_status=="passed"
    assert first.vision_results[0].model_digest=="fixture-digest"
    assert first.vision_results[0].provenance["root_id"]=="source-1"
    assert second.vision_results[0].cache_status=="hit" and len(chat_calls)==1
    assert json.loads(next((tmp_path/"out").glob("*.json")).read_text(encoding="utf-8"))["material_id"]==env.material_id


def test_exact_duplicate_media_is_processed_once_and_keeps_alias_provenance(tmp_path):
    image=tmp_path/"diagram.png";make_image(image)
    alias_path=tmp_path/"diagram-normalized.png";alias_path.write_bytes(image.read_bytes())
    env=make_envelope(image)
    canonical=env.artifacts[0]
    alias=canonical.model_copy(update={"artifact_id":"artifact-alias","artifact_type":"normalized_image",
        "parent_id":canonical.artifact_id,"path":str(alias_path),
        "provenance":canonical.provenance|{"derived_from_artifact_id":canonical.artifact_id}})
    env=env.model_copy(update={"artifacts":[canonical,alias],"images":[canonical,alias],
        "requires_analysis":[canonical.artifact_id,alias.artifact_id]})
    vision_calls=[]
    response=json.dumps({"image_type":"diagram","description":"Схема линейной модели.",
        "visible_text":["linear model"],"educational_information":"Показана модель.",
        "key_concepts":["модель"],"limitations":[]},ensure_ascii=False)
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"qwen3.5:4b","digest":"fixture"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion","vision"]})
        vision_calls.append(request)
        return httpx.Response(200,json={"done":True,"done_reason":"stop",
            "message":{"content":response}})
    class CountingOCR:
        calls=[]
        def recognize(self,path,*,material_id,source_id,artifact_id,root_id=None,parent_id=None,
                      provenance=None,force=False,deadline=None):
            self.calls.append(artifact_id)
            return OCRResult(operation_id="ocr",material_id=material_id,source_id=source_id,
                artifact_id=artifact_id,root_id=root_id,parent_id=parent_id,status="success",
                text="linear model",provenance=provenance or {})
    ocr=CountingOCR()
    cfg=load_config("configs/local.yaml")
    mm=cfg.multimodal.model_copy(update={"cache_dir":tmp_path/"mm-cache",
        "ocr":cfg.multimodal.ocr.model_copy(update={"enabled":True}),
        "asr":cfg.multimodal.asr.model_copy(update={"enabled":False}),
        "vision":cfg.multimodal.vision.model_copy(update={"enabled":True})})
    ai=cfg.ai.model_copy(update={"cache_dir":tmp_path/"ai-cache"})
    engine=MultimodalEnrichmentEngine(cfg.model_copy(update={"multimodal":mm,"ai":ai}),
        provider=OllamaProvider(transport=httpx.MockTransport(handler)),ocr=ocr)
    result=engine.enrich(env,output_dir=tmp_path/"out")
    assert result.processing_status=="success"
    assert ocr.calls==[canonical.artifact_id]
    assert len(vision_calls)==1
    assert result.artifact_coverage["ocr_attempted"]==1
    assert result.artifact_coverage["vision_attempted"]==1
    assert result.artifact_coverage["vision_skipped_duplicate"]==1
    alias_ocr=next(item for item in result.ocr_results if item.artifact_id==alias.artifact_id)
    alias_vision=next(item for item in result.vision_results if item.artifact_id==alias.artifact_id)
    assert alias_ocr.status==alias_vision.status=="skipped"
    assert alias_ocr.provenance["duplicate_of_artifact_id"]==canonical.artifact_id
    assert alias_vision.provenance["duplicate_of_artifact_id"]==canonical.artifact_id
    assert sum(item["kind"]=="vision_description" for item in result.merged_content)==1


def test_partial_enrichment_on_missing_artifact_keeps_original(tmp_path):
    path=tmp_path/"broken.png";path.write_bytes(b"invalid")
    env=make_envelope(path)
    cfg=load_config("configs/local.yaml")
    mm=cfg.multimodal.model_copy(update={"cache_dir":tmp_path/"cache",
        "ocr":cfg.multimodal.ocr.model_copy(update={"enabled":False}),
        "asr":cfg.multimodal.asr.model_copy(update={"enabled":False}),
        "vision":cfg.multimodal.vision.model_copy(update={"enabled":False})})
    result=MultimodalEnrichmentEngine(cfg.model_copy(update={"multimodal":mm})).enrich(env,output_dir=tmp_path/"out")
    assert result.processing_status=="partial" and result.original_text==env.text
    assert result.vision_results[0].status=="skipped"


def test_exhausted_budget_skips_vision_and_preserves_input(tmp_path,monkeypatch):
    image=tmp_path/"diagram.png";make_image(image);env=make_envelope(image)
    cfg=load_config("configs/local.yaml")
    mm=cfg.multimodal.model_copy(update={"cache_dir":tmp_path/"cache",
        "ocr":cfg.multimodal.ocr.model_copy(update={"enabled":False}),
        "asr":cfg.multimodal.asr.model_copy(update={"enabled":False})})
    times=iter([10.0,12.0,12.0])
    monkeypatch.setattr("eduagent.enrichment.time.monotonic",lambda:next(times))
    result=MultimodalEnrichmentEngine(cfg.model_copy(update={"multimodal":mm}),provider=object()).enrich(
        env,output_dir=tmp_path/"out",budget_seconds=1)
    assert result.processing_status=="partial" and result.original_text==env.text
    assert result.vision_results[0].status=="skipped"
    assert "deadline" in result.vision_results[0].warnings[0]

