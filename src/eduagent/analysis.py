"""Local, provenance-preserving analysis from EnrichedMaterial to dataset rows."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator, model_validator

from .ai_engine import AIOperationCache, make_provider, structured_operation
from .ai_models import AIOperationResult
from .config import EduAgentConfig
from .multimodal_models import EnrichedMaterial
from .provenance import reference_belongs_to_material
from .prompts import prompt_path

ANALYZER_VERSION = "material-analysis-v1"
ANALYSIS_SCHEMA_VERSION = "analytical-record-v1"
PROMPT_VERSION = "v4/material-analysis"
RULES_VERSION = "material-analysis-rules-v2"
_GENERIC_CONCEPTS = {"это", "данные", "информация", "материал", "тема", "предмет", "знания"}
_ANNOTATION_STOP_WORDS = {"это","как","что","для","при","или","также","который","которая",
    "которые","может","быть","его","ее","они","этот","эта","эти","данных","материала",
    "учебный","учебная","содержит","рассматривает","позволяет","через","между","from","with",
    "that","this","and","the","are","for","into","using"}
_UNRESOLVED_DIGEST = object()
_PROCESS_ANNOTATION = re.compile(
    r"\bchunk\s*\d+\b|\bчанк\w*\s*\d+\b|\bфрагмент\w*\s*\d+\b|"
    r"синтез\s+(?:основан|выполнен|сформирован)|"
    r"(?:данные|результаты)\s+(?:из\s+)?фрагмент\w*.*(?:игнорир|объединен)|"
    r"по\s+результатам\s+(?:chunk|чанк|фрагмент)", re.IGNORECASE | re.DOTALL)


def _extractive_annotation(content: str) -> str:
    """Produce a concise fallback from source text when the model describes processing."""
    candidates=[]
    for paragraph in re.split(r"\n\s*\n|\n+", content):
        paragraph=" ".join(paragraph.split()).strip()
        if len(paragraph)<35 or len(paragraph.split())<6:
            continue
        for sentence in re.split(r"(?<=[.!?])\s+",paragraph):
            sentence=sentence.strip()
            if len(sentence)>=35 and len(sentence.split())>=6:
                candidates.append(sentence)
    if not candidates:
        return ""
    selected=[]
    for sentence in candidates:
        candidate=" ".join([*selected,sentence])
        if len(candidate)<=400:
            selected.append(sentence)
        elif not selected:
            clipped=sentence[:397].rsplit(" ",1)[0].rstrip(" ,;:")
            if len(clipped)>=35:
                selected.append(clipped+"…")
            break
        else:
            break
        if len(selected)>=2:
            break
    return " ".join(selected)


def _annotation_source_overlap(annotation: str, source: str) -> float:
    """Conservative lexical support signal; it is not a semantic entailment score."""
    terms=lambda value:{item for item in re.findall(r"[\w]+",_norm(value),flags=re.UNICODE)
        if len(item)>2 and item not in _ANNOTATION_STOP_WORDS}
    summary_terms=terms(annotation);source_terms=terms(source)
    if len(summary_terms)<2 or not source_terms:return 0.0
    return len(summary_terms & source_terms)/len(summary_terms)


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LearningStatement(StrictRecord):
    text: str = Field(min_length=2, max_length=240)
    basis: Literal["explicit", "inferred"]

    @field_validator("text")
    @classmethod
    def non_blank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("learning statement must not be blank")
        return value


class AnalysisPayload(StrictRecord):
    subject: str = Field(min_length=2, max_length=100)
    topic: str = Field(min_length=2, max_length=140)
    annotation: str = Field(min_length=20, max_length=400)
    lesson_type: str = Field(min_length=2, max_length=48)
    key_concepts: list[str] = Field(max_length=12)
    prerequisites: list[LearningStatement] = Field(max_length=8)
    learning_outcomes: list[LearningStatement] = Field(max_length=8)
    difficulty: Literal["basic", "intermediate", "advanced", "unknown"]
    subject_basis: Literal["explicit", "semantically_supported", "ambiguous", "insufficient"] = "insufficient"
    subject_evidence: str = ""
    subject_alternatives: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("subject", "topic", "annotation", "lesson_type")
    @classmethod
    def trim_text(cls, value: str, info: ValidationInfo) -> str:
        value = value.strip()
        minimum = 20 if info.field_name == "annotation" else 2
        if len(value) < minimum:
            raise ValueError(f"{info.field_name} is blank or shorter than {minimum} characters")
        return value


class AnalyticalRecord(StrictRecord):
    """Flat analytical dataset row. Technical processing data stays in metadata."""
    id: str
    subject: str
    topic: str
    content: str
    annotation: str
    media_description: str = ""
    lesson_type: str
    key_concepts: list[str] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    learning_outcomes: list[str] = Field(default_factory=list)
    difficulty: Literal["basic", "intermediate", "advanced", "unknown"] = "unknown"
    # `needs_review` was added additively in schema v0.3.4; older values still parse unchanged.
    moderation_status: Literal["pending", "approved", "rejected", "needs_review"] = "pending"
    moderation_score: float | None = None
    previous_ids: list[str] = Field(default_factory=list)
    next_ids: list[str] = Field(default_factory=list)
    is_generated: bool = False


class EvidenceReference(StrictRecord):
    """Reference to input context considered by the model; never a model-invented quote."""
    source_id: str
    artifact_id: str | None = None
    kind: Literal["text_block", "table", "ocr", "asr", "subtitle", "vision", "source_text"]
    locator: dict[str, Any] = Field(default_factory=dict)
    sha256: str | None = None


class AnalysisMetadata(StrictRecord):
    material_id: str
    source_ids: list[str]
    input_digest: str
    analyzer_version: str = ANALYZER_VERSION
    schema_version: str = ANALYSIS_SCHEMA_VERSION
    prompt_version: str = PROMPT_VERSION
    provider: str = "ollama"
    model: str
    model_digest: str | None = None
    status: Literal["success", "partial", "failed", "insufficient_content"]
    structural_validation_status: Literal["passed", "failed", "not_evaluated"] = "not_evaluated"
    semantic_quality_status: Literal["not_manually_reviewed", "manual_review_required"] = "not_manually_reviewed"
    # References describe input provenance and context; they do not prove each model field.
    content_provenance: list[EvidenceReference] = Field(default_factory=list)
    context_considered: list[EvidenceReference] = Field(default_factory=list)
    field_level_support_status: Literal["not_evaluated", "manual_review_required"] = "not_evaluated"
    subject_classification: dict[str, Any] = Field(default_factory=dict)
    manual_quality_review_status: Literal["not_reviewed", "reviewed"] = "not_reviewed"
    evidence_reference_integrity: Literal["passed", "failed", "not_evaluated"] = "not_evaluated"
    completeness: dict[str, Any] = Field(default_factory=dict)
    # Kept for parsing older result files; new results leave this empty.
    field_evidence: dict[str, list[EvidenceReference]] = Field(default_factory=dict)
    explicit_and_inferred: dict[str, list[LearningStatement]] = Field(default_factory=dict)
    operations: list[AIOperationResult] = Field(default_factory=list)
    chunking: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime
    finished_at: datetime
    duration_seconds: float = Field(ge=0)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class MaterialAnalysisResult(StrictRecord):
    record: AnalyticalRecord
    metadata: AnalysisMetadata

    @model_validator(mode="after")
    def ids_match(self):
        if self.record.id != self.metadata.material_id:
            raise ValueError("analytical record id must equal metadata material_id")
        return self


def validate_evidence_references(result: MaterialAnalysisResult, enriched: EnrichedMaterial) -> list[str]:
    """Check reference integrity only; this does not establish semantic field support."""
    source_ids = set(enriched.original_envelope.get("source_ids") or enriched.source_ids)
    artifacts = {item.get("artifact_id"): item for item in enriched.original_envelope.get("artifacts", [])}
    errors: list[str] = []
    blocks = enriched.original_envelope.get("blocks") or []
    tables = enriched.original_envelope.get("tables") or []
    named_refs=[(None,ref) for ref in result.metadata.content_provenance+result.metadata.context_considered]
    named_refs.extend((field,ref) for field,items in result.metadata.field_evidence.items() for ref in items)
    seen=set()
    for field,ref in named_refs:
        ref_key=json.dumps(ref.model_dump(mode="json"),ensure_ascii=False,sort_keys=True)
        if ref_key in seen:continue
        seen.add(ref_key)
        label=f"{field}:" if field else f"{ref.kind}:{ref.source_id}:{ref.artifact_id or ''}:"
        invalid_owner=False
        if ref.artifact_id:
            artifact = artifacts.get(ref.artifact_id)
            if artifact is None:
                if ref.source_id not in source_ids:
                    errors.append(f"{label}unknown_source_id:{ref.source_id}")
                errors.append(f"{label}unknown_artifact_id:{ref.artifact_id}")
                invalid_owner=True
            elif artifact.get("source_id") != ref.source_id:
                errors.append(f"{label}artifact_source_mismatch:{ref.source_id}:{ref.artifact_id}")
                invalid_owner=True
            elif not reference_belongs_to_material(ref.source_id, ref.artifact_id, source_ids, artifacts):
                errors.append(f"{label}unknown_source_id:{ref.source_id}")
                invalid_owner=True
        elif ref.source_id not in source_ids:
            errors.append(f"{label}unknown_source_id:{ref.source_id}")
            invalid_owner=True
        if invalid_owner:
            continue
        locator = ref.locator
        if ref.kind == "text_block":
            index = locator.get("array_index")
            if not isinstance(index, int) or index < 0 or index >= len(blocks):
                errors.append(f"{label}invalid_block_locator")
            elif blocks[index].get("source_id") not in (None, ref.source_id):
                errors.append(f"{label}block_source_mismatch")
            elif "block_index" in locator and blocks[index].get("block_index") not in (None, locator["block_index"]):
                errors.append(f"{label}block_index_mismatch")
            elif any(key in locator and blocks[index].get(key) not in (None, locator[key])
                     for key in ("page", "slide", "sheet")):
                errors.append(f"{label}block_locator_mismatch")
        elif ref.kind == "table":
            index = locator.get("table_index")
            if not isinstance(index, int) or index < 0 or index >= len(tables):
                errors.append(f"{label}invalid_table_locator")
            elif tables[index].get("source_id") not in (None, ref.source_id):
                errors.append(f"{label}table_source_mismatch")
            elif any(key in locator and locator[key] is not None and tables[index].get(key) not in (None, locator[key])
                     for key in ("name", "sheet", "page")):
                errors.append(f"{label}table_locator_mismatch")
        elif ref.kind == "source_text":
            paragraphs = [part for part in re.split(r"\n\s*\n|\n+", enriched.original_text) if part.strip()]
            index = locator.get("paragraph_index")
            if not isinstance(index, int) or index < 0 or index >= len(paragraphs):
                errors.append(f"{label}invalid_source_text_locator")
        elif ref.kind == "ocr":
            match = next((item for item in enriched.ocr_results if item.operation_id == locator.get("ocr_result_id")
                          or (item.source_id == ref.source_id and item.artifact_id == ref.artifact_id)), None)
            if match is None:
                errors.append(f"{label}unknown_ocr_locator")
            elif "block_index" in locator and (not isinstance(locator["block_index"], int)
                                                or not (0 <= locator["block_index"] < len(match.blocks))):
                errors.append(f"{label}invalid_ocr_block_locator")
            elif "block_index" in locator and "bbox" in locator:
                block=match.blocks[locator["block_index"]]
                actual=[block.left,block.top,block.width,block.height]
                if list(locator["bbox"])!=actual:
                    errors.append(f"{label}ocr_bbox_mismatch")
        elif ref.kind == "asr":
            match = next((item for item in enriched.asr_results if item.source_id == ref.source_id
                          and item.artifact_id == ref.artifact_id), None)
            index = locator.get("segment_index")
            if match is None or not isinstance(index, int) or not (0 <= index < len(match.segments)):
                errors.append(f"{label}invalid_asr_locator")
            elif (locator.get("start_seconds") != match.segments[index].start_seconds
                  or locator.get("end_seconds") != match.segments[index].end_seconds):
                errors.append(f"{label}asr_timestamp_mismatch")
        elif ref.kind == "subtitle":
            index = locator.get("cue_index")
            if not isinstance(index, int) or index < 0 or index >= len(enriched.subtitles):
                errors.append(f"{label}invalid_subtitle_locator")
            elif enriched.subtitles[index].get("source_id") not in (None, ref.source_id):
                errors.append(f"{label}subtitle_source_mismatch")
            elif (locator.get("start_seconds") != enriched.subtitles[index].get("start_seconds")
                  or locator.get("end_seconds") != enriched.subtitles[index].get("end_seconds")):
                errors.append(f"{label}subtitle_timestamp_mismatch")
        elif ref.kind == "vision":
            if not any(item.operation_id == locator.get("vision_result_id")
                       and item.source_id == ref.source_id and item.artifact_id == ref.artifact_id
                       for item in enriched.vision_results):
                errors.append(f"{label}invalid_vision_locator")
    return list(dict.fromkeys(errors))


@dataclass(frozen=True)
class _Segment:
    text: str
    kind: Literal["text_block", "table", "ocr", "asr", "subtitle", "vision", "source_text"]
    evidence: tuple[EvidenceReference, ...]
    in_content: bool = True


@dataclass(frozen=True)
class _Chunk:
    index: int
    text: str
    evidence: tuple[EvidenceReference, ...]
    source_indices: tuple[int, ...]
    content_chars: int
    importance_score: int


def _norm(value: str) -> str:
    return " ".join(re.findall(r"\w+", value.casefold(), flags=re.UNICODE))


def _sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        clean = re.sub(r"\s+", " ", value).strip()
        key = _norm(clean)
        if clean and key and key not in seen:
            result.append(clean)
            seen.add(key)
    return result


def _unique_evidence(values: list[EvidenceReference] | tuple[EvidenceReference, ...]) -> list[EvidenceReference]:
    result: list[EvidenceReference] = []
    seen: set[str] = set()
    for value in values:
        key = json.dumps(value.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        if key not in seen:
            seen.add(key); result.append(value)
    return result


def _load_prompt(name: str) -> str:
    return prompt_path("v4", "material_analysis", name).read_text(encoding="utf-8")


class MaterialAnalysisAgent:
    def __init__(self, config: EduAgentConfig, *, provider=None, cache: AIOperationCache | None = None):
        self.config = config
        self.analysis_config = config.analysis
        self.model = (config.analysis.model or config.ai.model_roles.get("text_analysis")
                      or config.ai.models.get("default") or "")
        if not self.model:
            raise ValueError("Material Analysis requires analysis.model or ai.model_roles.text_analysis")
        if provider is None:
            ai_config = config.ai.model_copy(update={
                "num_predict": min(config.ai.num_predict, config.analysis.num_predict),
                "max_output_tokens": min(config.ai.max_output_tokens, config.analysis.num_predict),
                "cache_dir": config.analysis.cache_dir,
            })
            provider = make_provider(ai_config)
        self.provider = provider
        self._resolved_model_digest: str | None | object = _UNRESOLVED_DIGEST
        self.cache = cache if cache is not None else (
            AIOperationCache(config.analysis.cache_dir) if config.analysis.cache_enabled else None
        )

    def _evidence(self, *, source_id: str | None, artifact_id: str | None, kind: str,
                  locator: dict[str, Any] | None = None, sha256: str | None = None,
                  source_ids: set[str], artifacts: dict[str, Any]) -> EvidenceReference | None:
        if not reference_belongs_to_material(source_id, artifact_id, source_ids, artifacts):
            return None
        return EvidenceReference(source_id=source_id, artifact_id=artifact_id, kind=kind,
                                 locator=locator or {}, sha256=sha256)

    def _collect(self, enriched: EnrichedMaterial) -> tuple[list[_Segment], str, list[str], str]:
        envelope = enriched.original_envelope
        source_id_list = list(dict.fromkeys(envelope.get("source_ids") or enriched.source_ids))
        source_ids = set(source_id_list)
        artifacts = {item.get("artifact_id"): item for item in envelope.get("artifacts", [])}
        warnings: list[str] = []
        segments: list[_Segment] = []
        content_parts: list[str] = []
        content_seen: set[str] = set()

        def append(text: str, kind: str, evidence: EvidenceReference | None, *, in_content: bool = True,
                   preserve_source_repeat: bool = False):
            if not text or not text.strip():
                return
            if evidence is None:
                warnings.append(f"provenance_unavailable_or_ambiguous:{kind}")
            normalized = _norm(text)
            if in_content and (preserve_source_repeat or normalized not in content_seen):
                content_parts.append(text.strip())
                content_seen.add(normalized)
            existing_index = next((index for index, existing in enumerate(segments)
                                   if _norm(existing.text) == normalized), None)
            if existing_index is not None:
                existing = segments[existing_index]
                evidence_refs = _unique_evidence((*existing.evidence, *((evidence,) if evidence else ())))
                segments[existing_index] = replace(existing, evidence=tuple(evidence_refs),
                    in_content=existing.in_content or in_content)
                return
            segments.append(_Segment(text=text.strip(), kind=kind,
                evidence=(evidence,) if evidence is not None else (), in_content=in_content))

        blocks = envelope.get("blocks") or []
        for index, block in enumerate(blocks):
            text = str(block.get("text") or "")
            sid = block.get("source_id")
            if not sid and len(source_ids) == 1:
                sid = source_id_list[0]
            elif not sid and len(source_ids) > 1:
                warnings.append("ambiguous_source_for_text_block")
            locator = {key: block[key] for key in ("page", "slide", "sheet", "block_index") if key in block}
            locator["array_index"] = index
            ev = self._evidence(source_id=sid, artifact_id=block.get("artifact_id"), kind="text_block",
                locator=locator,
                source_ids=source_ids, artifacts=artifacts)
            append(text, "text_block", ev, preserve_source_repeat=True)

        if not segments and enriched.original_text:
            for index, paragraph in enumerate(part for part in re.split(r"\n+", enriched.original_text) if part.strip()):
                sid = source_id_list[0] if len(source_id_list) == 1 else None
                if sid is None and len(source_id_list) > 1:
                    warnings.append("ambiguous_source_for_unlocated_original_text")
                ev = self._evidence(source_id=sid, artifact_id=None, kind="source_text",
                    locator={"paragraph_index": index}, source_ids=source_ids, artifacts=artifacts)
                append(paragraph, "source_text", ev, preserve_source_repeat=True)
        elif enriched.original_text:
            blocks_text = "\n".join(str(item.get("text") or "") for item in blocks)
            block_norm = _norm(blocks_text)
            original_norm = _norm(enriched.original_text)
            if original_norm == block_norm:
                paragraphs = []
            else:
                paragraphs = [part for part in re.split(r"\n+", enriched.original_text) if part.strip()]
            for index, paragraph in enumerate(paragraphs):
                paragraph_norm = _norm(paragraph)
                if paragraph_norm in {_norm(segment.text) for segment in segments} or paragraph_norm in block_norm:
                    continue
                sid = source_id_list[0] if len(source_id_list) == 1 else None
                if sid is None and len(source_id_list) > 1:
                    warnings.append("ambiguous_source_for_unlocated_original_text")
                ev = self._evidence(source_id=sid, artifact_id=None, kind="source_text",
                    locator={"paragraph_index": index}, source_ids=source_ids, artifacts=artifacts)
                append(paragraph, "source_text", ev, preserve_source_repeat=True)

        for table_index, table in enumerate(envelope.get("tables") or []):
            rows = table.get("rows") or table.get("data") or table.get("values") or []
            rendered = []
            headers = table.get("headers")
            if headers:
                rendered.append(" | ".join(str(value) for value in headers))
            for row in rows:
                if isinstance(row, dict):
                    rendered.append(" | ".join(f"{key}: {value}" for key, value in row.items()))
                elif isinstance(row, (list, tuple)):
                    rendered.append(" | ".join(str(value) for value in row))
                else:
                    rendered.append(str(row))
            sid = table.get("source_id")
            if not sid and len(source_id_list) == 1:
                sid = source_id_list[0]
            elif not sid and len(source_id_list) > 1:
                warnings.append("ambiguous_source_for_table")
            ev = self._evidence(source_id=sid, artifact_id=table.get("artifact_id"), kind="table",
                locator={"table_index": table_index, "name": table.get("name"), "sheet": table.get("sheet"), "page": table.get("page")},
                source_ids=source_ids, artifacts=artifacts)
            append("\n".join(rendered), "table", ev, preserve_source_repeat=True)

        for result in enriched.ocr_results:
            if result.status not in {"success", "low_quality"}:
                continue
            if result.blocks:
                for block_index, block in enumerate(result.blocks):
                    ev = self._evidence(source_id=result.source_id, artifact_id=result.artifact_id, kind="ocr",
                        locator={"block_index": block_index, "bbox": [block.left, block.top, block.width, block.height]},
                        source_ids=source_ids, artifacts=artifacts)
                    append(block.text, "ocr", ev)
            else:
                ev = self._evidence(source_id=result.source_id, artifact_id=result.artifact_id, kind="ocr",
                    locator={"ocr_result_id": result.operation_id}, source_ids=source_ids, artifacts=artifacts)
                append(result.text, "ocr", ev)

        for result in enriched.asr_results:
            if result.status not in {"success", "low_confidence"}:
                continue
            for index, segment in enumerate(result.segments):
                ev = self._evidence(source_id=result.source_id, artifact_id=result.artifact_id, kind="asr",
                    locator={"segment_index": index, "start_seconds": segment.start_seconds,
                             "end_seconds": segment.end_seconds}, source_ids=source_ids, artifacts=artifacts)
                append(segment.text, "asr", ev)
            if not result.segments:
                ev = self._evidence(source_id=result.source_id, artifact_id=result.artifact_id, kind="asr",
                    locator={"asr_result_id": result.operation_id}, source_ids=source_ids, artifacts=artifacts)
                append(result.text, "asr", ev)

        for index, cue in enumerate(enriched.subtitles):
            text = str(cue.get("text") or "")
            sid = cue.get("source_id")
            if not sid and len(source_id_list) == 1:
                sid = source_id_list[0]
            elif not sid and len(source_id_list) > 1:
                warnings.append("ambiguous_source_for_subtitle")
            aid = cue.get("artifact_id")
            ev = self._evidence(source_id=sid, artifact_id=aid, kind="subtitle",
                locator={"cue_index": index, "start_seconds": cue.get("start_seconds"), "end_seconds": cue.get("end_seconds")},
                source_ids=source_ids, artifacts=artifacts)
            append(text, "subtitle", ev)

        media_lines: list[str] = []
        for result in enriched.vision_results:
            if result.status not in {"success", "partial"}:
                continue
            detail = _unique([result.description, result.educational_information])
            if detail:
                media_lines.extend(detail)
                ev = self._evidence(source_id=result.source_id, artifact_id=result.artifact_id, kind="vision",
                    locator={"vision_result_id": result.operation_id, "image_type": result.image_type},
                    source_ids=source_ids, artifacts=artifacts)
                append("\n".join(detail), "vision", ev, in_content=False)
            # Vision-visible text duplicates OCR when it is already present; the transcription remains in OCR.
            known_ocr = {_norm(item.text) for item in enriched.ocr_results if item.text}
            for visible in result.visible_text:
                if _norm(visible) in known_ocr:
                    continue
                ev = self._evidence(source_id=result.source_id, artifact_id=result.artifact_id, kind="vision",
                    locator={"vision_result_id": result.operation_id, "visible_text": True},
                    source_ids=source_ids, artifacts=artifacts)
                append(visible, "vision", ev, in_content=False)

        content = "\n\n".join(content_parts)
        media_description = "\n".join(_unique(media_lines))
        return segments, media_description, list(dict.fromkeys(warnings)), content

    def _model_digest(self) -> str | None:
        """Resolve the local model digest once per agent run for resume identity."""
        if self._resolved_model_digest is _UNRESOLVED_DIGEST:
            method = getattr(self.provider, "model_digest", None)
            try:
                self._resolved_model_digest = method(self.model) if callable(method) else None
            except Exception:
                # The structured operation records its own digest lookup diagnostic.
                self._resolved_model_digest = None
        return self._resolved_model_digest if isinstance(self._resolved_model_digest, str) else None

    def _input_digest(self, enriched: EnrichedMaterial) -> tuple[str, list[_Segment], str, list[str], str]:
        segments, media_description, warnings, content = self._collect(enriched)
        # Exclude paths, timestamps, cache state and runtime metrics; hash semantic data and stable provenance.
        prompt_hashes = {name: hashlib.sha256(prompt_path("v4", "material_analysis", name).read_bytes()).hexdigest()
                         for name in ("system.txt", "short.txt", "long_chunk.txt", "aggregate.txt", "examples.txt")}
        candidate_text = content + "\n" + media_description
        has_analyzable_content = len(_norm(candidate_text)) >= self.analysis_config.minimum_content_chars
        stable = {
            "analyzer_version": ANALYZER_VERSION,
            "rules_version": RULES_VERSION,
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "prompt_version": PROMPT_VERSION,
            "prompt_hashes": prompt_hashes,
            "schema_hash": _sha(AnalysisPayload.model_json_schema()),
            "model": self.model,
            "model_digest": self._model_digest() if has_analyzable_content else None,
            "generation": {"num_ctx": self.config.ai.num_ctx,
                           "num_predict": min(self.config.ai.num_predict, self.analysis_config.num_predict),
                           "temperature": self.config.ai.temperature,
                           "think": self.config.ai.think,
                           "max_input_chars": self.config.ai.max_input_chars},
            "analysis_parameters": {"chunk_chars": self.analysis_config.chunk_chars,
                                    "max_chunks": self.analysis_config.max_chunks,
                                    "max_aggregate_chars": self.analysis_config.max_aggregate_chars,
                                    "reserve_context_tokens": self.analysis_config.reserve_context_tokens,
                                    "minimum_content_chars": self.analysis_config.minimum_content_chars,
                                    "num_predict": self.analysis_config.num_predict,
                                    "lesson_types": self.analysis_config.lesson_types,
                                    "per_material_seconds": self.analysis_config.per_material_seconds},
            "material_id": enriched.material_id,
            "source_ids": list(dict.fromkeys(enriched.original_envelope.get("source_ids") or enriched.source_ids)),
            "content": content,
            "source_hashes": sorted((item.get("source_id"), item.get("sha256"))
                                     for item in enriched.original_envelope.get("source_files", [])),
            "segments": [{"text": item.text, "kind": item.kind,
                          "evidence": [ref.model_dump(mode="json") for ref in item.evidence],
                          "in_content": item.in_content} for item in segments],
            "media_description": media_description,
            "ocr": [{"status": item.status, "text": item.text, "artifact_id": item.artifact_id,
                     "source_id": item.source_id, "blocks": [block.model_dump(mode="json") for block in item.blocks]}
                    for item in enriched.ocr_results],
            "asr": [{"status": item.status, "text": item.text, "artifact_id": item.artifact_id,
                     "source_id": item.source_id,
                     "segments": [{"text": part.text, "start": part.start_seconds, "end": part.end_seconds}
                                  for part in item.segments]} for item in enriched.asr_results],
            "vision": [{"status": item.status, "description": item.description,
                        "educational_information": item.educational_information,
                        "visible_text": item.visible_text, "artifact_id": item.artifact_id,
                        "source_id": item.source_id, "model_digest": item.model_digest}
                       for item in enriched.vision_results],
            "subtitles": [{key: value for key, value in item.items()
                           if key not in {"provenance", "path"}} for item in enriched.subtitles],
        }
        return _sha(stable), segments, media_description, warnings, content

    @staticmethod
    def _render_segment(segment: _Segment) -> str:
        refs = "; ".join(f"source={ref.source_id}; artifact={ref.artifact_id or 'none'}; kind={ref.kind}; locator={json.dumps(ref.locator, ensure_ascii=False, sort_keys=True)}"
                          for ref in segment.evidence)
        return f"[source context: {refs}]\n{segment.text}"

    def _prompt_context_budget_chars(self) -> int:
        # Character-to-token conversion is deliberately conservative; it is a bound,
        # not a claim that character count equals token count.
        input_tokens = max(128, self.config.ai.num_ctx - self.analysis_config.reserve_context_tokens
                           - min(self.config.ai.num_predict, self.analysis_config.num_predict))
        token_bound = int(input_tokens * 1.5)
        schema_text=json.dumps(AnalysisPayload.model_json_schema(),ensure_ascii=False,separators=(",",":"))
        fixed_chars = (len(_load_prompt("system.txt")) + len(_load_prompt("examples.txt"))
                       + len(schema_text) + 600)
        api_bound = max(256, self.config.ai.max_input_chars - fixed_chars)
        return max(256, min(token_bound, api_bound))

    def _effective_context_chars(self) -> int:
        return max(256,min(self.analysis_config.chunk_chars,self._prompt_context_budget_chars()))

    @staticmethod
    def _split_ranges(text: str, max_chars: int) -> list[tuple[int, int]]:
        if not text:
            return []
        ranges: list[tuple[int, int]] = []
        start = 0
        max_chars = max(1, max_chars)
        while start < len(text):
            end = min(len(text), start + max_chars)
            if end < len(text):
                window = text[start:end]
                boundaries = list(re.finditer(r"[.!?。؟](?:\s+|$)|\n+|\s+", window))
                if boundaries:
                    end = start + boundaries[-1].end()
            if end <= start:
                end = min(len(text), start + max_chars)
            ranges.append((start, end))
            start = end
        return ranges

    @staticmethod
    def _importance(text: str, index: int, total: int) -> int:
        body = text.split("\n", 1)[-1].strip()
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        first = lines[0] if lines else body
        score = 0
        if first and len(first) <= 120 and (first.endswith(":") or not re.search(r"[.!?]$", first)):
            score += 2
        if re.search(r"\b(определяется|называется|представляет собой|это|формулируется как)\b", body, re.I):
            score += 3
        if re.search(r"\b(вывод|итог|таким образом|следовательно|результат обучения|цель урока)\b", body, re.I):
            score += 3
        if re.search(r"(?:=|≈|≤|≥|∑|∫|√|\b[A-Za-zА-Яа-я]\s*=)", body):
            score += 2
        if re.search(r"\b(ключевые понятия|основные понятия|задачи|применение|пример)\b", body, re.I):
            score += 1
        return score

    def _chunks(self, segments: list[_Segment]) -> list[_Chunk]:
        limit = self._effective_context_chars()
        atoms: list[tuple[str, tuple[EvidenceReference, ...], int, int]] = []
        for segment_index, segment in enumerate(segments):
            refs = _unique_evidence(segment.evidence)
            prefix = self._render_segment(segment).split("\n", 1)[0]
            body_limit = max(64, limit - len(prefix) - 2)
            for start, end in self._split_ranges(segment.text, body_limit):
                body = segment.text[start:end].strip()
                if not body:
                    continue
                rendered = f"{prefix}\n{body}"
                content_chars = (end - start) if segment.in_content else 0
                atoms.append((rendered, tuple(refs), segment_index, content_chars))

        chunks: list[_Chunk] = []
        current_text: list[str] = []
        current_refs: list[EvidenceReference] = []
        current_sources: list[int] = []
        current_content_chars = 0
        current_length = 0

        def flush() -> None:
            nonlocal current_text, current_refs, current_sources, current_content_chars, current_length
            if current_text:
                index = len(chunks)
                text = "\n\n".join(current_text)
                chunks.append(_Chunk(index=index, text=text,
                    evidence=tuple(_unique_evidence(current_refs)),
                    source_indices=tuple(dict.fromkeys(current_sources)),
                    content_chars=current_content_chars,
                    importance_score=self._importance(text, index, 0)))
            current_text, current_refs, current_sources = [], [], []
            current_content_chars = current_length = 0

        for text, refs, source_index, content_chars in atoms:
            if current_text and current_length + len(text) + 2 > limit:
                flush()
            current_text.append(text)
            current_refs.extend(refs)
            current_sources.append(source_index)
            current_content_chars += content_chars
            current_length += len(text) + 2
        flush()
        count = len(chunks)
        return [replace(item, importance_score=self._importance(item.text, item.index, count)) for item in chunks]

    def _select_chunks(self, chunks: list[_Chunk]) -> tuple[list[_Chunk], list[int]]:
        limit = self.analysis_config.max_chunks
        if len(chunks) <= limit:
            return chunks, []
        if limit == 1:
            center = (len(chunks) - 1) / 2
            selected = max(chunks, key=lambda item: (item.importance_score, -abs(item.index-center), -item.index))
        else:
            selected_indices = {0, len(chunks) - 1}
            slots = limit - 2
            interior_count = max(0, len(chunks) - 2)
            for slot in range(slots):
                left = 1 + (slot * interior_count // slots)
                right = 1 + ((slot + 1) * interior_count // slots) - 1
                candidates = chunks[left:max(left, right) + 1]
                if candidates:
                    center = (left + right) / 2
                    selected_indices.add(max(candidates,
                        key=lambda item: (item.importance_score, -abs(item.index-center), -item.index)).index)
            selected = [chunks[index] for index in sorted(selected_indices)]
        selected_list = [selected] if isinstance(selected, _Chunk) else selected
        selected_ids = {item.index for item in selected_list}
        return selected_list, [item.index for item in chunks if item.index not in selected_ids]

    @staticmethod
    def _dedupe_statements(values: list[LearningStatement]) -> list[LearningStatement]:
        seen: set[str] = set(); result: list[LearningStatement] = []
        for value in values:
            key = _norm(value.text)
            if key and key not in seen:
                seen.add(key); result.append(value)
        return result

    def _validate_semantics(self, payload: AnalysisPayload) -> tuple[AnalysisPayload, list[str]]:
        warnings: list[str] = []
        concepts = _unique(payload.key_concepts)
        useful = [item for item in concepts if _norm(item) not in _GENERIC_CONCEPTS]
        if len(useful) != len(payload.key_concepts):
            warnings.append("key_concepts_deduplicated_or_generic_values_removed")
        if payload.lesson_type.casefold() not in {value.casefold() for value in self.analysis_config.lesson_types}:
            payload = payload.model_copy(update={"lesson_type": "unknown"})
            warnings.append("lesson_type_outside_configured_taxonomy")
        if _norm(payload.annotation) == _norm(payload.topic):
            warnings.append("annotation_repeats_topic_without_explanation")
        if _PROCESS_ANNOTATION.search(payload.annotation):
            warnings.append("annotation_describes_processing_instead_of_material")
        if payload.subject.casefold() == payload.topic.casefold():
            warnings.append("subject_topic_not_distinguished")
        return payload.model_copy(update={
            "key_concepts": useful,
            "prerequisites": self._dedupe_statements(payload.prerequisites),
            "learning_outcomes": self._dedupe_statements(payload.learning_outcomes),
        }), warnings

    def _call(self, prompt: str, *, operation_type: str, material_id: str, source_ids: list[str],
              evidence: list[EvidenceReference], input_digest: str, context: dict[str, Any],
              deadline: float, force: bool) -> AIOperationResult:
        artifact_ids = list(dict.fromkeys(ref.artifact_id for ref in evidence if ref.artifact_id))
        return structured_operation(self.provider, prompt, model=self.model, schema=AnalysisPayload,
            system=_load_prompt("system.txt"), operation_type=operation_type,
            cache=self.cache, cache_context={"input_digest": input_digest, "rules_version": RULES_VERSION,
                                             "chunking": {"chunk_chars": self.analysis_config.chunk_chars,
                                                          "max_chunks": self.analysis_config.max_chunks,
                                                          "reserve_context_tokens": self.analysis_config.reserve_context_tokens,
                                                          "effective_context_chars": self._effective_context_chars(),
                                                          "selection_strategy": "stratified_importance_v1"}, **context},
            material_id=material_id, source_ids=source_ids, artifact_ids=artifact_ids,
            provenance={"material_id": material_id, "input_digest": input_digest,
                        "evidence_refs": [ref.model_dump(mode="json") for ref in evidence]},
            force=force, prompt_version=PROMPT_VERSION, schema_version=ANALYSIS_SCHEMA_VERSION,
            deadline=deadline)

    @staticmethod
    def _input_completeness(enriched: EnrichedMaterial) -> dict[str, Any]:
        envelope=enriched.original_envelope
        artifacts={item.get("artifact_id"):item for item in envelope.get("artifacts",[])}
        required=list(dict.fromkeys(envelope.get("requires_analysis") or []))
        successful_vision={item.artifact_id for item in enriched.vision_results if item.status in {"success","partial"}}
        vision=set(successful_vision)
        for item in enriched.vision_results:
            canonical=item.provenance.get("duplicate_of_artifact_id")
            if item.status=="skipped" and canonical in successful_vision:
                vision.add(item.artifact_id)
        ocr={item.artifact_id for item in enriched.ocr_results if item.status in {"success","low_quality","empty"}}
        asr={item.artifact_id for item in enriched.asr_results if item.status in {"success","low_confidence","no_speech"}}
        subtitles={item.get("artifact_id") for item in enriched.subtitles if item.get("artifact_id")}
        unresolved=[];covered=[]
        for artifact_id in required:
            artifact=artifacts.get(artifact_id)
            kind=str((artifact or {}).get("artifact_type") or "").casefold()
            if kind in {"image","embedded_image","image_page","page_render","normalized_image","video_frame"}:
                is_covered=artifact_id in vision; expected="vision"
            elif kind in {"audio","audio_segment","video_audio","embedded_audio"}:
                is_covered=artifact_id in asr; expected="asr"
            elif "subtitle" in kind:
                is_covered=artifact_id in subtitles; expected="subtitle extraction"
            else:
                is_covered=artifact_id in (vision|ocr|asr|subtitles); expected="applicable local enrichment"
            if is_covered:covered.append(artifact_id)
            else:unresolved.append({"artifact_id":str(artifact_id),"expected_operation":expected,
                "reason":"artifact_missing" if artifact is None else "required_enrichment_unavailable"})
        return {"status":"partial" if unresolved or enriched.processing_status!="success" else "complete",
            "required_media_count":len(required),"covered_media_count":len(covered),
            "unresolved_artifacts":unresolved,"enrichment_status":enriched.processing_status}

    def input_digest(self, enriched: EnrichedMaterial) -> str:
        return self._input_digest(enriched)[0]

    def load_resumable(self, enriched: EnrichedMaterial, output_dir: Path) -> MaterialAnalysisResult | None:
        path = Path(output_dir) / f"{enriched.material_id}.json"
        if not path.is_file(): return None
        try:
            result = MaterialAnalysisResult.model_validate_json(path.read_text(encoding="utf-8"))
            if result.metadata.input_digest == self.input_digest(enriched) and result.metadata.status == "success":
                return result
        except (OSError, ValueError, ValidationError):
            return None
        return None

    def analyze(self, enriched: EnrichedMaterial, *, force: bool = False,
                deadline: float | None = None) -> MaterialAnalysisResult:
        started = time.perf_counter()
        started_at = datetime.now(timezone.utc)
        material_deadline = min(deadline or float("inf"), started + self.analysis_config.per_material_seconds)
        input_digest, segments, media_description, warnings, content = self._input_digest(enriched)
        source_ids = list(dict.fromkeys(enriched.original_envelope.get("source_ids") or enriched.source_ids))
        prompt_material = content + ("\n\n" + media_description if media_description else "")
        completeness = self._input_completeness(enriched)
        operations: list[AIOperationResult] = []
        operation_errors: list[str] = []
        semantic_issues: list[str] = []
        attempted_indices: list[int] = []
        processed_indices: list[int] = []
        failed_indices: list[int] = []
        attempted_refs: list[EvidenceReference] = []
        chunk_payloads: list[AnalysisPayload] = []
        all_chunks: list[_Chunk] = []
        selected_chunks: list[_Chunk] = []
        payload: AnalysisPayload | None = None
        aggregate_failed = False
        status: Literal["success", "partial", "failed", "insufficient_content"]

        if len(_norm(prompt_material)) < self.analysis_config.minimum_content_chars:
            status = "insufficient_content"
            warnings.append("insufficient_educational_content_to_analyze")
        else:
            all_chunks = self._chunks(segments)
            selected_chunks, _selection_skips = self._select_chunks(all_chunks)
            for chunk in selected_chunks:
                if time.monotonic() >= material_deadline:
                    warnings.append("analysis_budget_exhausted_before_chunk")
                    break
                attempted_indices.append(chunk.index)
                attempted_refs.extend(chunk.evidence)
                template_name = "short.txt" if len(all_chunks) == 1 else "long_chunk.txt"
                vision_in_chunk = any(ref.kind == "vision" for ref in chunk.evidence)
                if media_description and not vision_in_chunk:
                    # Vision segments already participate in the sampled source context;
                    # do not append the same potentially large prose to every chunk.
                    extra_media = "(existing Vision description is another sourced context segment)"
                else:
                    extra_media = "(included in the sourced context above)" if vision_in_chunk else "(no separate media description)"
                prompt = _load_prompt(template_name).format(
                    content=chunk.text,
                    media_description=extra_media,
                    examples=_load_prompt("examples.txt"),
                    lesson_types=", ".join(self.analysis_config.lesson_types),
                )
                try:
                    operation = self._call(
                        prompt,
                        operation_type="material_analysis" if len(all_chunks) == 1 else "material_analysis_chunk",
                        material_id=enriched.material_id,
                        source_ids=source_ids,
                        evidence=list(chunk.evidence),
                        input_digest=input_digest,
                        context={"chunk_index": chunk.index, "chunks_total": len(all_chunks),
                                 "source_indices": list(chunk.source_indices),
                                 "chunk_text_digest": _sha(chunk.text)},
                        deadline=deadline,
                        force=force,
                    )
                except Exception as exc:
                    failed_indices.append(chunk.index)
                    message=f"analysis_chunk_{chunk.index}_exception:{type(exc).__name__}:{exc}"
                    warnings.append(message); operation_errors.append(message)
                    continue
                operations.append(operation)
                if time.monotonic() >= material_deadline:
                    warnings.append("per_material_budget_exceeded_during_backend_operation")
                if operation.status == "success" and operation.structured_result is not None:
                    try:
                        parsed, semantic_warnings = self._validate_semantics(
                            AnalysisPayload.model_validate(operation.structured_result))
                        chunk_payloads.append(parsed)
                        processed_indices.append(chunk.index)
                        warnings.extend(semantic_warnings)
                        semantic_issues.extend(item for item in semantic_warnings if item in {
                            "lesson_type_outside_configured_taxonomy",
                            "annotation_repeats_topic_without_explanation",
                            "subject_topic_not_distinguished",
                            "annotation_describes_processing_instead_of_material",
                        })
                    except ValidationError as exc:
                        failed_indices.append(chunk.index)
                        message=f"analysis_chunk_{chunk.index}_validation_failed:{exc}"
                        warnings.append(message); operation_errors.append(message)
                else:
                    failed_indices.append(chunk.index)
                    reasons=operation.errors or [f"analysis_operation_{operation.status}"]
                    warnings.extend(reasons); operation_errors.extend(reasons)

            if len(all_chunks) == 1 and chunk_payloads:
                payload=chunk_payloads[0]
            elif len(chunk_payloads) >= 2 and time.monotonic() < material_deadline:
                compact=[{"chunk":chunk_index, **result.model_dump(mode="json")}
                         for chunk_index, result in zip(processed_indices, chunk_payloads)]
                aggregate_json=json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
                aggregate_limit=min(self.analysis_config.max_aggregate_chars,
                    self._prompt_context_budget_chars()-len(_load_prompt("aggregate.txt"))-200)
                if len(aggregate_json) <= aggregate_limit:
                    refs=_unique_evidence(attempted_refs)
                    aggregate_prompt=_load_prompt("aggregate.txt").format(chunk_results=aggregate_json)
                    try:
                        operation=self._call(
                            aggregate_prompt,
                            operation_type="material_analysis_aggregate",
                            material_id=enriched.material_id,
                            source_ids=source_ids,
                            evidence=refs,
                            input_digest=input_digest,
                            context={"chunk_results_digest":_sha(compact),
                                     "chunks_total":len(all_chunks),
                                     "context_budget_chars":aggregate_limit},
                            deadline=deadline,
                            force=force,
                        )
                        operations.append(operation)
                        attempted_refs.extend(refs)
                        if operation.status == "success" and operation.structured_result is not None:
                            try:
                                payload, semantic_warnings=self._validate_semantics(
                                    AnalysisPayload.model_validate(operation.structured_result))
                                warnings.extend(semantic_warnings)
                                semantic_issues.extend(item for item in semantic_warnings if item in {
                                    "lesson_type_outside_configured_taxonomy",
                                    "annotation_repeats_topic_without_explanation",
                                    "subject_topic_not_distinguished",
                                    "annotation_describes_processing_instead_of_material",
                                })
                            except ValidationError as exc:
                                aggregate_failed=True
                                message=f"analysis_aggregate_validation_failed:{exc}"
                                warnings.append(message); operation_errors.append(message)
                        else:
                            aggregate_failed=True
                            reasons=operation.errors or [f"analysis_aggregate_{operation.status}"]
                            warnings.extend(reasons); operation_errors.extend(reasons)
                    except Exception as exc:
                        aggregate_failed=True
                        message=f"analysis_aggregate_exception:{type(exc).__name__}:{exc}"
                        warnings.append(message); operation_errors.append(message)
                else:
                    aggregate_failed=True
                    warnings.append("aggregate_input_exceeds_context_budget")
            elif chunk_payloads:
                aggregate_failed=True
                warnings.append("aggregation_skipped_due_to_budget_or_single_selected_chunk")

            if payload is None and chunk_payloads:
                # Preserve useful, already validated chunk results when aggregation fails.
                payload=chunk_payloads[0].model_copy(update={
                    "key_concepts":_unique([value for item in chunk_payloads for value in item.key_concepts])[:12],
                    "prerequisites":self._dedupe_statements([value for item in chunk_payloads for value in item.prerequisites])[:8],
                    "learning_outcomes":self._dedupe_statements([value for item in chunk_payloads for value in item.learning_outcomes])[:8],
                    "annotation":" ".join(_unique([item.annotation for item in chunk_payloads]))[:400],
                })
                warnings.append("aggregation_not_completed; partial deterministic merge used")

            if payload is None:
                status="failed" if failed_indices and not processed_indices else "partial"
            else:
                status="success"

        if payload is None:
            payload=AnalysisPayload.model_construct(subject="unknown", topic="unknown", annotation="",
                lesson_type="unknown", key_concepts=[], prerequisites=[], learning_outcomes=[], difficulty="unknown")
        annotation_replaced=False
        annotation_support=_annotation_source_overlap(payload.annotation,content+" "+media_description)
        annotation_needs_review=False
        processing_annotation=bool(_PROCESS_ANNOTATION.search(payload.annotation))
        if processing_annotation or annotation_support<0.25:
            source_annotation=_extractive_annotation(content)
            if source_annotation:
                payload=payload.model_copy(update={"annotation":source_annotation})
                annotation_replaced=True
                reason="processing_description" if processing_annotation else "low_lexical_source_overlap"
                annotation_needs_review=not processing_annotation
                warnings.append("annotation_replaced_with_extractive_source_summary")
                warnings.append(f"annotation_replaced_with_extractive_source_summary:{reason}")
            else:
                annotation_needs_review=True
                warnings.append("annotation_source_support_not_established; manual_review_required")
                semantic_issues.append("annotation_source_support_not_established")
        normalized_source = _norm(content + " " + media_description)
        normalized_subject = _norm(payload.subject)
        subject_basis=payload.subject_basis
        evidence_is_present=bool(payload.subject_evidence and _norm(payload.subject_evidence) in normalized_source)
        if subject_basis=="explicit" and normalized_subject not in normalized_source:
            subject_basis="insufficient"
            warnings.append("subject_claimed_explicit_but_not_found_in_source")
        if subject_basis=="semantically_supported" and not evidence_is_present:
            subject_basis="ambiguous"
            warnings.append("semantic_subject_evidence_not_located_in_source")
        subject_unmentioned=subject_basis!="explicit" and normalized_subject not in {"", "unknown"}
        subject_classification={"value":payload.subject if subject_basis in {"explicit","semantically_supported"} else "unknown",
            "basis":subject_basis,"explicit_in_source":subject_basis=="explicit",
            "evidence":payload.subject_evidence if evidence_is_present else None,
            "alternatives":payload.subject_alternatives,
            "requires_manual_review":subject_basis in {"semantically_supported","ambiguous","insufficient"}}
        if subject_basis in {"ambiguous","insufficient"}:
            if subject_unmentioned:
                warnings.append("subject_not_explicitly_named_in_source; manual_review_required")
                warnings.append(f"unverified_subject_proposal:{payload.subject}")
            payload=payload.model_copy(update={"subject":"unknown"})
        elif subject_basis=="semantically_supported":
            warnings.append("subject_semantically_inferred_from_source; manual_review_required")
        lesson_types={item.casefold():item for item in self.analysis_config.lesson_types}
        lesson_type=lesson_types.get(payload.lesson_type.casefold(), "unknown")
        if lesson_type == "unknown" and payload.lesson_type.casefold() != "unknown":
            message="lesson_type_outside_configured_taxonomy"
            warnings.append(message); semantic_issues.append(message)

        total_chunks=len(all_chunks)
        attempted_set=set(attempted_indices)
        skipped_indices=[item.index for item in all_chunks if item.index not in attempted_set]
        processed_set=set(processed_indices)
        total_unique_content_chars=sum(len(item.text) for item in segments if item.in_content)
        processed_content_chars=sum(item.content_chars for item in selected_chunks if item.index in processed_set)
        coverage_by_chunks=len(processed_indices)/total_chunks if total_chunks else 0.0
        coverage_by_chars=processed_content_chars/total_unique_content_chars if total_unique_content_chars else 0.0
        chunking={
            "chunks_total":total_chunks,
            "chunks_selected":len(selected_chunks),
            "chunks_attempted":len(attempted_indices),
            "chunks_processed":len(processed_indices),
            "chunks_failed":len(failed_indices),
            "chunks_skipped":len(skipped_indices),
            "coverage_by_chunks":coverage_by_chunks,
            "coverage_by_chars":coverage_by_chars,
            "coverage":coverage_by_chunks,
            "total_unique_content_chars":total_unique_content_chars,
            "processed_content_chars":processed_content_chars,
            "chunk_chars":self._effective_context_chars(),
            "configured_chunk_chars":self.analysis_config.chunk_chars,
            "max_chunks":self.analysis_config.max_chunks,
            "selection_strategy":"stratified_importance_v1",
            "selected_indices":[item.index for item in selected_chunks],
            "attempted_indices":attempted_indices,
            "processed_indices":processed_indices,
            "failed_indices":failed_indices,
            "skipped_indices":skipped_indices,
            "source_indices_by_chunk":{str(item.index):list(item.source_indices) for item in all_chunks},
        }
        if status != "insufficient_content":
            incomplete=(chunking["chunks_skipped"]>0 or chunking["chunks_failed"]>0
                or completeness["status"]=="partial" or enriched.processing_status!="success"
                or bool(semantic_issues) or bool(operation_errors) or aggregate_failed)
            provenance_warnings=[warning for warning in warnings
                if warning.startswith("provenance_unavailable_or_ambiguous:")
                or warning.startswith("ambiguous_source_")]
            if content and (not any(segment.evidence for segment in segments if segment.in_content)
                            or provenance_warnings):
                if not any(warning == "content_has_missing_or_ambiguous_provenance" for warning in warnings):
                    warnings.append("content_has_missing_or_ambiguous_provenance")
                incomplete=True
            if incomplete and status != "failed":
                status="partial"

        record=AnalyticalRecord(
            id=enriched.material_id,
            subject=payload.subject or "unknown",
            topic=payload.topic or "unknown",
            content=content,
            annotation=payload.annotation,
            media_description=media_description,
            lesson_type=lesson_type,
            key_concepts=payload.key_concepts,
            prerequisites=[item.text for item in payload.prerequisites],
            learning_outcomes=[item.text for item in payload.learning_outcomes],
            difficulty=payload.difficulty,
            moderation_status="pending", moderation_score=None,
            previous_ids=[], next_ids=[], is_generated=False,
        )
        content_provenance=_unique_evidence([ref for item in segments if item.in_content for ref in item.evidence])
        context_considered=_unique_evidence(attempted_refs)
        now=datetime.now(timezone.utc)
        current=[item for item in operations if not item.usage_is_historical]
        historical=[item for item in operations if item.usage_is_historical]
        tokens_current=sum(int((item.usage or {}).get("prompt_eval_count",0) or 0)
                           +int((item.usage or {}).get("eval_count",0) or 0) for item in current)
        tokens_historical=sum(int((item.usage or {}).get("prompt_eval_count",0) or 0)
                              +int((item.usage or {}).get("eval_count",0) or 0) for item in historical)
        metrics={
            "duration_seconds":time.perf_counter()-started,
            "model_duration_seconds_current":sum(item.model_duration_seconds or 0 for item in current),
            "model_calls_current":sum(item.model_call_count for item in current),
            "tokens_current":tokens_current,
            "tokens_from_cached_operations_historical":tokens_historical,
            "cache_hits":sum(item.cache_status=="hit" for item in operations),
            "cache_misses":sum(item.cache_status=="miss" for item in operations),
            "input_chars":len(prompt_material),
            "coverage_by_chunks":coverage_by_chunks,
            "coverage_by_chars":coverage_by_chars,
            "coverage":coverage_by_chunks,
        }
        metadata=AnalysisMetadata(
            material_id=enriched.material_id,
            source_ids=source_ids,
            input_digest=input_digest,
            model=self.model,
            model_digest=next((item.model_digest for item in operations if item.model_digest),None),
            status=status,
            structural_validation_status="passed" if operations and all(item.status=="success" for item in operations) else ("failed" if operations else "not_evaluated"),
            semantic_quality_status="manual_review_required" if annotation_replaced or annotation_needs_review or subject_unmentioned else "not_manually_reviewed",
            content_provenance=content_provenance,
            context_considered=context_considered,
            evidence_reference_integrity="passed" if content_provenance or context_considered else "not_evaluated",
            completeness=completeness,
            field_level_support_status="manual_review_required" if subject_unmentioned else "not_evaluated",
            subject_classification=subject_classification,
            explicit_and_inferred={"prerequisites":payload.prerequisites,"learning_outcomes":payload.learning_outcomes},
            operations=operations,
            chunking=chunking,
            metrics=metrics,
            started_at=started_at,
            finished_at=now,
            duration_seconds=time.perf_counter()-started,
            errors=list(enriched.errors)+operation_errors+[error for item in operations for error in item.errors],
            warnings=list(dict.fromkeys(warnings+enriched.warnings)),
        )
        result=MaterialAnalysisResult(record=record,metadata=metadata)
        evidence_errors=validate_evidence_references(result,enriched)
        if evidence_errors:
            metadata=metadata.model_copy(update={
                "evidence_reference_integrity":"failed",
                "warnings":list(dict.fromkeys(metadata.warnings+evidence_errors)),
                "status":"partial" if status!="failed" else status,
            })
            result=MaterialAnalysisResult(record=record,metadata=metadata)
        elif not (content_provenance or context_considered):
            metadata=metadata.model_copy(update={"evidence_reference_integrity":"not_evaluated"})
            result=MaterialAnalysisResult(record=record,metadata=metadata)
        return result


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_result(result: MaterialAnalysisResult, output_dir: Path) -> Path:
    path = Path(output_dir) / f"{result.record.id}.json"
    _atomic_write(path, result.model_dump_json(indent=2))
    return path


def export_results(results: list[MaterialAnalysisResult], output_dir: Path,
                   *, run_summary: dict[str, Any] | None = None) -> dict[str, Path]:
    destination = Path(output_dir); destination.mkdir(parents=True, exist_ok=True)
    records = [item.record.model_dump(mode="json") for item in results]
    aggregate = {"schema_version": ANALYSIS_SCHEMA_VERSION, "run_summary": run_summary or {},
                 "results": [item.model_dump(mode="json") for item in results]}
    json_path = destination / "analysis.json"
    jsonl_path = destination / "analysis.jsonl"
    csv_path = destination / "analysis.csv"
    _atomic_write(json_path, json.dumps(aggregate, ensure_ascii=False, indent=2))
    _atomic_write(jsonl_path, "".join(json.dumps(item.model_dump(mode="json"), ensure_ascii=False) + "\n" for item in results))
    fields = list(AnalyticalRecord.model_fields)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8-sig", newline="", dir=destination,
                                     prefix=".analysis.", suffix=".tmp", delete=False) as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for item in results:
            row = item.record.model_dump(mode="json")
            for name in ("key_concepts", "prerequisites", "learning_outcomes", "previous_ids", "next_ids"):
                row[name] = json.dumps(row[name], ensure_ascii=False)
            writer.writerow(row)
        stream.flush(); os.fsync(stream.fileno()); temp_name = stream.name
    os.replace(temp_name, csv_path)
    return {"json": json_path, "jsonl": jsonl_path, "csv": csv_path}
