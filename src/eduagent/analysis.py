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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator, model_validator

from .ai_engine import AIOperationCache, make_provider, structured_operation
from .ai_models import AIOperationResult
from .config import EduAgentConfig
from .multimodal_models import EnrichedMaterial

ANALYZER_VERSION = "material-analysis-v1"
ANALYSIS_SCHEMA_VERSION = "analytical-record-v1"
PROMPT_VERSION = "v3/material-analysis-1"
RULES_VERSION = "material-analysis-rules-v1"
_GENERIC_CONCEPTS = {"это", "данные", "информация", "материал", "тема", "предмет", "знания"}
_UNRESOLVED_DIGEST = object()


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
    moderation_status: Literal["pending", "approved", "rejected"] = "pending"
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
    source_ids = set(enriched.source_ids)
    artifact_ids = {item.get("artifact_id") for item in enriched.original_envelope.get("artifacts", [])}
    errors = []
    for field_name, refs in result.metadata.field_evidence.items():
        for ref in refs:
            if ref.source_id not in source_ids:
                errors.append(f"{field_name}:unknown_source_id:{ref.source_id}")
            if ref.artifact_id and ref.artifact_id not in artifact_ids:
                errors.append(f"{field_name}:unknown_artifact_id:{ref.artifact_id}")
    return errors


