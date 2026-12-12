import base64
import hashlib
import json
from typing import Literal

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from eduagent.ai_engine import AIOperationCache, analyze_image_operation, make_provider, structured_operation, text_operation
from eduagent.config import AIConfig, load_config
from eduagent.providers.base import ProviderError
from eduagent.providers.ollama import OllamaProvider
from eduagent.providers.base import AIProvider, Capabilities


class Lesson(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str
    topic: str
    annotation: str
    key_concepts: list[str]
    difficulty: Literal["basic", "intermediate", "advanced"]

class CountingText(AIProvider):
    capabilities=Capabilities(generate_text=True)
    def __init__(self):self.calls=0
    def generate(self,prompt,*,model,system=None):self.calls+=1;return "Ответ по теме"


def test_real_local_yaml_is_valid_and_cloud_is_disabled():
    cfg = load_config("configs/local.yaml")
    assert cfg.ai.provider == "ollama" and cfg.ai.mode == "local"
    assert cfg.ai.think is False and cfg.ai.max_concurrency == 1
    assert all(r.provider == "ollama" for r in cfg.ai.routes.values())
    with pytest.raises(Exception):
        AIConfig(provider="openai", mode="local", base_url="http://127.0.0.1:11434")
    with pytest.raises(Exception, match="Cloud AI mode is disabled"):
        AIConfig(provider="openai", mode="cloud")
    with pytest.raises(Exception):
        AIConfig(provider="ollama", mode="local", base_url="https://example.com")
    with pytest.raises(Exception):
        AIConfig(provider="ollama", mode="local", base_url="http://8.8.8.8:11434")


def test_ollama_only_loopback_and_native_schema_payload():
    requests = []
    def handler(request):
        requests.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3.5:4b", "digest": "test-digest"}]})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "vision"]})
        body = json.loads(request.content)
        assert body["stream"] is False and body["think"] is False
        assert body["format"]["type"] == "object"
        return httpx.Response(200, json={"done": True, "done_reason": "stop", "message": {"content": '{"subject":"Математика","topic":"Линейная регрессия","annotation":"Метод прогнозирования","key_concepts":["коэффициент"],"difficulty":"basic"}'}, "eval_count": 14, "eval_duration": 1_000_000_000})
    p = OllamaProvider(transport=httpx.MockTransport(handler))
    result = structured_operation(p, "Текст о линейной регрессии", model="qwen3.5:4b", schema=Lesson,
                                  system="Return JSON", operation_type="lesson")
    assert result.status == "success"
    assert result.structured_result["topic"] == "Линейная регрессия"
    assert result.model_digest == "test-digest"
    assert result.usage["tokens_per_second"] == 14
    chat_request=next(request for request in requests if request.url.path=="/api/chat")
    assert chat_request.url.path == "/api/chat"


def test_structured_truncated_response_is_not_success():
    limits=[]
    def handler(request):
        if request.url.path == "/api/tags":return httpx.Response(200,json={"models":[{"name":"m","digest":"test-digest"}]})
        if request.url.path == "/api/show":return httpx.Response(200,json={"capabilities":["completion"]})
        limits.append(json.loads(request.content)["options"]["num_predict"])
        return httpx.Response(200, json={"done": True, "done_reason": "length", "message": {"content": "{}"}})
    provider = OllamaProvider(transport=httpx.MockTransport(handler))
    result = structured_operation(provider, "x", model="m", schema=Lesson, system="s", operation_type="x")
    assert result.status == "failed"
    assert "truncated" in result.errors[-1].lower()
    assert limits==[512,1024]


def test_local_provider_factory_uses_local_settings():
    cfg = load_config("configs/local.yaml")
    p = make_provider(cfg.ai)
    assert p.base_url == "http://127.0.0.1:11434"
    assert p.think is False and p.num_ctx == 4096


def test_vision_payload_and_ai_cache(tmp_path):
    from PIL import Image, ImageDraw
    image = tmp_path / "shape.png"
    im = Image.new("RGB", (320, 200), "white"); draw=ImageDraw.Draw(im)
    draw.ellipse((30, 30, 110, 110), fill="red");draw.rectangle((180, 45, 290, 130), fill="blue");im.save(image)
    expected = hashlib.sha256(image.read_bytes()).hexdigest()
    seen = []
    content = '{"description":"На белом фоне красный круг слева и синий прямоугольник справа.","red_circle":true,"blue_rectangle":true}'
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200,json={"models":[{"name":"qwen3.5:4b","digest":"test-digest"}]})
        if request.url.path == "/api/show":return httpx.Response(200,json={"capabilities":["completion","vision"]})
        payload=json.loads(request.content);seen.append(payload)
        assert payload["think"] is False and payload["stream"] is False
        decoded=base64.b64decode(payload["messages"][-1]["images"][0]);assert decoded.startswith(b"\xff\xd8")
        return httpx.Response(200,json={"done":True,"done_reason":"stop","message":{"content":content}})
    class Vision(BaseModel):
        model_config=ConfigDict(extra="forbid")
        description:str;red_circle:bool;blue_rectangle:bool
    p=OllamaProvider(transport=httpx.MockTransport(handler));cache=AIOperationCache(tmp_path/"cache")
    args=dict(model="qwen3.5:4b",schema=Vision,prompt="Опиши фигуры",system="Only JSON",expected_sha256=expected)
    a=analyze_image_operation(p,image,cache=cache,artifact_id="a-1",source_id="s-1",**args)
    b=analyze_image_operation(p,image,cache=cache,artifact_id="a-2",source_id="s-2",**args)
    assert a.status=="success" and a.structured_result["red_circle"] and a.structured_result["blue_rectangle"]
    assert a.model_digest=="test-digest"
    assert b.cache_status=="hit" and len(seen)==1
    assert p.request_counts["POST /api/chat"]==1
    assert b.artifact_ids==["a-2"] and b.source_ids==["s-2"]


