import pytest
from pydantic import BaseModel
from eduagent.ai_engine import AIOperationCache,structured_operation,make_provider
from eduagent.ai_models import MaterialEnvelope,SourceRef,ArtifactRef
from eduagent.ai_envelope import validate_envelope
from eduagent.config import AIConfig
from eduagent.providers.base import AIProvider,Capabilities,UnsupportedCapability,ProviderError

class Answer(BaseModel): value:int
class FakeProvider(AIProvider):
 capabilities=Capabilities(generate_text=True, generate_structured=True)
 def __init__(self,answers):self.answers=list(answers);self.calls=0
 def generate(self,prompt,*,model,system=None):self.calls+=1;return self.answers.pop(0)
 def generate_structured(self,prompt,*,model,schema,system=None,options=None):
  self.calls+=1
  return {"done":True,"done_reason":"stop","message":{"content":self.answers.pop(0)}}
 def model_capabilities(self,model):return ["completion"]

def test_structured_json_validation_and_cache(tmp_path):
 p=FakeProvider(['{"value":3}']);cache=AIOperationCache(tmp_path/'cache');context={'input_hash':'abc','provider':'test','model':'m','prompt_version':'v1','schema':'v1'}
 a=structured_operation(p,'go',model='m',schema=Answer,system='policy',operation_type='extract',cache=cache,cache_context=context)
 b=structured_operation(p,'go',model='m',schema=Answer,system='policy',operation_type='extract',cache=cache,cache_context=context)
 assert a.structured_result=={'value':3} and b.cache_status=='hit' and p.calls==1

def test_invalid_json_never_becomes_success():
 p=FakeProvider(['no json','still no json']);r=structured_operation(p,'x',model='m',schema=Answer,system='s',operation_type='test')
 assert r.status=='failed' and len(r.errors)==2 and p.calls==2

def test_capability_is_explicit():
 with pytest.raises(UnsupportedCapability):FakeProvider([]).require('analyze_images','model-x')

def test_offline_provider_factory_never_networks():
 with pytest.raises(ProviderError,match='offline'):make_provider(AIConfig(mode='offline',provider='openai'))

def test_envelope_rejects_orphan_artifact():
 env=MaterialEnvelope(material_id='m',title='t',grouping_mode='file',source_ids=['s'],source_files=[SourceRef(source_id='s')],processing_status='success',artifacts=[ArtifactRef(artifact_id='a',artifact_type='image',source_id='other',root_id='other',path='missing')])
 with pytest.raises(ValueError):validate_envelope(env)
