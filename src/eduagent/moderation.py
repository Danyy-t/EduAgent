"""Local, policy-grounded moderation with auditable evidence and decisions."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .ai_engine import AIOperationCache, make_provider, structured_operation
from .ai_models import AIOperationResult
from .analysis import AnalyticalRecord, MaterialAnalysisResult
from .config import EduAgentConfig
from .extractors.registry import ExtractorRegistry
from .inventory import sha256_file
from .models import SourceFile
from .multimodal_cache import OperationCache
from .multimodal_models import EnrichedMaterial

POLICY_SCHEMA_VERSION = "moderation-policy-v1"
MODERATION_SCHEMA_VERSION = "moderation-result-v1"
POLICY_PROMPT_VERSION = "v1/moderation-policy-extraction"
MODERATION_PROMPT_VERSION = "v1/methodological-moderation"
MODERATION_ANALYZER_VERSION = "methodological-moderation-v1"
UNKNOWN_CRITERION_POLICY = "needs_review"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PolicyCriterion(StrictModel):
    criterion_id: str
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=2, max_length=1000)
    original_wording: str = Field(min_length=2, max_length=1200)
    kind: Literal["mandatory", "recommendation", "preference", "exception", "conditional", "unclear"]
    mandatory: bool | None
    applicability_condition: str | None = None
    verification_method: Literal["semantic", "min_chars", "max_chars", "min_words", "max_words", "human_review"] = "semantic"
    threshold: int | None = Field(default=None, ge=0)
    weight: float | None = Field(default=None, gt=0)
    ambiguous: bool = False
    ambiguity_reason: str | None = None
    source_quote: str = Field(min_length=4, max_length=1000)
    source_quote_verified: bool = False
    source_ref: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def deterministic_rule_is_usable(self):
        deterministic = self.verification_method in {"min_chars", "max_chars", "min_words", "max_words"}
        if deterministic and self.threshold is None:
            raise ValueError("a deterministic length rule requires a numeric threshold")
        if self.kind in {"recommendation", "preference", "exception"} and self.mandatory is True:
            raise ValueError(f"{self.kind} cannot be marked mandatory without an explicit obligation")
        return self


class ModerationPolicy(StrictModel):
    policy_id: str
    schema_version: str = POLICY_SCHEMA_VERSION
    source_digest: str
    source_path: str
    source_text_path: str
    source_text_sha256: str
    criteria: list[PolicyCriterion]
    extraction_status: Literal["success", "partial", "failed", "unavailable"]
    complete: bool
    provenance: list[dict[str, Any]]
    extraction_warnings: list[str] = Field(default_factory=list)
    ambiguity_notes: list[str] = Field(default_factory=list)
    cache_identity: str
    created_at: datetime


class CriterionExtractionDraft(StrictModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=2, max_length=1000)
    kind: Literal["mandatory", "recommendation", "preference", "exception", "conditional", "unclear"]
    mandatory: bool | None
    applicability_condition: str | None = None
    verification_method: Literal["semantic", "min_chars", "max_chars", "min_words", "max_words", "human_review"] = "semantic"
    threshold: int | None = Field(default=None, ge=0)
    weight: float | None = Field(default=None, gt=0)
    ambiguous: bool = False
    ambiguity_reason: str | None = None
    source_quote: str = Field(min_length=4, max_length=1000)


class CriterionExtractionBatch(StrictModel):
    criteria: list[CriterionExtractionDraft] = Field(max_length=100)
    ambiguity_notes: list[str] = Field(default_factory=list, max_length=30)


class EvidenceClaim(StrictModel):
    span_id: str = Field(min_length=1, max_length=80)
    quote: str = Field(min_length=4, max_length=500)


class CriterionEvaluationDraft(StrictModel):
    criterion_id: str
    status: Literal["passed", "failed", "not_applicable", "insufficient_evidence", "ambiguous"]
    rationale: str = Field(min_length=2, max_length=700)
    evidence: list[EvidenceClaim] = Field(default_factory=list, max_length=5)
    absence_after_full_review: bool = False
    violations: list[str] = Field(default_factory=list, max_length=10)
    recommendations: list[str] = Field(default_factory=list, max_length=10)


class CriterionEvaluationBatch(StrictModel):
    evaluations: list[CriterionEvaluationDraft] = Field(max_length=100)


class VerifiedEvidence(StrictModel):
    span_id: str
    source_id: str
    artifact_id: str | None = None
    kind: str
    locator: dict[str, Any] = Field(default_factory=dict)
    quote: str
    quote_verified: Literal[True] = True


class CriterionEvaluation(StrictModel):
    criterion_id: str
    status: Literal["passed", "failed", "not_applicable", "insufficient_evidence", "ambiguous"]
    rationale: str
    evidence: list[VerifiedEvidence] = Field(default_factory=list)
    evidence_basis: Literal["quoted_source", "complete_context_absence", "deterministic_measure", "none"] = "none"
    violations: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    chunks_considered: list[int] = Field(default_factory=list)


class ScoreSummary(StrictModel):
    score: float | None = Field(default=None, ge=0, le=100)
    method: str
    applicable_criteria: int = Field(ge=0)
    checked_criteria: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    unknown: int = Field(ge=0)
    not_applicable: int = Field(ge=0)
    coverage: float = Field(ge=0, le=1)
    weighted: bool


class ManualReview(StrictModel):
    status: Literal["not_reviewed", "reviewed"] = "not_reviewed"
    reviewer: str | None = None
    decision: Literal["approved", "rejected", "needs_review"] | None = None
    notes: str | None = None
    reviewed_at: datetime | None = None


class ModerationResult(StrictModel):
    moderation_id: str
    schema_version: str = MODERATION_SCHEMA_VERSION
    material_id: str
    analysis_digest: str
    policy_digest: str
    status: Literal["success", "partial", "failed", "unavailable"]
    decision: Literal["approved", "rejected", "needs_review"]
    score: float | None = Field(default=None, ge=0, le=100)
    score_summary: ScoreSummary
    evaluations: list[CriterionEvaluation]
    policy_complete: bool
    material_coverage: dict[str, Any]
    provider: str
    model: str
    model_digest: str | None = None
    prompt_version: str = MODERATION_PROMPT_VERSION
    policy_prompt_version: str = POLICY_PROMPT_VERSION
    cache_status: Literal["hit", "miss", "disabled"] = "miss"
    cache_identity: str
    operations: list[AIOperationResult] = Field(default_factory=list)
    duration_seconds: float = Field(ge=0)
    usage: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    manual_review: ManualReview = Field(default_factory=ManualReview)
    created_at: datetime


class PolicyExtractionReport(StrictModel):
    policy: ModerationPolicy
    cache_hit: bool
    duration_seconds: float
    operations: list[AIOperationResult] = Field(default_factory=list)


class _Span(StrictModel):
    span_id: str
    text: str
    source_id: str | None
    artifact_id: str | None = None
    kind: str
    locator: dict[str, Any] = Field(default_factory=dict)


def _sha(data: bytes | str | Any) -> str:
    if isinstance(data, bytes): raw = data
    elif isinstance(data, str): raw = data.encode("utf-8")
    else: raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold(), flags=re.UNICODE))


def _normalized_space(text: str) -> str:
    return re.sub(r"\s+", " ", text, flags=re.UNICODE).strip().casefold()


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _read_prompt(name: str) -> str:
    path = Path(__file__).resolve().parents[2] / "prompts" / "v1" / "moderation" / name
    return path.read_text(encoding="utf-8")


def _stable_id(name: str, quote: str) -> str:
    return "criterion-" + _sha(_norm(name) + "\n" + _norm(quote))[:16]


class MethodologicalModerationAgent:
    """Extract a versioned policy once, then evaluate multiple criteria per request."""

    def __init__(self, config: EduAgentConfig, *, provider=None):
        if not config.moderation.enabled:
            raise ValueError("Methodological moderation is disabled in configuration")
        self.config = config
        self.mcfg = config.moderation
        self.provider = provider or make_provider(config.ai)
        self.model = (self.mcfg.model or config.ai.model_roles.get("methodological_moderation")
                      or config.ai.models.get("default") or config.analysis.model or "")
        if not self.model:
            raise ValueError("Moderation model is not configured")
        self.cache = AIOperationCache(self.mcfg.cache_dir / "operations") if self.mcfg.cache_enabled else None
        self._model_digest_cache: str | None | object = _NOT_RESOLVED

    def _model_digest(self) -> str | None:
        if self._model_digest_cache is _NOT_RESOLVED:
            method = getattr(self.provider, "model_digest", None)
            try: self._model_digest_cache = method(self.model) if callable(method) else None
            except Exception: self._model_digest_cache = None
        return self._model_digest_cache if isinstance(self._model_digest_cache, str) else None

    def _call(self, prompt: str, *, schema: type[BaseModel], operation_type: str,
              cache_context: dict[str, Any], material_id: str | None = None,
              provenance: dict[str, Any] | None = None, deadline: float | None = None,
              force: bool = False) -> AIOperationResult:
        return structured_operation(
            self.provider, prompt, model=self.model, schema=schema,
            system=_read_prompt("system.txt"), operation_type=operation_type,
            cache=self.cache, cache_context=cache_context, material_id=material_id,
            source_ids=list((provenance or {}).get("source_ids", [])),
            artifact_ids=list((provenance or {}).get("artifact_ids", [])),
            provenance=provenance or {}, force=force,
            prompt_version=(POLICY_PROMPT_VERSION if operation_type == "moderation_policy_extract" else MODERATION_PROMPT_VERSION),
            schema_version=POLICY_SCHEMA_VERSION if schema is CriterionExtractionBatch else MODERATION_SCHEMA_VERSION,
            deadline=deadline,
        )

    def _extract_source(self, path: Path, *, force: bool = False) -> tuple[str, str, list[dict[str, Any]], list[str], str, list[dict[str, Any]], str]:
        path = Path(path).expanduser().resolve()
        if not path.is_file(): raise FileNotFoundError(f"Methodology document is unavailable: {path}")
        if path.suffix.casefold() not in {".txt", ".md", ".markdown", ".docx", ".pdf"}:
            raise ValueError(f"Unsupported methodology format: {path.suffix}; supported: TXT, Markdown, DOCX, PDF")
        digest = sha256_file(path)
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        source_id = hashlib.sha256(path.as_uri().encode("utf-8")).hexdigest()[:20]
        source = SourceFile(source_id=source_id, uri=path.as_uri(), local_path=path,
            filename=path.name, media_type=media_type, size_bytes=path.stat().st_size,
            sha256=digest, origin={"role": "methodological_requirements", "path": str(path)})
        handler = ExtractorRegistry().select(path, media_type)
        if handler is None: raise ValueError(f"No document extractor available for {path.suffix}")
        artifact_dir = self.mcfg.output_dir / "policy_artifacts" / digest[:20]
        extracted = handler.extract(source, path, artifact_dir, {
            "max_pdf_pages": self.config.extraction.max_pdf_pages,
            "min_page_text_chars": self.config.extraction.min_page_text_chars,
            "render_pdf_pages": True,
            "max_rows": self.config.extraction.max_rows,
            "max_columns": self.config.extraction.max_columns,
        })
        warnings = list(extracted.warnings)
        text = extracted.text or ""
        blocks = list(extracted.blocks)
        # OCR only rendered pages that the existing PDF extractor identified as scan-like.
        if path.suffix.casefold() == ".pdf":
            from .ocr import TesseractOCR
            ocr = TesseractOCR(self.config.multimodal.ocr,
                cache=OperationCache(self.config.multimodal.cache_dir) if self.config.multimodal.cache_enabled else None)
            page_text={int(block.get("page")):str(block.get("text") or "")
                       for block in blocks if block.get("page") is not None}
            scan_pages={page for page,content in page_text.items()
                        if len(content.strip())<self.config.extraction.min_page_text_chars}
            ocr_parts={}
            for index, artifact in enumerate(extracted.media_files):
                if artifact.get("type") != "page_render": continue
                origin=artifact.get("origin", {})
                page_number=int(origin.get("page",index+1))
                if origin.get("reason")!="scan" and page_number not in scan_pages and page_text:
                    continue
                artifact_path=Path(artifact.get("path", ""))
                artifact_id=f"policy-{digest[:12]}-page-{page_number}"
                result=ocr.recognize(artifact_path, material_id=f"policy-{digest[:16]}", source_id=source_id,
                    artifact_id=artifact_id, root_id=source_id, parent_id=source_id,
                    provenance={"source_path":str(path),"origin":origin}, force=force)
                if result.text.strip():
                    ocr_parts[page_number]=result.text
                    blocks.append({"type":"ocr_page","page":page_number,
                                   "text":result.text,"source_id":source_id,"artifact_id":artifact_id,
                                   "ocr_status":result.status})
                warnings.extend(result.warnings); warnings.extend(result.errors)
            if ocr_parts:
                for page_number,ocr_text in ocr_parts.items():page_text[page_number]=ocr_text
                text="\n\n".join(page_text[page] for page in sorted(page_text)) if page_text else "\n\n".join(ocr_parts.values())
        extraction_status=extracted.status
        if extracted.status in {"failed", "partial"}:
            warnings.extend(extracted.errors)
        provenance=[{"source_id":source_id,"uri":path.as_uri(),"path":str(path),"sha256":digest,
                      "extractor":extracted.extractor,"block_count":len(blocks),
                      "media_artifacts":extracted.media_files}]
        return text.strip(), digest, provenance, list(dict.fromkeys(warnings)), source_id, blocks, extraction_status

    @staticmethod
    def _source_ref(quote: str, blocks: list[dict[str, Any]], source_id: str) -> tuple[bool, dict[str, Any]]:
        q=_normalized_space(quote)
        if not q: return False, {}
        for index, block in enumerate(blocks):
            content=str(block.get("text") or "")
            if q in _normalized_space(content):
                locator={key:block[key] for key in ("page","slide","sheet","block_index") if key in block}
                locator.update({"array_index":index,"kind":block.get("type","text")})
                return True,{"source_id":source_id,"locator":locator}
        return q in _normalized_space(" ".join(str(block.get("text") or "") for block in blocks)), {
            "source_id":source_id,"locator":{"document_text":True}}

    def _policy_cache_identity(self, *, digest: str, path: Path) -> str:
        return _sha({"source_sha256":digest,"model":self.model,"model_digest":self._model_digest(),
            "prompt_version":POLICY_PROMPT_VERSION,"prompt_sha256":_sha(_read_prompt("extract_policy.txt")),
            "schema_version":POLICY_SCHEMA_VERSION,"schema":CriterionExtractionBatch.model_json_schema(),
            "extractor_version":"requirements-extraction-v1","extension":path.suffix.casefold(),
            "max_pdf_pages":self.config.extraction.max_pdf_pages,
            "min_page_text_chars":self.config.extraction.min_page_text_chars,
            "render_pdf_pages":self.config.extraction.render_pdf_pages,
            "ocr":{"enabled":self.config.multimodal.ocr.enabled,"languages":self.config.multimodal.ocr.languages,
                   "preprocess":self.config.multimodal.ocr.preprocess,"scale":self.config.multimodal.ocr.scale},
            "max_policy_chunk_chars":self.mcfg.max_policy_chunk_chars,
            "num_ctx":self.config.ai.num_ctx,"num_predict":self.config.ai.num_predict,
            "reserve_context_tokens":self.mcfg.reserve_context_tokens})

    def _policy_context_budget_chars(self) -> int:
        schema=json.dumps(CriterionExtractionBatch.model_json_schema(),ensure_ascii=False,separators=(",",":"))
        prompt=_read_prompt("extract_policy.txt")
        fixed=len(_read_prompt("system.txt"))+len(schema)+len(prompt.replace("{policy_text}",""))+150
        tokens=max(128,self.config.ai.num_ctx-self.mcfg.reserve_context_tokens-self.config.ai.num_predict)
        return max(100,min(self.config.ai.max_input_chars-fixed,int(tokens*1.5)-fixed))

    @staticmethod
    def _policy_chunks(text: str, limit: int) -> list[str]:
        if not text.strip(): return []
        chunks=[];start=0
        while start<len(text):
            end=min(len(text),start+limit)
            if end<len(text):
                window=text[start:end]
                # Prefer section/paragraph boundaries, with a whitespace fallback.
                boundaries=list(re.finditer(r"\n(?=#{1,6}\s)|\n\s*\n|\n",window))
                if boundaries and boundaries[-1].end()>limit//2:end=start+boundaries[-1].end()
            if end<=start:end=min(len(text),start+limit)
            chunks.append(text[start:end].strip());start=end
        return [chunk for chunk in chunks if chunk]

    @staticmethod
    def _deduplicate_criteria(drafts: list[CriterionExtractionDraft], text: str,
                              blocks: list[dict[str, Any]], source_id: str) -> tuple[list[PolicyCriterion], list[str]]:
        criteria=[];warnings=[];seen={}
        for draft in drafts:
            verified,ref=MethodologicalModerationAgent._source_ref(draft.source_quote,blocks,source_id)
            criterion_id=_stable_id(draft.name,draft.source_quote)
            data=draft.model_dump()
            data["original_wording"]=data["source_quote"]
            if data["kind"] in {"recommendation","preference","exception"} and data["mandatory"] is True:
                data.update({"kind":"unclear","mandatory":None,"ambiguous":True,
                    "ambiguity_reason":"model classified a non-obligation as mandatory"})
                warnings.append(f"mandatory_classification_conflict:{criterion_id}")
            if data["verification_method"] in {"min_chars","max_chars","min_words","max_words"} and data["threshold"] is None:
                data.update({"verification_method":"human_review","ambiguous":True,
                    "ambiguity_reason":"deterministic threshold was not present"})
                warnings.append(f"deterministic_threshold_missing:{criterion_id}")
            criterion=PolicyCriterion(criterion_id=criterion_id,**data,
                source_quote_verified=verified,source_ref=ref)
            key=(_norm(criterion.name),_norm(criterion.applicability_condition or ""),_norm(criterion.source_quote))
            if key in seen:
                prior_index=seen[key]
                prior=criteria[prior_index]
                # Exact duplicate wording is merged; differing obligation/weight data is made explicit.
                if prior.mandatory!=criterion.mandatory or prior.kind!=criterion.kind:
                    criteria[prior_index]=prior.model_copy(update={"mandatory":None,"kind":"unclear",
                        "ambiguous":True,"ambiguity_reason":"contradictory duplicate interpretations in extracted policy"})
                    warnings.append(f"contradictory_policy_interpretation:{criterion.name}")
                elif not prior.source_quote_verified and criterion.source_quote_verified:
                    criteria[prior_index]=prior.model_copy(update={"source_quote_verified":True,"source_ref":criterion.source_ref})
                continue
            seen[key]=len(criteria);criteria.append(criterion)
            if not verified:warnings.append(f"policy_quote_not_found_in_source:{criterion.criterion_id}")
        # Distinct quotations with identical criterion names/conditions can reveal contradictory requirements.
        names={}
        for index,criterion in enumerate(criteria):
            key=(_norm(criterion.name),_norm(criterion.applicability_condition or ""))
            if key not in names:names[key]=[]
            names[key].append(index)
        for indices in names.values():
            mandates={criteria[index].mandatory for index in indices if criteria[index].mandatory is not None}
            if len(indices)>1 and len(mandates)>1:
                for index in indices:
                    criteria[index]=criteria[index].model_copy(update={"mandatory":None,"kind":"unclear",
                        "ambiguous":True,"ambiguity_reason":"contradictory requirements for the same applicability"})
                warnings.append("contradictory_requirements_detected")
        return criteria,list(dict.fromkeys(warnings))

    def extract_policy(self, requirements_path: Path | None = None, *, force: bool = False,
                       deadline: float | None = None) -> PolicyExtractionReport:
        started=time.perf_counter()
        configured_path=requirements_path or self.mcfg.requirements_path or self.config.methodology_path
        path=Path(configured_path).expanduser().resolve() if configured_path is not None else None
        if path is None or not path.is_file():
            reason="No methodology requirements document is configured" if path is None else f"Methodology document is unavailable: {path}"
            identity=_sha({"missing_requirements":str(path) if path else None})
            policy=ModerationPolicy(policy_id="policy-unavailable",source_digest="",source_path=str(path or ""),
                source_text_path="",source_text_sha256="",criteria=[],extraction_status="unavailable",complete=False,
                provenance=[],extraction_warnings=[reason],cache_identity=identity,created_at=datetime.now(timezone.utc))
            return PolicyExtractionReport(policy=policy,cache_hit=False,duration_seconds=time.perf_counter()-started)
        if path.suffix.casefold() not in {".txt", ".md", ".markdown", ".docx", ".pdf"}:
            reason=f"Unsupported methodology format: {path.suffix}; supported: TXT, Markdown, DOCX, PDF"
            identity=_sha({"unsupported_requirements":str(path),"sha256":sha256_file(path)})
            policy=ModerationPolicy(policy_id=f"policy-{identity[:16]}",source_digest=sha256_file(path),
                source_path=str(path),source_text_path="",source_text_sha256="",criteria=[],
                extraction_status="failed",complete=False,provenance=[],extraction_warnings=[reason],
                cache_identity=identity,created_at=datetime.now(timezone.utc))
            return PolicyExtractionReport(policy=policy,cache_hit=False,duration_seconds=time.perf_counter()-started)
        digest=sha256_file(path)
        identity=self._policy_cache_identity(digest=digest,path=path)
        cached_path=self.mcfg.output_dir/"policies"/f"{identity}.json"
        digest_cache_safe=(getattr(self.provider,"provider_name",self.config.ai.provider)!="ollama" or self._model_digest() is not None)
        if self.mcfg.cache_enabled and digest_cache_safe and not force and cached_path.is_file():
            try:
                cached=json.loads(cached_path.read_text(encoding="utf-8"))
                policy=ModerationPolicy.model_validate(cached["policy"])
                source_text_path=Path(policy.source_text_path)
                if (cached.get("cache_identity")==identity and policy.cache_identity==identity
                    and policy.source_digest==digest and source_text_path.is_file()
                    and sha256_file(source_text_path)==policy.source_text_sha256):
                    return PolicyExtractionReport(policy=policy,cache_hit=True,duration_seconds=time.perf_counter()-started)
            except (OSError,ValueError,KeyError,ValidationError):
                pass
        try:
            text,digest,provenance,warnings,source_id,blocks,extractor_status=self._extract_source(path,force=force)
        except Exception as exc:
            source_id=hashlib.sha256(path.as_uri().encode("utf-8")).hexdigest()[:20]
            provenance=[{"source_id":source_id,"uri":path.as_uri(),"path":str(path),"sha256":digest,
                         "role":"methodological_requirements","extraction_error":type(exc).__name__}]
            policy=ModerationPolicy(policy_id=f"policy-{digest[:16]}",source_digest=digest,source_path=str(path),
                source_text_path="",source_text_sha256="",criteria=[],extraction_status="failed",complete=False,
                provenance=provenance,extraction_warnings=[f"requirements_extraction_failed:{type(exc).__name__}:{exc}"],
                cache_identity=identity,created_at=datetime.now(timezone.utc))
            return PolicyExtractionReport(policy=policy,cache_hit=False,duration_seconds=time.perf_counter()-started)
        source_path=Path(provenance[0]["path"])
        if not blocks and text: blocks=[{"type":"document_text","text":text,"source_id":source_id}]
        self.mcfg.output_dir.mkdir(parents=True,exist_ok=True)
        source_text_path=self.mcfg.output_dir/"policy_sources"/f"{digest}.txt"
        source_text_path.parent.mkdir(parents=True,exist_ok=True)
        if not source_text_path.exists() or source_text_path.read_text(encoding="utf-8",errors="replace")!=text:
            source_text_path.write_text(text,encoding="utf-8")
        # Windows text-mode writes normalize LF to CRLF; cache integrity is byte-based.
        source_text_digest=sha256_file(source_text_path)
        if not text.strip():
            policy=ModerationPolicy(policy_id=f"policy-{digest[:16]}",source_digest=digest,source_path=str(path),
                source_text_path=str(source_text_path),source_text_sha256=source_text_digest,criteria=[],
                extraction_status="failed",complete=False,provenance=provenance,
                extraction_warnings=warnings+["methodology_document_has_no_extractable_text"],
                cache_identity=identity,created_at=datetime.now(timezone.utc))
            return PolicyExtractionReport(policy=policy,cache_hit=False,duration_seconds=time.perf_counter()-started)
        operations=[];drafts=[];ambiguity=[];failed=False
        chunk_limit=min(self.mcfg.max_policy_chunk_chars,self._policy_context_budget_chars())
        chunks=self._policy_chunks(text,chunk_limit)
        for index,chunk in enumerate(chunks):
            if deadline is not None and time.monotonic()>=deadline:
                failed=True;warnings.append("policy_extraction_budget_exhausted");break
            prompt=_read_prompt("extract_policy.txt").format(source_id=source_id,chunk_index=index,
                chunks_total=len(chunks),policy_text=chunk)
            prompt_size=len(prompt)+len(_read_prompt("system.txt"))+len(json.dumps(CriterionExtractionBatch.model_json_schema(),ensure_ascii=False))
            if prompt_size>self.config.ai.max_input_chars or prompt_size>int(max(128,self.config.ai.num_ctx-
                    self.mcfg.reserve_context_tokens-self.config.ai.num_predict)*1.5):
                failed=True;warnings.append(f"policy_chunk_{index}_exceeds_effective_context_budget");continue
            operation=self._call(prompt,schema=CriterionExtractionBatch,operation_type="moderation_policy_extract",
                cache_context={"source_digest":digest,"policy_identity":identity,"chunk_index":index,
                    "chunk_sha256":_sha(chunk),"chunks_total":len(chunks)},
                provenance={"source_ids":[source_id],"artifact_ids":[],"source_sha256":digest},
                deadline=deadline,force=force)
            operations.append(operation)
            if operation.status!="success" or operation.structured_result is None:
                failed=True;warnings.extend(operation.errors or [f"policy_chunk_{index}_failed"]);continue
            try:
                batch=CriterionExtractionBatch.model_validate(operation.structured_result)
                drafts.extend(batch.criteria);ambiguity.extend(batch.ambiguity_notes)
            except ValidationError as exc:
                failed=True;warnings.append(f"policy_chunk_{index}_schema_validation_failed:{exc}")
        criteria,quote_warnings=self._deduplicate_criteria(drafts,text,blocks,source_id)
        warnings.extend(quote_warnings)
        if not criteria:warnings.append("no_verifiable_criteria_extracted")
        quote_integrity=bool(criteria) and all(item.source_quote_verified for item in criteria)
        status="success" if extractor_status not in {"failed","partial"} and not failed and quote_integrity and criteria and len(operations)==len(chunks) else (
            "partial" if operations or criteria else "failed")
        complete=status=="success"
        policy=ModerationPolicy(policy_id=f"policy-{digest[:16]}",source_digest=digest,source_path=str(path),
            source_text_path=str(source_text_path),source_text_sha256=source_text_digest,criteria=criteria,
            extraction_status=status,complete=complete,provenance=provenance,
            extraction_warnings=list(dict.fromkeys(warnings)),ambiguity_notes=list(dict.fromkeys(ambiguity)),
            cache_identity=identity,created_at=datetime.now(timezone.utc))
        if self.mcfg.cache_enabled and policy.extraction_status=="success":
            _atomic_json(cached_path,{"cache_identity":identity,"policy":policy.model_dump(mode="json")})
        return PolicyExtractionReport(policy=policy,cache_hit=False,duration_seconds=time.perf_counter()-started,operations=operations)

    def _material_spans(self, analysis: MaterialAnalysisResult, enriched: EnrichedMaterial) -> list[_Span]:
        env=enriched.original_envelope
        source_ids=set(env.get("source_ids") or enriched.source_ids)
        artifacts={item.get("artifact_id"):item for item in env.get("artifacts",[])}
        spans=[]
        def add(text: str, *, sid: str | None, aid: str | None, kind: str, locator: dict[str,Any]):
            if not text or not text.strip():return
            if sid not in source_ids:return
            if aid:
                artifact=artifacts.get(aid)
                if artifact is None or artifact.get("source_id")!=sid:return
            spans.append(_Span(span_id=f"span-{len(spans):04d}",text=text.strip(),source_id=sid,
                artifact_id=aid,kind=kind,locator=locator))
        blocks=env.get("blocks") or []
        for index,block in enumerate(blocks):
            locator={key:block[key] for key in ("page","slide","sheet","block_index") if key in block}
            locator["array_index"]=index
            add(str(block.get("text") or ""),sid=block.get("source_id") or (next(iter(source_ids)) if len(source_ids)==1 else None),
                aid=block.get("artifact_id"),kind="text_block",locator=locator)
        if not blocks and enriched.original_text and len(source_ids)==1:
            sid=next(iter(source_ids))
            for index,paragraph in enumerate(part for part in re.split(r"\n+",enriched.original_text) if part.strip()):
                add(paragraph,sid=sid,aid=None,kind="source_text",locator={"paragraph_index":index})
        for index,table in enumerate(env.get("tables") or []):
            rows=table.get("rows") or table.get("data") or table.get("values") or []
            content="\n".join(" | ".join(str(cell) for cell in row) if isinstance(row,(list,tuple))
                else str(row) for row in rows)
            sid=table.get("source_id") or (next(iter(source_ids)) if len(source_ids)==1 else None)
            add(content,sid=sid,aid=table.get("artifact_id"),kind="table",
                locator={"table_index":index,**{key:table[key] for key in ("page","slide","sheet","name") if key in table}})
        for result in enriched.ocr_results:
            if result.status not in {"success","low_quality"}:continue
            if result.blocks:
                for index,block in enumerate(result.blocks):
                    add(block.text,sid=result.source_id,aid=result.artifact_id,kind="ocr",
                        locator={"block_index":index,"bbox":[block.left,block.top,block.width,block.height]})
            elif result.text:
                add(result.text,sid=result.source_id,aid=result.artifact_id,kind="ocr",locator={"ocr_result_id":result.operation_id})
        for result in enriched.asr_results:
            if result.status not in {"success","low_confidence"}:continue
            if result.segments:
                for index,segment in enumerate(result.segments):
                    add(segment.text,sid=result.source_id,aid=result.artifact_id,kind="asr",
                        locator={"segment_index":index,"start_seconds":segment.start_seconds,"end_seconds":segment.end_seconds})
            elif result.text:
                add(result.text,sid=result.source_id,aid=result.artifact_id,kind="asr",locator={"asr_result_id":result.operation_id})
        for index,cue in enumerate(enriched.subtitles):
            add(str(cue.get("text") or ""),sid=cue.get("source_id") or (next(iter(source_ids)) if len(source_ids)==1 else None),
                aid=cue.get("artifact_id"),kind="subtitle",locator={"cue_index":index,
                    "start_seconds":cue.get("start_seconds"),"end_seconds":cue.get("end_seconds")})
        for result in enriched.vision_results:
            if result.status not in {"success","partial"}:continue
            text="\n".join(part for part in (result.description,result.educational_information) if part.strip())
            add(text,sid=result.source_id,aid=result.artifact_id,kind="vision",locator={"vision_result_id":result.operation_id})
        # Fall back to the exact analytical content only when the envelope lacks blocks;
        # citations still require unambiguous source identity.
        if not spans and analysis.record.content and len(source_ids)==1:
            sid=next(iter(source_ids))
            add(analysis.record.content,sid=sid,aid=None,kind="source_text",locator={"analysis_content_fallback":True})
        return spans

    def _context_budget_chars(self) -> int:
        input_tokens=max(128,self.config.ai.num_ctx-self.mcfg.reserve_context_tokens-self.config.ai.num_predict)
        fixed=len(_read_prompt("system.txt"))+len(CriterionEvaluationBatch.model_json_schema().__repr__())+800
        return max(300,min(self.config.ai.max_input_chars,int(input_tokens*1.5)-fixed))

    def _split_spans(self, spans: list[_Span], max_chars: int) -> list[list[_Span]]:
        parts=[]
        for span in spans:
            text=span.text;start=0
            while start<len(text):
                end=min(len(text),start+max_chars)
                if end<len(text):
                    boundaries=list(re.finditer(r"[.!?。؟](?:\s+|$)|\n+|\s+",text[start:end]))
                    if boundaries and boundaries[-1].end()>max_chars//2:end=start+boundaries[-1].end()
                if end<=start:end=min(len(text),start+max_chars)
                part=span.model_copy(update={"span_id":f"{span.span_id}-{start}","text":text[start:end].strip(),
                    "locator":span.locator|{"char_start":start,"char_end":end}})
                parts.append(part);start=end
        if not parts:return []
        chunks=[];current=[];count=0
        for part in parts:
            if current and count+len(part.text)>max_chars:
                chunks.append(current);current=[];count=0
            current.append(part);count+=len(part.text)
        if current:chunks.append(current)
        return chunks

    def _select_chunks(self, chunks: list[list[_Span]]) -> tuple[list[tuple[int,list[_Span]]],list[int]]:
        if len(chunks)<=self.mcfg.max_chunks:return list(enumerate(chunks)),[]
        cap=self.mcfg.max_chunks
        if cap==1:indices=[(len(chunks)-1)//2]
        else:
            indices={0,len(chunks)-1};slots=cap-2;interior=max(0,len(chunks)-2)
            for slot in range(slots):
                left=1+slot*interior//slots;right=1+(slot+1)*interior//slots-1
                if left<=right:indices.add((left+right)//2)
            indices=sorted(indices)
        selected=[(index,chunks[index]) for index in indices]
        return selected,[index for index in range(len(chunks)) if index not in set(indices)]

    @staticmethod
    def _analysis_context(analysis: MaterialAnalysisResult, enriched: EnrichedMaterial) -> dict[str,Any]:
        # Derived analysis fields are context only. Source citations must refer to source spans.
        return {"subject":analysis.record.subject,"topic":analysis.record.topic,
            "annotation":analysis.record.annotation,"key_concepts":analysis.record.key_concepts,
            "prerequisites":analysis.record.prerequisites,"learning_outcomes":analysis.record.learning_outcomes,
            "difficulty":analysis.record.difficulty,"media_description":analysis.record.media_description,
            "analysis_status":analysis.metadata.status,"completeness":analysis.metadata.completeness,
            "enrichment_status":enriched.processing_status,"enrichment_warnings":enriched.warnings}

    @staticmethod
    def _verify_claims(draft: CriterionEvaluationDraft, context: list[_Span]) -> tuple[list[VerifiedEvidence], bool]:
        by_id={span.span_id:span for span in context};verified=[];invalid=False
        for claim in draft.evidence:
            span=by_id.get(claim.span_id)
            if span is None or span.source_id is None or _normalized_space(claim.quote) not in _normalized_space(span.text):
                invalid=True;continue
            verified.append(VerifiedEvidence(span_id=span.span_id,source_id=span.source_id,
                artifact_id=span.artifact_id,kind=span.kind,locator=span.locator,quote=claim.quote))
        return verified,invalid

    def _deterministic_evaluation(self, criterion: PolicyCriterion, record: AnalyticalRecord,
                                  *, complete_input: bool = True) -> CriterionEvaluation | None:
        method=criterion.verification_method
        if method not in {"min_chars","max_chars","min_words","max_words"}:return None
        if criterion.threshold is None or not criterion.source_quote_verified:
            return CriterionEvaluation(criterion_id=criterion.criterion_id,status="insufficient_evidence",
                rationale="Правило нельзя выполнить детерминированно: отсутствует проверенный порог или цитата политики.")
        observed=len(record.content) if method.endswith("chars") else len(re.findall(r"\w+",record.content,flags=re.UNICODE))
        passed=(observed>=criterion.threshold if method.startswith("min_") else observed<=criterion.threshold)
        if not complete_input and ((method.startswith("min_") and not passed)
                                   or (method.startswith("max_") and passed)):
            return CriterionEvaluation(criterion_id=criterion.criterion_id,status="insufficient_evidence",
                rationale=f"Видимый объём {observed} не позволяет подтвердить {method}={criterion.threshold}: вход обработан частично.")
        status="passed" if passed else "failed"
        return CriterionEvaluation(criterion_id=criterion.criterion_id,status=status,
            rationale=f"Детерминированная проверка {method}: измерено {observed}, порог {criterion.threshold}.",
            evidence_basis="deterministic_measure",violations=[] if passed else [f"{method}:{observed}:{criterion.threshold}"],
            recommendations=[] if passed else [f"Исправить измеримое ограничение {method}={criterion.threshold}."])

    @staticmethod
    def _merge_evaluations(criterion: PolicyCriterion, drafts: list[tuple[int,CriterionEvaluationDraft,list[_Span]]],
                           *, full_coverage: bool) -> CriterionEvaluation:
        collected=[];invalid_quote=False;statuses=[];violations=[];recommendations=[];rationales=[];considered=[]
        absence=False
        for chunk_index,draft,context in drafts:
            if draft.criterion_id!=criterion.criterion_id:continue
            evidence,invalid=MethodologicalModerationAgent._verify_claims(draft,context)
            invalid_quote|=invalid;considered.append(chunk_index)
            statuses.append(draft.status);collected.extend(evidence);violations.extend(draft.violations);recommendations.extend(draft.recommendations)
            if draft.rationale:rationales.append(draft.rationale)
            if draft.absence_after_full_review:absence=True
        evidence_map={json.dumps(item.model_dump(mode="json"),sort_keys=True,ensure_ascii=False):item for item in collected}
        evidence=list(evidence_map.values())
        if criterion.ambiguous or criterion.mandatory is None or not criterion.source_quote_verified:
            status="ambiguous" if criterion.ambiguous or criterion.mandatory is None else "insufficient_evidence"
        elif invalid_quote:
            status="insufficient_evidence"
        elif "failed" in statuses and (evidence or (absence and full_coverage)):
            status="failed"
        elif "passed" in statuses and evidence:
            status="passed"
        elif statuses and all(item=="not_applicable" for item in statuses):
            status="not_applicable"
        elif absence and not full_coverage:
            status="insufficient_evidence"
        elif "ambiguous" in statuses:
            status="ambiguous"
        else:
            status="insufficient_evidence"
        if invalid_quote:rationales.append("Одна или несколько предложенных цитат не найдены в исходном фрагменте и отброшены.")
        if absence and not full_coverage:rationales.append("Отсутствие нельзя подтвердить: материал проверен не полностью.")
        if absence and full_coverage and status=="failed":basis="complete_context_absence"
        elif evidence:basis="quoted_source"
        else:basis="none"
        return CriterionEvaluation(criterion_id=criterion.criterion_id,status=status,
            rationale=" ".join(dict.fromkeys(rationales))[:700] or "Недостаточно проверяемых оснований для заключения.",
            evidence=evidence,evidence_basis=basis,violations=list(dict.fromkeys(violations)),
            recommendations=list(dict.fromkeys(recommendations)),chunks_considered=list(dict.fromkeys(considered)))

    @staticmethod
    def _score(policy: ModerationPolicy, evaluations: list[CriterionEvaluation]) -> ScoreSummary:
        by_id={item.criterion_id:item for item in evaluations}
        applicable=[criterion for criterion in policy.criteria if by_id.get(criterion.criterion_id)
            and by_id[criterion.criterion_id].status!="not_applicable"]
        checked=[criterion for criterion in applicable if by_id[criterion.criterion_id].status in {"passed","failed"}]
        passed=sum(by_id[item.criterion_id].status=="passed" for item in checked)
        failed=sum(by_id[item.criterion_id].status=="failed" for item in checked)
        unknown=sum(by_id[item.criterion_id].status in {"insufficient_evidence","ambiguous"} for item in applicable)
        na=sum(by_id[item.criterion_id].status=="not_applicable" for item in policy.criteria if item.criterion_id in by_id)
        explicit_weights=bool(checked) and all(item.weight is not None for item in checked)
        if not checked:
            score=None;method="unavailable_no_checked_criteria"
        elif explicit_weights:
            total=sum(item.weight or 0 for item in checked)
            score=round(100*sum((item.weight or 0) for item in checked if by_id[item.criterion_id].status=="passed")/total,2) if total else None
            method="explicit_policy_weights_on_checked_criteria"
        else:
            score=round(100*passed/len(checked),2);method="equal_weight_on_checked_criteria_no_explicit_complete_weights"
        coverage=(len(checked)/len(applicable)) if applicable else 0.0
        return ScoreSummary(score=score,method=method,applicable_criteria=len(applicable),
            checked_criteria=len(checked),passed=passed,failed=failed,unknown=unknown,
            not_applicable=na,coverage=coverage,weighted=explicit_weights)

    @staticmethod
    def _decision(policy: ModerationPolicy, evaluations: list[CriterionEvaluation],
                  material_coverage: dict[str,Any]) -> Literal["approved","rejected","needs_review"]:
        by_id={item.criterion_id:item for item in evaluations}
        verified_failure=any(c.mandatory is True and not c.ambiguous and
            by_id.get(c.criterion_id) is not None and by_id[c.criterion_id].status=="failed" and
            by_id[c.criterion_id].evidence_basis in {"quoted_source","complete_context_absence","deterministic_measure"}
            for c in policy.criteria)
        if verified_failure:return "rejected"
        if not policy.complete or policy.extraction_status!="success" or not policy.criteria:return "needs_review"
        if material_coverage.get("status")!="complete":return "needs_review"
        if any(c.ambiguous or c.mandatory is None for c in policy.criteria):return "needs_review"
        if any(by_id.get(c.criterion_id) is None or by_id[c.criterion_id].status in {"insufficient_evidence","ambiguous"}
               for c in policy.criteria):return "needs_review"
        if any(c.mandatory is True and by_id[c.criterion_id].status not in {"passed","not_applicable"}
               for c in policy.criteria):return "needs_review"
        return "approved"

    def _analysis_digest(self, analysis: MaterialAnalysisResult, enriched: EnrichedMaterial) -> str:
        record=analysis.record.model_dump(mode="json")
        # Moderation outputs must not invalidate their own cache when an updated row is replayed.
        record.pop("moderation_status",None);record.pop("moderation_score",None)
        return _sha({"record":record,"input_digest":analysis.metadata.input_digest,
            "content_provenance":[item.model_dump(mode="json") for item in analysis.metadata.content_provenance],
            "context_considered":[item.model_dump(mode="json") for item in analysis.metadata.context_considered],
            "completeness":analysis.metadata.completeness,
            "ocr":[item.model_dump(mode="json") for item in enriched.ocr_results],
            "asr":[item.model_dump(mode="json") for item in enriched.asr_results],
            "vision":[item.model_dump(mode="json") for item in enriched.vision_results],
            "subtitles":enriched.subtitles,"enrichment_status":enriched.processing_status})

    def moderate(self, analysis: MaterialAnalysisResult, enriched: EnrichedMaterial, policy: ModerationPolicy,
                 *, force: bool = False, deadline: float | None = None) -> tuple[MaterialAnalysisResult,ModerationResult]:
        started=time.perf_counter();warnings=[];errors=[];operations=[]
        if analysis.record.id!=enriched.material_id:
            raise ValueError("MaterialAnalysisResult and EnrichedMaterial IDs do not match")
        analysis_digest=self._analysis_digest(analysis,enriched)
        policy_digest=_sha(policy.model_dump(mode="json"))
        model_digest=self._model_digest()
        cache_identity=_sha({"analysis_digest":analysis_digest,"policy_digest":policy_digest,
            "criteria":[item.model_dump(mode="json") for item in policy.criteria],"model":self.model,
            "model_digest":model_digest,"prompt_version":MODERATION_PROMPT_VERSION,
            "schema_version":MODERATION_SCHEMA_VERSION,"policy_prompt_version":POLICY_PROMPT_VERSION,
            "parameters":{"num_ctx":self.config.ai.num_ctx,"num_predict":self.config.ai.num_predict,
                "temperature":self.config.ai.temperature,"think":self.config.ai.think,
                "max_chunks":self.mcfg.max_chunks,"chunk_chars":self.mcfg.chunk_chars,
                "reserve_context_tokens":self.mcfg.reserve_context_tokens}})
        result_cache=self.mcfg.cache_dir/"results"/f"{cache_identity}.json"
        if self.mcfg.cache_enabled and not force and result_cache.is_file():
            try:
                cached=ModerationResult.model_validate_json(result_cache.read_text(encoding="utf-8"))
                if cached.cache_identity==cache_identity and cached.status=="success":
                    cached=cached.model_copy(update={"cache_status":"hit","duration_seconds":time.perf_counter()-started})
                    updated=analysis.model_copy(update={"record":analysis.record.model_copy(update={
                        "moderation_status":cached.decision,"moderation_score":cached.score})})
                    return updated,cached
            except (OSError,ValueError,ValidationError):warnings.append("moderation_result_cache_invalid_or_unreadable")
        if not policy.complete or policy.extraction_status!="success":
            warnings.append("policy_incomplete_or_unavailable; automated approval disabled")
            evaluations=[CriterionEvaluation(criterion_id=item.criterion_id,
                status="ambiguous" if item.ambiguous else "insufficient_evidence",
                rationale="Политика извлечена не полностью либо её происхождение не подтверждено.") for item in policy.criteria]
            coverage={"status":"partial","chunks_total":0,"chunks_processed":0,"chunks_skipped":0,"coverage_by_chunks":0.0,"coverage_by_chars":0.0}
            score=self._score(policy,evaluations);decision="needs_review";status="unavailable" if policy.extraction_status=="unavailable" else "partial"
            warnings.extend(policy.extraction_warnings)
            return self._finish(analysis,policy,analysis_digest,policy_digest,cache_identity,evaluations,coverage,
                score,decision,status,operations,warnings,errors,started,model_digest,cache_status="disabled" if not self.mcfg.cache_enabled else "miss")
        spans=self._material_spans(analysis,enriched)
        if not spans:
            warnings.append("no_citable_source_content_available")
            evaluations=[CriterionEvaluation(criterion_id=item.criterion_id,status="insufficient_evidence",
                rationale="Нет доступных источников с проверяемым происхождением для оценки критерия.") for item in policy.criteria]
            coverage={"status":"unavailable","chunks_total":0,"chunks_selected":0,"chunks_attempted":0,
                "chunks_processed":0,"chunks_failed":0,"chunks_skipped":0,"coverage_by_chunks":0.0,"coverage_by_chars":0.0,
                "selected_indices":[],"processed_indices":[],"skipped_indices":[]}
            score=self._score(policy,evaluations);decision="needs_review"
            return self._finish(analysis,policy,analysis_digest,policy_digest,cache_identity,evaluations,coverage,
                score,decision,"partial",operations,warnings,errors,started,model_digest,cache_status="miss")

        # Exclude deterministic criteria from LLM prompts; they are checked locally once per material.
        complete_input=(analysis.metadata.status=="success" and enriched.processing_status=="success")
        deterministic={item.criterion_id:self._deterministic_evaluation(item,analysis.record,complete_input=complete_input)
            for item in policy.criteria if item.verification_method in {"min_chars","max_chars","min_words","max_words"}}
        semantic_criteria=[item for item in policy.criteria if item.criterion_id not in deterministic]
        if not semantic_criteria:
            evaluations=[value for value in deterministic.values() if value is not None]
            complete_input=(analysis.metadata.status=="success" and enriched.processing_status=="success")
            coverage={"status":"complete" if complete_input else "partial","chunks_total":0,
                "chunks_selected":0,"chunks_attempted":0,"chunks_processed":0,"chunks_failed":0,"chunks_skipped":0,
                "coverage_by_chunks":1.0 if complete_input else 0.0,
                "coverage_by_chars":1.0 if complete_input and analysis.record.content else 0.0,
                "selection_strategy":"deterministic_measure_no_llm"}
            if not complete_input:warnings.append("upstream_analysis_or_enrichment_is_not_complete")
            score=self._score(policy,evaluations);decision=self._decision(policy,evaluations,coverage)
            return self._finish(analysis,policy,analysis_digest,policy_digest,cache_identity,evaluations,coverage,
                score,decision,"success" if complete_input else "partial",operations,warnings,errors,started,model_digest,
                cache_status="disabled" if not self.mcfg.cache_enabled else "miss")
        eval_template=_read_prompt("evaluate_policy.txt")
        template_static=len(eval_template.format(criteria="",analysis_context="",material_context="",material_coverage=""))
        schema_text=json.dumps(CriterionEvaluationBatch.model_json_schema(),ensure_ascii=False,separators=(",",":"))
        analysis_json=json.dumps(self._analysis_context(analysis,enriched),ensure_ascii=False,separators=(",",":"))
        fixed_chars=len(_read_prompt("system.txt"))+len(schema_text)+template_static+len(analysis_json)+250
        token_char_budget=int(max(128,self.config.ai.num_ctx-self.mcfg.reserve_context_tokens-self.config.ai.num_predict)*1.5)
        char_budget=min(self.config.ai.max_input_chars,token_char_budget)-fixed_chars
        policy_budget=sum(len(item.model_dump_json()) for item in semantic_criteria)+200
        context_budget=char_budget-policy_budget
        if context_budget<200 and semantic_criteria:
            # Pack several criteria per request group instead of dropping criteria or overflowing context.
            groups=[];group=[];group_chars=0;single_budget=max(200,char_budget//2)
            for criterion in semantic_criteria:
                cost=len(criterion.model_dump_json())+100
                if group and group_chars+cost>single_budget:groups.append(group);group=[];group_chars=0
                group.append(criterion);group_chars+=cost
            if group:groups.append(group)
            semantic_groups=groups
            context_budget=max(200,char_budget-max(len(item.model_dump_json())+100 for group in groups for item in group)-200)
        else:semantic_groups=[semantic_criteria] if semantic_criteria else []
        max_chunk_chars=max(100,min(self.mcfg.chunk_chars,int(context_budget*0.65)))
        chunks=self._split_spans(spans,max_chunk_chars)
        selected,selection_skips=self._select_chunks(chunks)
        attempted=[];processed=[];failed=[];drafts_by_group=[];successful_groups:dict[int,set[int]]={}
        for group_index,criterion_group in enumerate(semantic_groups):
            group_results=[]
            for chunk_index,context in selected:
                if deadline is not None and time.monotonic()>=deadline:
                    warnings.append("moderation_budget_exhausted_before_chunk");break
                attempted.append(chunk_index)
                prompt=_read_prompt("evaluate_policy.txt").format(
                    criteria=json.dumps([{
                        "criterion_id":item.criterion_id,"name":item.name,"description":item.description,
                        "kind":item.kind,"mandatory":item.mandatory,
                        "applicability_condition":item.applicability_condition,
                        "source_quote":item.source_quote,
                    } for item in criterion_group],ensure_ascii=False,separators=(",",":")),
                    analysis_context=json.dumps(self._analysis_context(analysis,enriched),ensure_ascii=False,separators=(",",":")),
                    material_context=json.dumps([item.model_dump(mode="json") for item in context],ensure_ascii=False,separators=(",",":")),
                    material_coverage=json.dumps({"selected_chunk":chunk_index,"chunks_total":len(chunks),
                        "all_selected":len(selection_skips)==0},ensure_ascii=False))
                full_request_chars=len(prompt)+len(_read_prompt("system.txt"))+len(schema_text)
                if full_request_chars>self.config.ai.max_input_chars or full_request_chars>token_char_budget:
                    failed.append(chunk_index);warnings.append("moderation_prompt_exceeds_configured_input_limit");continue
                refs={"source_ids":list(dict.fromkeys(span.source_id for span in context if span.source_id)),
                      "artifact_ids":list(dict.fromkeys(span.artifact_id for span in context if span.artifact_id))}
                op=self._call(prompt,schema=CriterionEvaluationBatch,operation_type="methodological_moderation",
                    cache_context={"analysis_digest":analysis_digest,"policy_digest":policy_digest,
                        "criteria_ids":[item.criterion_id for item in criterion_group],"chunk_index":chunk_index,
                        "context_spans":_sha([item.model_dump(mode="json") for item in context]),
                        "cache_identity":cache_identity},material_id=analysis.record.id,
                    provenance=refs,deadline=deadline,force=force)
                operations.append(op)
                if op.status!="success" or op.structured_result is None:
                    failed.append(chunk_index);errors.extend(op.errors or ["moderation_model_operation_failed"]);continue
                try:
                    batch=CriterionEvaluationBatch.model_validate(op.structured_result)
                    known={item.criterion_id for item in criterion_group}
                    if any(item.criterion_id not in known for item in batch.evaluations):
                        raise ValueError("model returned an unknown criterion_id")
                    present={item.criterion_id for item in batch.evaluations}
                    missing=known-present
                    for missing_id in missing:
                        batch.evaluations.append(CriterionEvaluationDraft(criterion_id=missing_id,
                            status="insufficient_evidence",rationale="Ответ модели не содержал оценку этого критерия."))
                    group_results.extend((chunk_index,item,context) for item in batch.evaluations)
                    processed.append(chunk_index)
                    successful_groups.setdefault(chunk_index,set()).add(group_index)
                except (ValidationError,ValueError) as exc:
                    failed.append(chunk_index);errors.append(f"moderation_response_validation_failed:{type(exc).__name__}:{exc}")
            drafts_by_group.extend(group_results)
        # Collapse duplicated chunk indices from criterion groups and retain only chunks with valid results.
        attempted_unique=sorted(set(attempted));explicit_failures=set(failed)
        expected_groups=len(semantic_groups)
        processed_unique=sorted(index for index in attempted_unique
            if len(successful_groups.get(index,set()))==expected_groups and index not in explicit_failures)
        failed_unique=sorted(explicit_failures|{index for index in attempted_unique if index not in set(processed_unique)})
        skipped=sorted(set(selection_skips)|{index for index in range(len(chunks)) if index not in set(attempted_unique)})
        source_processing_complete=(analysis.metadata.status=="success" and enriched.processing_status=="success")
        full_coverage=(len(chunks)>0 and len(processed_unique)==len(chunks) and not skipped and not failed_unique
                       and source_processing_complete)
        total_chars=sum(len(span.text) for span in spans)
        selected_by_index=dict(selected)
        processed_chars=sum(len(span.text) for i in processed_unique for span in selected_by_index.get(i,[]))
        coverage={"status":"complete" if full_coverage else "partial","chunks_total":len(chunks),
            "chunks_selected":len(selected),"chunks_attempted":len(attempted_unique),
            "chunks_processed":len(processed_unique),"chunks_failed":len(failed_unique),"chunks_skipped":len(skipped),
            "coverage_by_chunks":len(processed_unique)/len(chunks) if chunks else 0.0,
            "coverage_by_chars":min(1.0,processed_chars/total_chars) if total_chars else 0.0,
            "selected_indices":[index for index,_ in selected],"attempted_indices":attempted_unique,
            "processed_indices":processed_unique,"failed_indices":failed_unique,"skipped_indices":skipped,
            "selection_strategy":"deterministic_stratified_endpoints_v1"}
        evaluations=[]
        for criterion in policy.criteria:
            if criterion.criterion_id in deterministic:
                evaluation=deterministic[criterion.criterion_id]
                if evaluation is not None:evaluations.append(evaluation)
                continue
            per_criterion=[item for item in drafts_by_group if item[1].criterion_id==criterion.criterion_id]
            evaluations.append(self._merge_evaluations(criterion,per_criterion,full_coverage=full_coverage))
        successful_calls=sum(item.status=="success" for item in operations)
        if failed_unique and not successful_calls:status="failed"
        elif failed_unique or skipped or analysis.metadata.status!="success" or enriched.processing_status!="success":
            status="partial"
        else:status="success"
        if failed_unique:warnings.append("one_or_more_moderation_chunks_failed")
        if policy.ambiguity_notes or any(item.ambiguous for item in policy.criteria):warnings.append("policy_contains_ambiguous_or_conflicting_criteria")
        score=self._score(policy,evaluations)
        if status in {"failed","unavailable"} or score.checked_criteria==0:
            score=score.model_copy(update={"score":None,"method":"unavailable_insufficient_verified_results"})
        decision=self._decision(policy,evaluations,coverage)
        if analysis.metadata.status!="success" or enriched.processing_status!="success":
            # A positively verified mandatory violation remains actionable; otherwise incomplete source processing prevents approval.
            if decision=="approved":decision="needs_review"
            warnings.append("upstream_analysis_or_enrichment_is_not_complete")
        return self._finish(analysis,policy,analysis_digest,policy_digest,cache_identity,evaluations,coverage,
            score,decision,status,operations,warnings,errors,started,model_digest,
            cache_status="disabled" if not self.mcfg.cache_enabled else "miss")

    def _finish(self, analysis: MaterialAnalysisResult, policy: ModerationPolicy, analysis_digest: str,
                policy_digest: str, cache_identity: str, evaluations: list[CriterionEvaluation],
                coverage: dict[str,Any], score: ScoreSummary, decision: Literal["approved","rejected","needs_review"],
                status: Literal["success","partial","failed","unavailable"], operations: list[AIOperationResult],
                warnings: list[str], errors: list[str], started: float, model_digest: str | None,
                *, cache_status: Literal["hit","miss","disabled"]) -> tuple[MaterialAnalysisResult,ModerationResult]:
        usage={"model_calls_current":sum(item.model_call_count for item in operations if not item.usage_is_historical),
            "cache_hits":sum(item.cache_status=="hit" for item in operations),
            "cache_misses":sum(item.cache_status=="miss" for item in operations),
            "tokens_current":sum(int((item.usage or {}).get("prompt_eval_count",0) or 0)+
                int((item.usage or {}).get("eval_count",0) or 0) for item in operations if not item.usage_is_historical),
            "tokens_historical":sum(int((item.usage or {}).get("prompt_eval_count",0) or 0)+
                int((item.usage or {}).get("eval_count",0) or 0) for item in operations if item.usage_is_historical)}
        now=datetime.now(timezone.utc)
        if status in {"failed","unavailable"} or score.checked_criteria==0:
            score=score.model_copy(update={"score":None,"method":"unavailable_insufficient_verified_results"})
        result=ModerationResult(moderation_id=uuid.uuid4().hex,material_id=analysis.record.id,
            analysis_digest=analysis_digest,policy_digest=policy_digest,status=status,decision=decision,
            score=score.score,score_summary=score,evaluations=evaluations,policy_complete=policy.complete,
            material_coverage=coverage,provider=getattr(self.provider,"provider_name",self.config.ai.provider),
            model=self.model,model_digest=model_digest,cache_status=cache_status,cache_identity=cache_identity,
            operations=operations,duration_seconds=time.perf_counter()-started,usage=usage,
            warnings=list(dict.fromkeys(warnings)),errors=list(dict.fromkeys(errors)),created_at=now)
        updated_record=analysis.record.model_copy(update={"moderation_status":decision,"moderation_score":score.score})
        updated_analysis=analysis.model_copy(update={"record":updated_record})
        if self.mcfg.cache_enabled and result.status=="success":
            _atomic_json(self.mcfg.cache_dir/"results"/f"{cache_identity}.json",result.model_dump(mode="json"))
        return updated_analysis,result


_NOT_RESOLVED=object()


def save_moderation_result(result: ModerationResult, output_dir: Path) -> Path:
    output_dir=Path(output_dir);path=output_dir/"materials"/f"{result.material_id}.json"
    _atomic_json(path,result.model_dump(mode="json"));return path