def test_model_cloud_names_are_rejected():
    provider=OllamaProvider(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(ProviderError,match="Cloud"):
        provider.generate("x",model="qwen3.5:cloud")

def test_ollama_capability_mismatch_blocks_chat(tmp_path):
    chats=[]
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"m","digest":"d"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion"]})
        chats.append(request)
        return httpx.Response(200,json={"done":True,"message":{"content":"{}"}})
    provider=OllamaProvider(transport=httpx.MockTransport(handler))
    from PIL import Image
    path=tmp_path/"valid.png";Image.new("RGB",(8,8),"white").save(path)
    class VisionSchema(BaseModel): description:str
    result=analyze_image_operation(provider,path,model="m",schema=VisionSchema,prompt="p",
        artifact_id="a",source_id="s",system="s")
    assert result.status=="failed" and "vision" in result.errors[-1].lower()
    assert chats==[]

def test_ollama_doctor_endpoints_and_capabilities():
    paths=[]
    def handler(request):
        paths.append((request.method,request.url.path))
        if request.url.path=="/api/version":return httpx.Response(200,json={"version":"0.40.x"})
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"qwen3.5:4b","digest":"abc"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion","vision"]})
        return httpx.Response(404)
    p=OllamaProvider(transport=httpx.MockTransport(handler))
    assert p.version()["version"]=="0.40.x" and p.has_model("qwen3.5:4b")
    details=p.show("qwen3.5:4b")
    assert p.model_capabilities("qwen3.5:4b",details)==["completion","vision"]
    assert p.model_digest("qwen3.5:4b")=="abc"
    assert ("GET","/api/version") in paths and ("GET","/api/tags") in paths and ("POST","/api/show") in paths

def test_ollama_refuses_http_redirect():
    p=OllamaProvider(transport=httpx.MockTransport(lambda _r:httpx.Response(307,headers={"Location":"http://example.com"})))
    with pytest.raises(ProviderError,match="redirect"):
        p.version()

def test_ai_cache_key_changes_when_model_digest_changes(tmp_path):
    digest=["digest-a"];chat_calls=[]
    content='{"subject":"Математика","topic":"Линейная регрессия","annotation":"Метод","key_concepts":["признак"],"difficulty":"basic"}'
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"qwen3.5:4b","digest":digest[0]}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion"]})
        chat_calls.append(request)
        return httpx.Response(200,json={"done":True,"done_reason":"stop","message":{"content":content}})
    provider=OllamaProvider(transport=httpx.MockTransport(handler));cache=AIOperationCache(tmp_path/"cache")
    kwargs=dict(model="qwen3.5:4b",schema=Lesson,system="JSON",operation_type="analysis",cache=cache)
    first=structured_operation(provider,"same text",**kwargs)
    digest[0]="digest-b"
    second=structured_operation(provider,"same text",**kwargs)
    assert first.cache_status=="miss" and second.cache_status=="miss" and len(chat_calls)==2

