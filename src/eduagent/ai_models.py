"""Strict data contracts for the AI Engine boundary."""
from __future__ import annotations
from typing import Any,Literal
from pydantic import BaseModel,ConfigDict,Field

class StrictContract(BaseModel):model_config=ConfigDict(extra='forbid')
class SourceRef(StrictContract):source_id:str;uri:str|None=None;sha256:str|None=None;size_bytes:int|None=None;filename:str|None=None
class ArtifactRef(StrictContract):artifact_id:str;artifact_type:str;source_id:str;parent_id:str|None=None;root_id:str|None=None;path:str;sha256:str|None=None;size_bytes:int|None=None;start_time_seconds:float|None=None;end_time_seconds:float|None=None;requires_analysis:bool=True;status:str='success';provenance:dict[str,Any]=Field(default_factory=dict)
class MaterialEnvelope(StrictContract):
 material_id:str;title:str;grouping_mode:str;source_ids:list[str];source_files:list[SourceRef];text:str='';blocks:list[dict[str,Any]]=Field(default_factory=list);tables:list[dict[str,Any]]=Field(default_factory=list);artifacts:list[ArtifactRef]=Field(default_factory=list);images:list[ArtifactRef]=Field(default_factory=list);video_frames:list[ArtifactRef]=Field(default_factory=list);audio_segments:list[ArtifactRef]=Field(default_factory=list);subtitles:list[ArtifactRef]=Field(default_factory=list);requires_analysis:list[str]=Field(default_factory=list);processing_status:Literal['success','partial','failed'];errors:list[str]=Field(default_factory=list);warnings:list[str]=Field(default_factory=list);provenance:dict[str,Any]=Field(default_factory=dict)
class AIOperationResult(StrictContract):
 operation_id:str
 operation_type:str
 material_id:str|None=None
 source_ids:list[str]=Field(default_factory=list)
 artifact_ids:list[str]=Field(default_factory=list)
 provider:str
 model:str
 model_digest:str|None=None
 prompt_version:str
 schema_version:str
 status:Literal['success','partial','unavailable','failed']
 structured_result:dict[str,Any]|None=None
 raw_response:str|None=None
 duration_seconds:float|None=None
 model_duration_seconds:float|None=None
 cache_read_duration_seconds:float|None=None
 model_call_count:int=0
 usage_is_historical:bool=False
 usage:dict[str,Any]|None=None
 quality_status:Literal['not_evaluated','passed','failed']='not_evaluated'
 structural_validation_status:Literal['not_evaluated','passed','failed']='not_evaluated'
 quality_checks:dict[str,Any]=Field(default_factory=dict)
 attempt_diagnostics:list[dict[str,Any]]=Field(default_factory=list)
 failure_stage:str|None=None
 warnings:list[str]=Field(default_factory=list)
 errors:list[str]=Field(default_factory=list)
 provenance:dict[str,Any]=Field(default_factory=dict)
 cache_status:Literal['hit','miss']|None=None
 cache_key:str|None=None
 partial:bool=False
