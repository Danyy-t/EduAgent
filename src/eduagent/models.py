"""Typed domain contracts; source files and multi-file materials are distinct."""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, HttpUrl


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)


class SourceFile(Contract):
    source_id: str
    uri: str
    local_path: Path | None = None
    filename: str
    media_type: str
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    modified_at: datetime | None = None
    discovered_at: datetime = Field(default_factory=now_utc)
    origin: dict[str, Any] = Field(default_factory=dict)
    duplicate_of: str | None = None
    changed_since_previous: bool = False
    status: Literal["ok", "unavailable", "corrupt", "duplicate", "changed"] = "ok"
    error: str | None = None


class ExtractedContent(Contract):
    source_id: str
    text: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    attachments: list[str] = Field(default_factory=list)
    extractor: str = "inventory-only"
    blocks: list[dict[str, Any]] = Field(default_factory=list)
    tables: list[dict[str, Any]] = Field(default_factory=list)
    embedded_objects: list[dict[str, Any]] = Field(default_factory=list)
    media_files: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    status: Literal["success", "partial", "failed", "cached"] = "success"
    provenance: list[dict[str, Any]] = Field(default_factory=list)


class LearningMaterial(Contract):
    material_id: str
    title: str
    grouping_mode: Literal["file", "folder", "manifest", "filename", "auto"]
    source_file_ids: list[str] = Field(min_length=1)
    discipline: str | None = None
    topic: str | None = None
    text: str = ""
    annotation: str = ""
    provenance: dict[str, Any] = Field(default_factory=dict)


class MethodicalCriterion(Contract):
    criterion_id: str
    text: str
    category: str | None = None
    source_ref: str | None = None
    version: str | None = None


class ModerationResult(Contract):
    material_id: str
    status: Literal["allowed", "rejected", "review"]
    rationale: str
    criterion_results: dict[str, bool | None] = Field(default_factory=dict)
    provider: str | None = None
    model: str | None = None


class AnalyticalBrief(Contract):
    material_id: str
    summary: str
    admissibility: Literal["allowed", "rejected", "review"]
    evidence: list[str] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=now_utc)


class LearningDependency(Contract):
    predecessor_material_id: str
    successor_material_id: str
    rationale: str
    confidence: float = Field(ge=0, le=1)


class MissingTopicSuggestion(Contract):
    topic: str
    rationale: str
    related_material_ids: list[str] = Field(default_factory=list)
    coverage: float | None = Field(default=None, ge=0, le=1)


class ProcessingResult(Contract):
    run_id: str
    status: Literal["success", "partial", "failed"]
    files_seen: int = Field(ge=0)
    files_processed: int = Field(ge=0)
    errors: list[dict[str, str]] = Field(default_factory=list)
    started_at: datetime = Field(default_factory=now_utc)
    finished_at: datetime | None = None