def test_structured_force_and_quality_rejection_do_not_cache(tmp_path):
    calls=[]
    content='{"subject":"Линейная регрессия","topic":"Определение и назначение","annotation":"Метод прогнозирования","key_concepts":["признаки"],"difficulty":"basic"}'
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"m","digest":"digest-a"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion"]})
        calls.append(request)
        return httpx.Response(200,json={"done":True,"done_reason":"stop","message":{"content":content}})
    provider=OllamaProvider(transport=httpx.MockTransport(handler));cache=AIOperationCache(tmp_path/"cache")
    check=lambda value:{"subject_is_discipline":value.subject=="Машинное обучение","topic_is_regression":value.topic=="Линейная регрессия"}
    kwargs=dict(model="m",schema=Lesson,system="JSON",operation_type="quality",cache=cache,
                quality_validator=check,quality_version="subject-topic-reference-v1")
    rejected=structured_operation(provider,"text",**kwargs)
    repeated=structured_operation(provider,"text",**kwargs)
    assert rejected.status=="partial" and rejected.structural_validation_status=="passed"
    assert rejected.quality_status=="failed" and rejected.partial is True
    assert rejected.structured_result["subject"]=="Линейная регрессия"
    assert repeated.cache_status=="miss" and len(calls)==2
    passed=structured_operation(provider,"text",**(kwargs|{"force":True,"quality_validator":lambda _v:{"ok":True}}))
    forced=structured_operation(provider,"text",**(kwargs|{"force":True,"quality_validator":lambda _v:{"ok":True}}))
    assert passed.quality_status=="passed" and forced.cache_status=="miss" and len(calls)==4

def test_quality_cache_requires_versioned_validator(tmp_path):
    calls=[]
    response='{"subject":"x","topic":"y","annotation":"z","key_concepts":[],"difficulty":"basic"}'
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"m","digest":"d"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion"]})
        calls.append(request);return httpx.Response(200,json={"done":True,"done_reason":"stop","message":{"content":response}})
    provider=OllamaProvider(transport=httpx.MockTransport(handler));cache=AIOperationCache(tmp_path/"cache")
    kwargs=dict(model="m",schema=Lesson,system="s",operation_type="quality-uncached",cache=cache,
                quality_validator=lambda _value:{"ok":True})
    a=structured_operation(provider,"x",**kwargs);b=structured_operation(provider,"x",**kwargs)
    assert a.cache_status is None and b.cache_status is None and len(calls)==2
    assert any("quality_version_unavailable" in x for x in a.warnings)

def test_ollama_cache_bypassed_when_digest_unavailable(tmp_path):
    chats=[]
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"m"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion"]})
        chats.append(request)
        return httpx.Response(200,json={"done":True,"done_reason":"stop","message":{"content":'{"subject":"A","topic":"B","annotation":"C","key_concepts":[],"difficulty":"basic"}'}})
    provider=OllamaProvider(transport=httpx.MockTransport(handler));cache=AIOperationCache(tmp_path/"cache")
    kwargs=dict(model="m",schema=Lesson,system="s",operation_type="digestless",cache=cache)
    first=structured_operation(provider,"x",**kwargs);second=structured_operation(provider,"x",**kwargs)
    assert first.cache_status is None and second.cache_status is None and len(chats)==2
    assert any("model_digest_unavailable" in warning for warning in first.warnings)

