"""Typed records emitted by the local multimodal enrichment layer."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OCRBlock(StrictRecord):
    text: str
    left: int | None = None
    top: int | None = None
    width: int | None = None
    height: int | None = None
    confidence: float | None = None


class OCRResult(StrictRecord):
    operation_id: str
    material_id: str
    source_id: str
    artifact_id: str
    root_id: str | None = None
    parent_id: str | None = None
    status: Literal["success", "empty", "low_quality", "unavailable", "failed", "skipped"]
    text: str = ""
    blocks: list[OCRBlock] = Field(default_factory=list)
    method: str = "tesseract"
    version: str | None = None
    languages: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)
    duration_seconds: float = 0
    confidence: float | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    cache_status: Literal["hit", "miss"] | None = None


class ASRWord(StrictRecord):
    text: str
    start_seconds: float
    end_seconds: float
    probability: float | None = None


class ASRSegment(StrictRecord):
    text: str
    start_seconds: float
    end_seconds: float
    words: list[ASRWord] = Field(default_factory=list)
    avg_logprob: float | None = None
    no_speech_probability: float | None = None


class ASRResult(StrictRecord):
    operation_id: str
    material_id: str
    source_id: str
    artifact_id: str
    root_id: str | None = None
    parent_id: str | None = None
    status: Literal["success", "no_speech", "low_confidence", "unavailable", "failed", "timeout", "skipped"]
    text: str = ""
    segments: list[ASRSegment] = Field(default_factory=list)
    language: str | None = None
    language_probability: float | None = None
    model_id: str | None = None
    model_version: str | None = None
    audio_duration_seconds: float | None = None
    method: str = "faster-whisper"
    duration_seconds: float = 0
    source_start_seconds: float = 0
    source_end_seconds: float | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    parameters: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    cache_status: Literal["hit", "miss"] | None = None


class VisionResult(StrictRecord):
    operation_id: str
    material_id: str
    source_id: str
    artifact_id: str
    root_id: str | None = None
    parent_id: str | None = None
    status: Literal["success", "partial", "unavailable", "failed", "skipped"]
    structural_validation_status: Literal["not_evaluated", "passed", "failed"] = "not_evaluated"
    quality_status: Literal["not_evaluated", "passed", "failed"] = "not_evaluated"
    image_type: str = "unknown"
    description: str = ""
    visible_text: list[str] = Field(default_factory=list)
    educational_information: str = ""
    key_concepts: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    model: str | None = None
    model_digest: str | None = None
    prompt_version: str = "v2/educational-vision"
    duration_seconds: float | None = None
    model_call_count: int = 0
    usage: dict[str, Any] | None = None
    raw_response: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    cache_status: Literal["hit", "miss"] | None = None


class EnrichedMaterial(StrictRecord):
    material_id: str
    title: str
    source_ids: list[str]
    original_envelope: dict[str, Any]
    original_text: str
    ocr_results: list[OCRResult] = Field(default_factory=list)
    asr_results: list[ASRResult] = Field(default_factory=list)
    vision_results: list[VisionResult] = Field(default_factory=list)
    subtitles: list[dict[str, Any]] = Field(default_factory=list)
    merged_content: list[dict[str, Any]] = Field(default_factory=list)
    artifact_coverage: dict[str, Any] = Field(default_factory=dict)
    processing_status: Literal["success", "partial", "failed"]
    duration_seconds: float = 0
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