@dataclass(frozen=True)
class _Segment:
    text: str
    kind: Literal["text_block", "table", "ocr", "asr", "subtitle", "vision", "source_text"]
    evidence: tuple[EvidenceReference, ...]
    in_content: bool = True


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
    root = Path(__file__).resolve().parents[2] / "prompts" / "v3" / "material_analysis"
    return (root / name).read_text(encoding="utf-8")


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
        if not source_id or source_id not in source_ids:
            return None
        if artifact_id and artifact_id not in artifacts:
            return None
        return EvidenceReference(source_id=source_id, artifact_id=artifact_id, kind=kind,
                                 locator=locator or {}, sha256=sha256)

    def _collect(self, enriched: EnrichedMaterial) -> tuple[list[_Segment], str, list[str]]:
        envelope = enriched.original_envelope
        source_ids = set(envelope.get("source_ids") or enriched.source_ids)
        artifacts = {item.get("artifact_id"): item for item in envelope.get("artifacts", [])}
        warnings: list[str] = []
        segments: list[_Segment] = []

        def append(text: str, kind: str, evidence: EvidenceReference | None, *, in_content: bool = True):
            if not text or not text.strip():
                return
            if evidence is None:
                warnings.append(f"evidence_reference_unavailable:{kind}")
            normalized = _norm(text)
            for existing in segments:
                if _norm(existing.text) == normalized:
                    return
            segments.append(_Segment(text=text.strip(), kind=kind,
                evidence=(evidence,) if evidence is not None else (), in_content=in_content))

        blocks = envelope.get("blocks") or []
        for index, block in enumerate(blocks):
            text = str(block.get("text") or "")
            sid = block.get("source_id")
            if not sid and len(source_ids) == 1:
                sid = next(iter(source_ids))
            ev = self._evidence(source_id=sid, artifact_id=block.get("artifact_id"), kind="text_block",
                locator={key: block[key] for key in ("page", "slide", "sheet", "block_index") if key in block} | {"block_index": index},
                source_ids=source_ids, artifacts=artifacts)
            append(text, "text_block", ev)

        if not segments and enriched.original_text:
            for index, paragraph in enumerate(re.split(r"\n\s*\n", enriched.original_text)):
                sid = next(iter(source_ids), None)
                ev = self._evidence(source_id=sid, artifact_id=None, kind="source_text",
                    locator={"paragraph_index": index}, source_ids=source_ids, artifacts=artifacts)
                append(paragraph, "source_text", ev)
        elif enriched.original_text:
            known = {_norm(s.text) for s in segments}
            for index, paragraph in enumerate(part for part in re.split(r"\n+", enriched.original_text) if part.strip()):
                if _norm(paragraph) in known:continue
                sid = next(iter(source_ids), None)
                ev = self._evidence(source_id=sid, artifact_id=None, kind="source_text",
                    locator={"paragraph_index": index}, source_ids=source_ids, artifacts=artifacts)
                append(paragraph, "source_text", ev)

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
            sid = table.get("source_id") or next(iter(source_ids), None)
            ev = self._evidence(source_id=sid, artifact_id=table.get("artifact_id"), kind="table",
                locator={"table_index": table_index, "name": table.get("name"), "sheet": table.get("sheet"), "page": table.get("page")},
                source_ids=source_ids, artifacts=artifacts)
            append("\n".join(rendered), "table", ev)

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

        content_segments = [item.text for item in segments if item.in_content]
        content = "\n\n".join(content_segments)
        media_description = "\n".join(_unique(media_lines))
        if not media_description and envelope.get("requires_analysis"):
            warnings.append("media_requires_analysis_without_existing_vision_result")
        return segments, media_description, list(dict.fromkeys(warnings))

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

    def _input_digest(self, enriched: EnrichedMaterial) -> tuple[str, list[_Segment], str, list[str]]:
        segments, media_description, warnings = self._collect(enriched)
        # Exclude paths, timestamps, cache state and runtime metrics; hash semantic data and stable provenance.
        prompt_root = Path(__file__).resolve().parents[2] / "prompts" / "v3" / "material_analysis"
        prompt_hashes = {name: hashlib.sha256((prompt_root / name).read_bytes()).hexdigest()
                         for name in ("system.txt", "short.txt", "long_chunk.txt", "aggregate.txt", "examples.txt")}
        candidate_text = "\n".join(item.text for item in segments) + "\n" + media_description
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
            "source_ids": enriched.source_ids,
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
        return _sha(stable), segments, media_description, warnings

    @staticmethod
    def _render_segment(segment: _Segment) -> str:
        refs = "; ".join(f"source={ref.source_id}; artifact={ref.artifact_id or 'none'}; kind={ref.kind}; locator={json.dumps(ref.locator, ensure_ascii=False, sort_keys=True)}"
                          for ref in segment.evidence)
        return f"[source context: {refs}]\n{segment.text}"

    def _chunks(self, segments: list[_Segment]) -> tuple[list[tuple[str, list[EvidenceReference]]], int]:
        limit = self.analysis_config.chunk_chars
        chunks: list[tuple[str, list[EvidenceReference]]] = []
        current: list[str] = []
        refs: list[EvidenceReference] = []
        length = 0

        def flush():
            nonlocal current, refs, length
            if current:
                chunks.append(("\n\n".join(current), _unique_evidence(refs)))
            current, refs, length = [], [], 0

        for segment in segments:
            rendered = self._render_segment(segment)
            # Keep source structures intact when possible; split oversized blocks at sentence/word boundaries.
            parts = [rendered]
            if len(rendered) > limit:
                body = segment.text
                sentences = re.split(r"(?<=[.!?。؟])\s+|\n+", body)
                parts = []
                body_part = ""
                for sentence in sentences:
                    if len(sentence) > limit // 2:
                        words = sentence.split()
                        fragments: list[str] = []
                        frag = ""
                        for word in words:
                            if frag and len(frag) + len(word) + 1 > limit // 2:
                                fragments.append(frag); frag = word
                            else: frag = f"{frag} {word}".strip()
                        if frag: fragments.append(frag)
                        sentence_parts = fragments
                    else: sentence_parts = [sentence]
                    for sentence_part in sentence_parts:
                        candidate = f"{body_part} {sentence_part}".strip()
                        if body_part and len(candidate) > limit // 2:
                            parts.append(f"[source context: {self._render_segment(segment).splitlines()[0]}]\n{body_part}")
                            body_part = sentence_part
                        else: body_part = candidate
                if body_part: parts.append(f"[source context: {self._render_segment(segment).splitlines()[0]}]\n{body_part}")
            for part in parts:
                if current and length + len(part) + 2 > limit:
                    flush()
                current.append(part); refs.extend(segment.evidence); length += len(part) + 2
        flush()
        allowed = self.analysis_config.max_chunks
        return chunks[:allowed], max(0, len(chunks) - allowed)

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
                                                          "reserve_context_tokens": self.analysis_config.reserve_context_tokens}, **context},
            material_id=material_id, source_ids=source_ids, artifact_ids=artifact_ids,
            provenance={"material_id": material_id, "input_digest": input_digest,
                        "evidence_refs": [ref.model_dump(mode="json") for ref in evidence]},
            force=force, prompt_version=PROMPT_VERSION, schema_version=ANALYSIS_SCHEMA_VERSION,
            deadline=deadline)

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
        started = time.perf_counter(); started_at = datetime.now(timezone.utc)
        material_deadline = min(deadline or float("inf"), started + self.analysis_config.per_material_seconds)
        input_digest, segments, media_description, warnings = self._input_digest(enriched)
        source_ids = list(dict.fromkeys(enriched.source_ids))
        content = "\n\n".join(segment.text for segment in segments if segment.in_content)
        analysis_segments = list(segments)
        prompt_material = content
        if media_description:
            prompt_material += "\n\n[Existing Vision descriptions; do not infer beyond them]\n" + media_description
        payload: AnalysisPayload | None = None
        operations: list[AIOperationResult] = []
        chunking: dict[str, Any] = {"chunks_total": 0, "chunks_processed": 0, "chunks_skipped": 0,
                                    "chunk_chars": self.analysis_config.chunk_chars,
                                    "max_chunks": self.analysis_config.max_chunks,
                                    "coverage": 0.0}
        chunk_refs: list[list[EvidenceReference]] = []
        skipped_by_budget = 0
        if len(_norm(prompt_material)) < self.analysis_config.minimum_content_chars:
            warnings.append("insufficient_educational_content_to_analyze")
            status: Literal["success", "partial", "failed", "insufficient_content"] = "insufficient_content"
        else:
            chunks, truncated_count = self._chunks(analysis_segments)
            # Vision prose is context for visual-only materials; add it as one sourced segment.
            if media_description and not any(segment.kind == "vision" for segment in analysis_segments):
                vision_refs = [ref for segment in segments if segment.kind == "vision" for ref in segment.evidence]
                if vision_refs:
                    extra = _Segment(media_description, "vision", tuple(vision_refs), False)
                    chunks, truncated_count = self._chunks(analysis_segments + [extra])
            chunking["chunks_total"] = len(chunks) + truncated_count
            chunking["chunks_skipped"] = truncated_count
            chunk_payloads: list[AnalysisPayload] = []
            for index, (chunk_text, refs) in enumerate(chunks):
                if time.monotonic() >= material_deadline:
                    skipped_by_budget = len(chunks) - index
                    chunking["chunks_skipped"] += skipped_by_budget
                    warnings.append("analysis_budget_exhausted_before_chunk")
                    break
                filename = "short.txt" if len(chunks) == 1 else "long_chunk.txt"
                template = _load_prompt(filename)
                vision_in_chunk = any(ref.kind == "vision" for ref in refs)
                extra_media = "(included in the sourced context above)" if vision_in_chunk else (media_description or "(no separate media description)")
                prompt = template.format(content=chunk_text, media_description=extra_media,
                                         examples=_load_prompt("examples.txt"),
                                         lesson_types=", ".join(self.analysis_config.lesson_types))
                operation = self._call(prompt, operation_type="material_analysis" if len(chunks) == 1 else "material_analysis_chunk",
                    material_id=enriched.material_id, source_ids=source_ids, evidence=refs,
                    input_digest=input_digest, context={"chunk_index": index, "chunks_total": len(chunks),
                        "chunk_text_digest": _sha(chunk_text)}, deadline=deadline, force=force)
                operations.append(operation)
                if time.monotonic() >= material_deadline:
                    warnings.append("per_material_budget_exceeded_during_backend_operation")
                if operation.status == "success" and operation.structured_result is not None:
                    try:
                        parsed, semantic_warnings = self._validate_semantics(AnalysisPayload.model_validate(operation.structured_result))
                        chunk_payloads.append(parsed); chunk_refs.append(refs); warnings.extend(semantic_warnings)
                        chunking["chunks_processed"] += 1
                    except ValidationError as exc:
                        warnings.append(f"analysis_semantic_validation_failed:{exc}")
                else:
                    warnings.extend(operation.errors or [f"analysis_operation_{operation.status}"])
            if len(chunks) == 1 and chunk_payloads:
                payload = chunk_payloads[0]
                status = "success" if not warnings and enriched.processing_status == "success" else "partial"
            elif len(chunk_payloads) >= 2 and time.monotonic() < material_deadline:
                compact = [{"chunk": index, **value.model_dump(mode="json")}
                           for index, value in enumerate(chunk_payloads)]
                aggregate_json = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
                aggregate_limit = min(self.analysis_config.max_aggregate_chars, self.config.ai.max_input_chars - 1024)
                if len(aggregate_json) <= aggregate_limit:
                    prompt = _load_prompt("aggregate.txt").format(chunk_results=aggregate_json)
                    refs = _unique_evidence([ref for items in chunk_refs for ref in items])
                    operation = self._call(prompt, operation_type="material_analysis_aggregate",
                        material_id=enriched.material_id, source_ids=source_ids, evidence=refs,
                        input_digest=input_digest, context={"chunk_results_digest": _sha(compact),
                            "chunks_total": len(chunks)}, deadline=deadline, force=force)
                    operations.append(operation)
                    if time.monotonic() >= material_deadline:
                        warnings.append("per_material_budget_exceeded_during_aggregation")
                    if operation.status == "success" and operation.structured_result is not None:
                        try:
                            payload, semantic_warnings = self._validate_semantics(AnalysisPayload.model_validate(operation.structured_result))
                            warnings.extend(semantic_warnings)
                        except ValidationError as exc:
                            warnings.append(f"analysis_aggregate_validation_failed:{exc}")
                    else:
                        warnings.extend(operation.errors or [f"analysis_aggregate_{operation.status}"])
                else:
                    warnings.append("aggregate_input_exceeds_configured_context_limit")
            elif chunk_payloads:
                # Partial deterministic fallback only combines returned model fields; it does not invent semantics.
                payload = chunk_payloads[0].model_copy(update={
                    "key_concepts": _unique([concept for part in chunk_payloads for concept in part.key_concepts])[:12],
                    "prerequisites": self._dedupe_statements([item for part in chunk_payloads for item in part.prerequisites])[:8],
                    "learning_outcomes": self._dedupe_statements([item for part in chunk_payloads for item in part.learning_outcomes])[:8],
                    "annotation": " ".join(_unique([part.annotation for part in chunk_payloads]))[:400],
                })
                warnings.append("aggregation_not_completed; partial deterministic merge used")
            if payload is None:
                status = "partial" if chunking["chunks_skipped"] or skipped_by_budget else ("failed" if not chunk_payloads else "partial")
            elif (chunking["chunks_skipped"] or skipped_by_budget or len(chunk_payloads) < len(chunks)
                  or enriched.processing_status != "success" or any(item.errors for item in operations)):
                status = "partial"
            else:
                status = "partial" if warnings else "success"

        if payload is None:
            payload = AnalysisPayload.model_construct(subject="unknown", topic="unknown", annotation="",
                lesson_type="unknown", key_concepts=[], prerequisites=[], learning_outcomes=[], difficulty="unknown")
        valid_lesson_types = {item.casefold(): item for item in self.analysis_config.lesson_types}
        lesson_type = valid_lesson_types.get(payload.lesson_type.casefold(), "unknown")
        if lesson_type == "unknown" and payload.lesson_type.casefold() != "unknown":
            warnings.append("lesson_type_outside_configured_taxonomy")

        # Evidence only covers chunks that returned validated payloads; skipped/failed
        # input blocks must not be presented as evidence used by the analytical fields.
        all_evidence = _unique_evidence([ref for refs in chunk_refs for ref in refs])
        field_evidence: dict[str, list[EvidenceReference]] = {}
        selected_fields = {"subject": payload.subject, "topic": payload.topic, "annotation": payload.annotation,
            "lesson_type": payload.lesson_type, "key_concepts": payload.key_concepts,
            "prerequisites": payload.prerequisites, "learning_outcomes": payload.learning_outcomes,
            "difficulty": payload.difficulty, "media_description": media_description}
        for field_name, value in selected_fields.items():
            if value and value not in ("unknown", [], ""):
                field_evidence[field_name] = all_evidence
        content_evidence = _unique_evidence([ref for segment in segments if segment.in_content for ref in segment.evidence])
        if content and content_evidence:
            field_evidence["content"] = content_evidence
        vision_evidence = _unique_evidence([ref for segment in segments if segment.kind == "vision" for ref in segment.evidence])
        if media_description and vision_evidence:
            field_evidence["media_description"] = vision_evidence
        evidence_errors = []
        for refs in field_evidence.values():
            for ref in refs:
                if ref.source_id not in source_ids or (ref.artifact_id and ref.artifact_id not in {item.get("artifact_id") for item in enriched.original_envelope.get("artifacts", [])}):
                    evidence_errors.append(f"invalid_evidence_reference:{ref.source_id}:{ref.artifact_id}")
        if evidence_errors:
            warnings.extend(evidence_errors); status = "partial"

        record = AnalyticalRecord(id=enriched.material_id, subject=payload.subject or "unknown",
            topic=payload.topic or "unknown", content=content, annotation=payload.annotation,
            media_description=media_description, lesson_type=lesson_type,
            key_concepts=payload.key_concepts, prerequisites=[item.text for item in payload.prerequisites],
            learning_outcomes=[item.text for item in payload.learning_outcomes], difficulty=payload.difficulty,
            moderation_status="pending", moderation_score=None, previous_ids=[], next_ids=[], is_generated=False)
        now = datetime.now(timezone.utc)
        usage_current = [item for item in operations if not item.usage_is_historical]
        usage_historical = [item for item in operations if item.usage_is_historical]
        tokens_current = sum(int((item.usage or {}).get("prompt_eval_count", 0) or 0) +
                             int((item.usage or {}).get("eval_count", 0) or 0) for item in usage_current)
        tokens_historical = sum(int((item.usage or {}).get("prompt_eval_count", 0) or 0) +
                                int((item.usage or {}).get("eval_count", 0) or 0) for item in usage_historical)
        model_calls = sum(item.model_call_count for item in operations if not item.usage_is_historical)
        metrics = {"duration_seconds": time.perf_counter() - started,
            "model_duration_seconds_current": sum(item.model_duration_seconds or 0 for item in usage_current),
            "model_calls_current": model_calls, "tokens_current": tokens_current,
            "tokens_from_cached_operations_historical": tokens_historical,
            "cache_hits": sum(item.cache_status == "hit" for item in operations),
            "cache_misses": sum(item.cache_status == "miss" for item in operations),
            "input_chars": len(prompt_material), "chunk_count": chunking["chunks_total"],
            "coverage": chunking["chunks_processed"] / chunking["chunks_total"] if chunking["chunks_total"] else 0.0}
        errors = list(enriched.errors) + [error for operation in operations for error in operation.errors]
        metadata = AnalysisMetadata(material_id=enriched.material_id, source_ids=source_ids,
            input_digest=input_digest, model=self.model, model_digest=next((item.model_digest for item in operations if item.model_digest), None),
            status=status, structural_validation_status="passed" if operations and all(item.status == "success" for item in operations) else ("failed" if operations else "not_evaluated"),
            field_evidence=field_evidence, explicit_and_inferred={
                "prerequisites": payload.prerequisites, "learning_outcomes": payload.learning_outcomes},
            operations=operations, chunking=chunking, metrics=metrics, started_at=started_at,
            finished_at=now, duration_seconds=time.perf_counter() - started, errors=errors,
            warnings=list(dict.fromkeys(warnings + enriched.warnings)))
        return MaterialAnalysisResult(record=record, metadata=metadata)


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