def test_vision_failure_keeps_artifact_provenance(tmp_path):
    provider=OllamaProvider(transport=httpx.MockTransport(lambda _r:httpx.Response(500)))
    class Vision(BaseModel): description:str
    result=analyze_image_operation(provider,tmp_path/"missing.png",model="m",schema=Vision,
        prompt="describe",artifact_id="artifact-7",source_id="source-3",system="JSON")
    assert result.status in {"failed","unavailable"} and result.artifact_ids==["artifact-7"]
    assert result.source_ids==["source-3"] and result.provenance["artifact_id"]=="artifact-7"
    assert result.failure_stage=="image_preparation" and result.structural_validation_status=="not_evaluated"

def test_vision_model_failure_keeps_raw_usage_and_attempt_diagnostics(tmp_path):
    from PIL import Image
    image=tmp_path/"vision.png";Image.new("RGB",(8,8),"white").save(image)
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"m","digest":"d"}]})
        if request.url.path=="/api/show":return httpx.Response(200,json={"capabilities":["completion","vision"]})
        return httpx.Response(200,json={"done":True,"done_reason":"length","eval_count":3,"eval_duration":1000000000,
            "message":{"content":"{\\\"description\\\":\\\"partial\\\""}})
    class Vision(BaseModel):description:str
    provider=OllamaProvider(transport=httpx.MockTransport(handler))
    result=analyze_image_operation(provider,image,model="m",schema=Vision,prompt="p",artifact_id="a",source_id="s",system="s")
    assert result.status=="failed" and result.failure_stage=="response_validation"
    assert result.raw_response and result.usage["eval_count"]==3 and result.model_call_count==1
    assert result.attempt_diagnostics and result.structural_validation_status=="not_evaluated"

def test_text_operation_cache_and_provenance_rebinding(tmp_path):
    provider=CountingText();cache=AIOperationCache(tmp_path/"ai-cache")
    first=text_operation(provider,"Учебный текст",model="local-model",system="кратко",cache=cache,
                         source_ids=["source-a"],artifact_ids=["artifact-a"],provenance={"root_id":"root-a"})
    second=text_operation(provider,"Учебный текст",model="local-model",system="кратко",cache=cache,
                          source_ids=["source-b"],artifact_ids=["artifact-b"],provenance={"root_id":"root-b"})
    changed=text_operation(provider,"Другой текст",model="local-model",system="кратко",cache=cache)
    assert first.status=="success" and first.cache_status=="miss"
    assert second.cache_status=="hit" and second.source_ids==["source-b"] and second.provenance=={"root_id":"root-b"}
    assert changed.cache_status=="miss" and provider.calls==2

def test_unavailable_local_service_has_explicit_status():
    def offline(_request):raise httpx.ConnectError("connection refused")
    provider=OllamaProvider(transport=httpx.MockTransport(offline))
    result=text_operation(provider,"x",model="m",system="s")
    assert result.status=="unavailable" and "ConnectError" in result.errors[0]


@pytest.mark.parametrize("failure",["timeout","http"])
def test_temporary_model_show_failure_retries_then_recovers(failure):
    counts={"show":0,"chat":0}
    response='{"subject":"Математика","topic":"Линейная регрессия","annotation":"Метод прогнозирования","key_concepts":["коэффициент"],"difficulty":"basic"}'
    def handler(request):
        if request.url.path=="/api/tags":return httpx.Response(200,json={"models":[{"name":"m","digest":"d"}]})
        if request.url.path=="/api/show":
            counts["show"]+=1
            if counts["show"]==1:
                if failure=="timeout":raise httpx.ReadTimeout("temporary model metadata timeout",request=request)
                return httpx.Response(503,json={"error":"temporarily unavailable"})
            return httpx.Response(200,json={"capabilities":["completion"]})
        counts["chat"]+=1
        return httpx.Response(200,json={"done":True,"done_reason":"stop","message":{"content":response}})
    provider=OllamaProvider(max_retries=1,transport=httpx.MockTransport(handler))
    result=structured_operation(provider,"text",model="m",schema=Lesson,system="JSON",operation_type="recovery")
    assert result.status=="success" and result.structured_result["topic"]=="Линейная регрессия"
    assert counts=={"show":2,"chat":1}
