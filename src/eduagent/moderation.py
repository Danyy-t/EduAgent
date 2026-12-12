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

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, model_validator

from .ai_engine import AIOperationCache, make_provider, structured_operation
from .ai_models import AIOperationResult
from .analysis import AnalyticalRecord, MaterialAnalysisResult
from .config import EduAgentConfig
from .extractors.registry import ExtractorRegistry
from .inventory import sha256_file
from .models import SourceFile
from .multimodal_cache import OperationCache
from .multimodal_models import EnrichedMaterial
from .provenance import reference_belongs_to_material
from .prompts import prompt_path

POLICY_SCHEMA_VERSION = "moderation-policy-v2"
MODERATION_SCHEMA_VERSION = "moderation-result-v2"
POLICY_PROMPT_VERSION = "v2/moderation-policy-extraction"
MODERATION_PROMPT_VERSION = "v2/methodological-moderation"
MODERATION_ANALYZER_VERSION = "methodological-moderation-v2"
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
    interpretation_source: Literal["model", "deterministic_quote_rule", "unresolved"] = "model"

    @model_validator(mode="after")
    def deterministic_rule_is_usable(self):
        deterministic = self.verification_method in {"min_chars", "max_chars", "min_words", "max_words"}
        if deterministic and self.threshold is None:
            raise ValueError("a deterministic length rule requires a numeric threshold")
        if self.kind in {"recommendation", "preference", "exception"} and self.mandatory is True:
            raise ValueError(f"{self.kind} cannot be marked mandatory without an explicit obligation")
        if self.kind=="conditional" and not self.applicability_condition and not self.ambiguous:
            raise ValueError("a non-ambiguous conditional criterion requires an applicability condition")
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
    source_text_complete: bool = False
    source_text_available: bool = False
    structure_valid: bool = False
    interpretation_consistent: bool = False
    model_attested_coverage: bool = False
    # These fields separate a useful partial extraction from a complete policy.
    # The deterministic check is intentionally limited to short, independently
    # stated rules; it is not a semantic proof for arbitrary methodology text.
    normative_coverage: Literal["not_assessed", "complete_simple", "incomplete", "ambiguous"] = "not_assessed"
    normative_fragments: list[dict[str, Any]] = Field(default_factory=list)
    usable_for_evaluation: bool = False
    approval_eligibility_basis: Literal["not_eligible", "complete_model_attested", "complete_simple_coverage"] = "not_eligible"
    semantic_completeness: Literal["unconfirmed", "model_attested", "partial"] = "unconfirmed"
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
    interpretation_source: Literal["model", "deterministic_quote_rule", "unresolved"] = "model"


class CriterionExtractionBatch(StrictModel):
    criteria: list[CriterionExtractionDraft] = Field(max_length=100)
    ambiguity_notes: list[str] = Field(default_factory=list, max_length=30)
    coverage_assessment: Literal["complete", "uncertain"]


class EvidenceClaim(StrictModel):
    span_id: str = Field(min_length=1, max_length=80)
    quote: str = Field(min_length=4, max_length=500)


class CriterionEvaluationDraft(StrictModel):
    criterion_id: str
    # Applicability is an independent, required signal. `None` is reserved for
    # a missing field in a legacy response; explicit "unknown" remains distinct.
    status: Literal["passed", "failed", "insufficient_evidence", "ambiguous"]
    applicability: Literal["applicable", "not_applicable", "unknown"] | None = Field(...)
    rationale: str = Field(min_length=2, max_length=220)
    evidence: list[EvidenceClaim] = Field(default_factory=list, max_length=2)
    applicability_evidence: list[EvidenceClaim] = Field(default_factory=list, max_length=2)
    violation_evidence: list[EvidenceClaim] = Field(default_factory=list, max_length=2)
    absence_after_full_review: bool = Field(...)
    violations: list[str] = Field(default_factory=list, max_length=2)
    recommendations: list[str] = Field(default_factory=list, max_length=2)

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_status_and_missing_fields(cls, value):
        if not isinstance(value, dict):
            return value
        data=dict(value)
        # Older model answers used not_applicable as a status while omitting the
        # actual applicability field. Keep parsing them, but never treat that
        # status alone as proof that a condition does not apply.
        if data.get("status")=="not_applicable":
            data["status"]="insufficient_evidence"
            data["rationale"]=("Legacy not_applicable status normalized; "+str(data.get("rationale") or ""))[:220]
            if data.get("applicability") not in (None,"not_applicable"):
                data["applicability"]="unknown"
                data["rationale"]=("Contradictory status/applicability; review required. "+data["rationale"])[:220]
        elif data.get("status") in {"passed","failed"} and data.get("applicability")=="not_applicable":
            data["applicability"]="unknown"
            data["rationale"]=("Contradictory status/applicability; review required. "+str(data.get("rationale") or ""))[:220]
        data.setdefault("applicability",None)
        data.setdefault("absence_after_full_review",False)
        return data


class CriterionEvaluationBatch(StrictModel):
    evaluations: list[CriterionEvaluationDraft] = Field(max_length=100)

    @classmethod
    def model_json_schema(cls, **kwargs):
        # Ollama's native JSON Schema consumes prompt context. Pydantic still
        # performs full validation afterward; titles/default annotations carry
        # no response constraints, so omit only those non-semantic decorations.
        schema=super().model_json_schema(**kwargs)
        root_title=schema.get("title")
        def compact(value):
            if isinstance(value,dict):return {key:compact(item) for key,item in value.items() if key not in {"title","default"}}
            if isinstance(value,list):return [compact(item) for item in value]
            return value
        schema=compact(schema)
        if root_title is not None:schema["title"]=root_title
        return schema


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
    applicability: Literal["applicable", "not_applicable", "unknown"] = "unknown"
    applicability_evidence: list[VerifiedEvidence] = Field(default_factory=list)
    rationale: str
    evidence: list[VerifiedEvidence] = Field(default_factory=list)
    violation_evidence: list[VerifiedEvidence] = Field(default_factory=list)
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
    unknown_applicability: int = Field(default=0, ge=0)
    total_criteria: int = Field(default=0, ge=0)
    applicability_resolved_criteria: int = Field(default=0, ge=0)
    applicability_resolution_coverage: float = Field(default=0, ge=0, le=1)

    @model_validator(mode="before")
    @classmethod
    def remove_serialized_computed_score(cls, value):
        # Pydantic serializes computed fields; accept only this known projection
        # while continuing to reject all genuinely unknown properties.
        if isinstance(value, dict):
            value = dict(value)
            value.pop("score_on_checked_criteria", None)
        return value

    @computed_field
    @property
    def score_on_checked_criteria(self) -> float | None:
        """Explicit label: this score covers checked criteria only."""
        return self.score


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
    policy_assessment: dict[str, Any] = Field(default_factory=dict)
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


def moderation_policy_digest(policy: ModerationPolicy) -> str:
    """Stable semantic identity shared by moderation, resume and persistence."""
    semantics={"source_digest":policy.source_digest,"schema_version":policy.schema_version,
        "criteria":[{key:getattr(item,key) for key in ("criterion_id","name","description","original_wording","kind",
            "mandatory","applicability_condition","verification_method","threshold","weight","ambiguous",
            "ambiguity_reason","source_quote","source_quote_verified","interpretation_source")}
            for item in policy.criteria],"complete":policy.complete,"extraction_status":policy.extraction_status,
        "source_text_complete":policy.source_text_complete,"source_text_available":policy.source_text_available,
        "structure_valid":policy.structure_valid,"interpretation_consistent":policy.interpretation_consistent,
        "model_attested_coverage":policy.model_attested_coverage,"normative_coverage":policy.normative_coverage,
        "normative_fragments":policy.normative_fragments,"usable_for_evaluation":policy.usable_for_evaluation,
        "approval_eligibility_basis":policy.approval_eligibility_basis,
        "source_text_sha256":policy.source_text_sha256}
    return _sha(semantics)


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold(), flags=re.UNICODE))


def _normalized_space(text: str) -> str:
    # Russian ё/е variants are orthographically equivalent for exact source
    # quote matching; punctuation and all other wording remain significant.
    return re.sub(r"\s+", " ", text, flags=re.UNICODE).strip().casefold().replace("ё", "е")


_POLICY_NORMATIVE_CUE = re.compile(
    r"\b(?:обязан\w*|долж\w*|необходимо|требуется|требуются|запрещено|не\s+допускается|"
    r"рекомендуется|желательно|предпочтительно|следует|не\s+менее|не\s+более|минимум|максимум|"
    r"при\s+условии|за\s+исключением|кроме|исключая|добав(?:ьте|ить)|укаж(?:ите|ите)|"
    r"представ(?:ьте|ить)|опиш(?:ите|ите)|привед(?:ите|ите)|использ(?:уйте|овать)|"
    r"оформ(?:ите|ить)|проверь(?:те|ть)|отмет(?:ьте|ить)|must|shall|required|recommended|at\s+least|at\s+most)\b",
    re.IGNORECASE,
)


def _normative_fragments(text: str, criteria: list[PolicyCriterion]) -> tuple[list[dict[str, Any]], str]:
    """Check verbatim coverage for explicit, short normative source fragments.

    This conservative coverage check only accepts a rule when an extracted
    criterion quotes its entire sentence/bullet. Complex clauses with multiple
    obligation/exception cues remain ambiguous and require human review.
    """
    fragments: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # A bullet is a useful boundary. Sentences within ordinary paragraphs
        # are split while preserving the original text for quote matching.
        units = re.split(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z0-9«\"(])", stripped)
        for unit_index, unit in enumerate(units):
            fragment = re.sub(r"^\s*\d+[.)]\s*", "", unit.strip(" \t-*•"))
            fragment = fragment.strip()
            if not fragment or not _POLICY_NORMATIVE_CUE.search(fragment):
                continue
            normalized = _normalized_space(fragment)
            # A source quote commonly omits only the sentence-final period.
            # Treat terminal sentence punctuation as a citation boundary while
            # retaining internal punctuation, negation, and clause wording.
            quote_normalized = normalized.rstrip(".!?… ")
            matching = [c.criterion_id for c in criteria
                        if c.source_quote_verified
                        and _normalized_space(c.source_quote).rstrip(".!?… ") == quote_normalized]
            # Multiple independent requirements or exception clauses in one
            # sentence cannot be proven complete by a single source citation.
            cue_count = len(list(_POLICY_NORMATIVE_CUE.finditer(fragment)))
            has_exception = bool(_EXCEPTION_CUE.search(fragment))
            many_separators=len(re.findall(r"[,;:]",fragment))>1
            coordinated_list=bool(re.search(r"\b(?:а\s+также|as\s+well\s+as)\b|,\s*(?:и|а\s+также)\s+",fragment,re.I))
            complex_clause = has_exception or cue_count > 2 or many_separators or coordinated_list
            status = "covered" if matching and not complex_clause else (
                "uncovered" if not matching else "ambiguous")
            fragments.append({"fragment_id": f"line-{line_no}-unit-{unit_index}",
                "quote": fragment, "line": line_no, "criterion_ids": matching, "status": status})
    if not fragments:
        return fragments, "incomplete"
    statuses = {item["status"] for item in fragments}
    if "ambiguous" in statuses:
        return fragments, "ambiguous"
    if "uncovered" in statuses:
        return fragments, "incomplete"
    return fragments, "complete_simple"


_CONDITION_STOP_WORDS={"если","когда","при","в","во","случае","условии","материал","материале",
    "содержит","содержат","использует","используются","использовать","имеет","есть","будет",
    "выполняется","проводится","учебный","для","the","if","when","material","contains",
    "include","includes","use","uses","used","during","work","activity"}
_CONDITION_NEGATION=re.compile(
    r"\b(?:без|нет|отсутств\w*|не\s+(?:содерж\w*|использ\w*|примен\w*|выполня\w*|провод\w*|"
    r"явля\w*|опис\w*|указ\w*|привод\w*|представл\w*)|no|not|without|does\s+not|isn't|aren't)\b",re.I)
_NEGATED_CONTENT_CLAIM=re.compile(
    r"\b(?:не\s+(?:привод\w*|содерж\w*|опис\w*|указ\w*|выполн\w*|провод\w*|"
    r"использ\w*|представл\w*|име\w*)|нет|без|отсутств\w*|not\s+(?:include\w*|contain\w*|describe\w*|provide\w*)|"
    r"no\s+(?:example|formula|measure|description)\w*)\b",re.I)


def _claim_is_negated(text: str, criterion: PolicyCriterion) -> bool:
    tokens=_norm(text).split()
    rule_tokens=_norm(" ".join((criterion.name,criterion.description,criterion.original_wording))).split()
    stop=_CONDITION_STOP_WORDS|{"обязан","обязана","обязано","должен","должна","должно",
        "необходимо","требуется","требуются","следует","должны","описать","привести"}
    targets={token[:6] if len(token)>6 else token for token in rule_tokens if len(token)>=4 and token not in stop}
    if not targets:return False
    target_indices=[index for index,token in enumerate(tokens)
        if any(token.startswith(target[:min(5,len(target))]) or target.startswith(token[:min(5,len(token))])
            for target in targets)]
    for cue in _NEGATED_CONTENT_CLAIM.finditer(text):
        cue_tokens=_norm(text[:cue.start()]).split();cue_index=len(cue_tokens)
        # A nearby rule term is needed so an unrelated negated statement in the
        # same citation cannot cancel support for the criterion.
        if any(abs(index-cue_index)<=6 for index in target_indices):return True
    return False


def _condition_terms(condition: str) -> list[str]:
    tokens=_norm(condition).split()
    result=[]
    for token in tokens:
        if token in _CONDITION_STOP_WORDS or len(token)<4:continue
        root=token[:6] if len(token)>6 else token
        if root not in result:result.append(root)
    return result


def _condition_signal(text: str, condition: str) -> bool | Literal["conflict"] | None:
    """Return True for a positive trigger mention, False for explicit absence, else None."""
    terms=_condition_terms(condition)
    if not terms:return None
    positive=False;negative=False
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+",text):
        tokens=_norm(sentence).split()
        hits=[index for index,token in enumerate(tokens)
            if any(token.startswith(term[:min(5,len(term))]) or term.startswith(token[:min(5,len(token))])
                   for term in terms)]
        if not hits:continue
        for index in hits:
            lo=max(0,index-5);hi=min(len(tokens),index+6)
            nearby=" ".join(tokens[lo:hi])
            if _CONDITION_NEGATION.search(nearby):negative=True
            else:positive=True
    if positive and negative:return "conflict"
    if positive:return True
    if negative:return False
    return None


def _rationale_supports_absence(rationale: str, condition: str) -> bool:
    if not _CONDITION_NEGATION.search(rationale):return False
    terms=_condition_terms(condition);tokens=_norm(rationale).split()
    return bool(terms) and any(token.startswith(term[:min(5,len(term))]) or term.startswith(token[:min(5,len(token))])
        for token in tokens for term in terms)


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _read_prompt(name: str) -> str:
    return prompt_path("v2", "moderation", name).read_text(encoding="utf-8")


def _stable_id(name: str, quote: str) -> str:
    return "criterion-" + _sha(_norm(name) + "\n" + _norm(quote))[:16]


_CONDITION_START=re.compile(r"^\s*(?:если\b|когда\b|при\b|в\s+случае\b|in\s+case\b|if\b|when\b)",re.I)
_MANDATORY_CUE=re.compile(r"\b(?:обязан\w*|долж\w*|обязательно|необходимо|требуется|требуются|запрещено|не\s+допускается|следует|must(?:\s+not)?|shall(?:\s+not)?|is\s+required|required)\b",re.I)
_RECOMMEND_CUE=re.compile(r"\b(?:рекомендуется|желательно|предпочтительно|можно|по\s+возможности|следует|recommended|preferably|may)\b",re.I)
_OPTIONAL_NEGATION=re.compile(r"\b(?:не\s+обязательно|не\s+требуется|не\s+нужно|не\s+обязан|not\s+required|need\s+not)\b",re.I)
_EXCEPTION_CUE=re.compile(r"\b(?:за\s+исключением|кроме|исключая|except\s+for|unless)\b",re.I)
_NEGATIVE_REQUIREMENT=re.compile(r"\b(?:не\s+(?:долж\w*|обязан\w*|допускается|требуется)|запрещено|нельзя|без)\b",re.I)


def _condition_interpretation(quote: str) -> dict[str,Any]:
    """Deterministically normalize explicit obligation and conditional language."""
    raw=quote.strip(); lowered=raw.casefold()
    condition_match=_CONDITION_START.match(raw)
    if not condition_match:
        if _OPTIONAL_NEGATION.search(raw):
            return {"kind":"preference","mandatory":False,"condition":None,"ambiguous":False,"reason":None,"source":"deterministic_quote_rule"}
        if _EXCEPTION_CUE.search(raw):
            return {"kind":"exception","mandatory":None,"condition":None,"ambiguous":True,
                    "reason":"exception wording requires contextual interpretation","source":"unresolved"}
        mandatory=_MANDATORY_CUE.search(raw);recommendation=_RECOMMEND_CUE.search(raw)
        if mandatory and recommendation:
            return {"kind":"unclear","mandatory":None,"condition":None,"ambiguous":True,
                    "reason":"conflicting obligation and recommendation wording","source":"unresolved"}
        if mandatory:return {"kind":"mandatory","mandatory":True,"condition":None,"ambiguous":False,"reason":None,"source":"deterministic_quote_rule"}
        if recommendation:return {"kind":"recommendation","mandatory":False,"condition":None,"ambiguous":False,"reason":None,"source":"deterministic_quote_rule"}
        return {"kind":None,"mandatory":None,"condition":None,"ambiguous":False,"reason":None,"source":"model"}
    tail=raw[condition_match.end():]
    cue_positions=[m.start() for pattern in (_MANDATORY_CUE,_RECOMMEND_CUE,_OPTIONAL_NEGATION)
                   if (m:=pattern.search(tail))]
    first_cue=min(cue_positions) if cue_positions else None
    # Use the last clause separator before an obligation/recommendation cue;
    # conditions themselves may contain comma-separated lists.
    if first_cue is not None:
        split_at=tail.rfind(",",0,first_cue)
        if split_at<0:split_at=first_cue
    else:
        split_at=tail.rfind(",")
    if split_at<0:
        return {"kind":"conditional","mandatory":None,"condition":None,"ambiguous":True,
                "reason":"conditional wording has no separable condition/action","source":"unresolved"}
    condition=(raw[:condition_match.end()]+tail[:split_at]).strip(" ,;:")
    action=tail[split_at+1:] if tail[split_at:split_at+1]=="," else tail[split_at:]
    if len(_norm(condition))<2 or not action.strip():
        return {"kind":"conditional","mandatory":None,"condition":None,"ambiguous":True,
                "reason":"conditional wording is incomplete","source":"unresolved"}
    mandatory=bool(_MANDATORY_CUE.search(action))
    imperative=bool(re.match(r"\s*(?:поясн\w*|укаж\w*|добав\w*|опиш\w*|привед\w*|содерж\w*|обеспеч\w*|используй\w*|установи\w*|отметь\w*|заполн\w*|оформ\w*|проверь\w*|создай\w*|provide\b|include\b|describe\b|explain\b)",action,re.I))
    mandatory=mandatory or imperative
    recommendation=bool(_RECOMMEND_CUE.search(action))
    optional=bool(_OPTIONAL_NEGATION.search(action))
    if optional:mandatory=False
    if mandatory and recommendation or not (mandatory or recommendation):
        reason="conflicting obligation wording" if mandatory and recommendation else "condition has no explicit obligation/recommendation"
        return {"kind":"conditional","mandatory":None,"condition":condition,"ambiguous":True,
                "reason":reason,"source":"unresolved"}
    return {"kind":"conditional","mandatory":mandatory,"condition":condition,"ambiguous":False,
            "reason":None,"source":"deterministic_quote_rule"}


def _numeric_constraints(quote: str) -> tuple[list[tuple[str,int,str]]|None,bool]:
    """Return only unambiguous supported word/character bounds; bool means review required."""
    raw=quote.casefold()
    if not re.search(r"\d",raw):return None,False
    if _OPTIONAL_NEGATION.search(raw) or _EXCEPTION_CUE.search(raw):return None,True
    word=r"(?:слов\w*|word\w*)";char=r"(?:символ\w*|знак\w*|character\w*)";unit=f"({word}|{char})"
    range_match=re.search(rf"(?:от|между|from)\s*(\d+)\s*(?:{unit}\s*)?(?:до|и|to|and)\s*(\d+)\s*{unit}",raw)
    if range_match:
        if len(re.findall(r"\d+",raw))!=2:return None,True
        first,second,unit2=range_match.group(1),range_match.group(3),range_match.group(4)
        unit1=range_match.group(2) or unit2
        if unit1.casefold()!=unit2.casefold() or int(first)>int(second):return None,True
        method="words" if unit1.startswith(("слов","word")) else "chars"
        return [(f"min_{method}",int(first),"minimum"),(f"max_{method}",int(second),"maximum")],False
    patterns=[(r"(?:не\s+менее|не\s+меньше|минимум|как\s+минимум|at\s+least|minimum)\s*(\d+)\s*"+unit,"min"),
              (r"(?:не\s+более|не\s+больше|не\s+свыше|максимум|не\s+превышать|at\s+most|maximum|up\s+to)\s*(\d+)\s*"+unit,"max"),
              (r"\bдо\s*(\d+)\s*"+unit,"max")]
    for pattern,bound in patterns:
        match=re.search(pattern,raw)
        if match:
            if len(re.findall(r"\d+",raw))!=1:return None,True
            number=int(match.group(1));unit_value=match.group(2)
            method="words" if unit_value.startswith(("слов","word")) else "chars"
            return [(f"{bound}_{method}",number,bound)],False
    if re.search(rf"\d+\s*(?:{word}|{char}|страниц\w*|pages?)",raw):return None,True
    return None,False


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
        if self._model_digest_cache is _NOT_RESOLVED or self._model_digest_cache is None:
            method = getattr(self.provider, "model_digest", None)
            try:
                value = method(self.model) if callable(method) else None
                if isinstance(value, str) and value:
                    self._model_digest_cache = value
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
        criteria=[];warnings=[];seen={};expanded=[]
        for draft in drafts:
            verified,_=MethodologicalModerationAgent._source_ref(draft.source_quote,blocks,source_id)
            data=draft.model_dump()
            if data.get("ambiguity_reason") and not data.get("ambiguous"):
                # Preserve explicit model uncertainty even if its boolean flag
                # conflicts. It remains evaluable, but cannot establish full
                # policy interpretation or eligibility for automatic approval.
                data["ambiguous"] = True
                warnings.append("criterion_ambiguity_reason_preserved:" +
                    _stable_id(draft.name, draft.source_quote))
            if not verified:
                data.update({"ambiguous":True,"ambiguity_reason":"source quotation was not verified"})
            else:
                interpretation=_condition_interpretation(draft.source_quote)
                for key,value in (("kind",interpretation["kind"]),("mandatory",interpretation["mandatory"])):
                    if value is not None:data[key]=value
                if interpretation["kind"] is not None:data["kind"]=interpretation["kind"]
                if interpretation["condition"] is not None:data["applicability_condition"]=interpretation["condition"]
                if interpretation["ambiguous"]:
                    data.update({"ambiguous":True,"ambiguity_reason":interpretation["reason"]})
                data["interpretation_source"]=interpretation["source"]
                constraints,numeric_ambiguous=_numeric_constraints(draft.source_quote)
                if numeric_ambiguous:
                    data.update({"verification_method":"human_review","threshold":None,"ambiguous":True,
                        "ambiguity_reason":"numeric wording is not safely representable by the supported word/character bounds",
                        "interpretation_source":"unresolved"})
                    warnings.append("numeric_requirement_needs_review:"+_stable_id(draft.name,draft.source_quote))
                elif constraints:
                    base_name=draft.name
                    for method,threshold,bound_name in constraints:
                        variant=data.copy()
                        variant.update({"name":base_name if len(constraints)==1 else f"{base_name} — {bound_name}",
                            "verification_method":method,"threshold":threshold})
                        expanded.append(CriterionExtractionDraft.model_validate(variant))
                    continue
                elif data["verification_method"] in {"min_chars","max_chars","min_words","max_words"}:
                    data.update({"verification_method":"human_review","threshold":None,"ambiguous":True,
                        "ambiguity_reason":"model proposed a numeric check not reproducible from the verified quote",
                        "interpretation_source":"unresolved"})
            expanded.append(CriterionExtractionDraft.model_validate(data))
        for draft in expanded:
            verified,ref=MethodologicalModerationAgent._source_ref(draft.source_quote,blocks,source_id)
            criterion_id=_stable_id(draft.name,draft.source_quote)
            data=draft.model_dump();data["original_wording"]=data["source_quote"]
            if data["kind"]=="conditional" and (not data["applicability_condition"] or data["mandatory"] is None):
                data.update({"ambiguous":True,"ambiguity_reason":data.get("ambiguity_reason") or
                    "conditional rule has unknown applicability condition or obligation"})
                warnings.append(f"conditional_rule_unresolved:{criterion_id}")
            if data["kind"] in {"recommendation","preference","exception"} and data["mandatory"] is True:
                data.update({"kind":"unclear","mandatory":None,"ambiguous":True,
                    "ambiguity_reason":"conflicting kind and mandatory classification"})
                warnings.append(f"mandatory_classification_conflict:{criterion_id}")
            criterion=PolicyCriterion(criterion_id=criterion_id,**data,
                source_quote_verified=verified,source_ref=ref)
            key=(_norm(criterion.name),_norm(criterion.applicability_condition or ""),_norm(criterion.source_quote))
            if key in seen:
                prior_index=seen[key];prior=criteria[prior_index]
                if prior.mandatory!=criterion.mandatory or prior.kind!=criterion.kind or prior.threshold!=criterion.threshold:
                    criteria[prior_index]=prior.model_copy(update={"mandatory":None,"kind":"unclear",
                        "ambiguous":True,"interpretation_source":"unresolved",
                        "ambiguity_reason":"contradictory duplicate interpretations in extracted policy"})
                    warnings.append(f"contradictory_policy_interpretation:{criterion.name}")
                continue
            seen[key]=len(criteria);criteria.append(criterion)
            if not verified:warnings.append(f"policy_quote_not_found_in_source:{criterion.criterion_id}")
        # Distinct quotations with identical criterion names/conditions can reveal contradictory requirements.
        names={}
        for index,criterion in enumerate(criteria):
            key=(_norm(criterion.name.split(" — ")[0]),_norm(criterion.applicability_condition or ""))
            if key not in names:names[key]=[]
            names[key].append(index)
        for indices in names.values():
            mandates={criteria[index].mandatory for index in indices if criteria[index].mandatory is not None}
            polarities={bool(_NEGATIVE_REQUIREMENT.search(criteria[index].source_quote)) for index in indices}
            if len(indices)>1 and (len(mandates)>1 or len(polarities)>1):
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
                    and sha256_file(source_text_path)==policy.source_text_sha256
                    and policy.usable_for_evaluation and policy.extraction_status in {"success", "partial"}):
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
        operations=[];drafts=[];ambiguity=[];coverage_assessments=[];failed=False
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
                coverage_assessments.append(batch.coverage_assessment)
            except ValidationError as exc:
                failed=True;warnings.append(f"policy_chunk_{index}_schema_validation_failed:{exc}")
        criteria,quote_warnings=self._deduplicate_criteria(drafts,text,blocks,source_id)
        warnings.extend(quote_warnings)
        if not criteria:warnings.append("no_verifiable_criteria_extracted")
        quote_integrity=bool(criteria) and all(item.source_quote_verified for item in criteria)
        source_text_complete=extractor_status=="success"
        structure_valid=bool(criteria) and quote_integrity and len(operations)==len(chunks) and all(op.status=="success" for op in operations)
        interpretation_consistent=bool(criteria) and all(not item.ambiguous and item.mandatory is not None and
            (item.kind!="conditional" or bool(item.applicability_condition)) and
            (item.verification_method not in {"min_chars","max_chars","min_words","max_words"} or item.threshold is not None)
            for item in criteria) and not any("contradictory_" in warning for warning in quote_warnings)
        model_attested_coverage=(len(coverage_assessments)==len(chunks) and
            all(item=="complete" for item in coverage_assessments))
        normative_fragments,normative_coverage=_normative_fragments(text,criteria)
        usable_for_evaluation=(bool(text.strip()) and structure_valid and bool(criteria) and quote_integrity)
        approval_basis: Literal["not_eligible", "complete_model_attested", "complete_simple_coverage"]="not_eligible"
        if (usable_for_evaluation and source_text_complete and interpretation_consistent and normative_coverage=="complete_simple"
                and len(normative_fragments)>0):
            approval_basis=("complete_model_attested" if model_attested_coverage else "complete_simple_coverage")
        semantic_completeness=("model_attested" if model_attested_coverage and interpretation_consistent
            and normative_coverage=="complete_simple" else
            "partial" if failed or not model_attested_coverage or normative_coverage!="complete_simple"
            else "unconfirmed")
        complete=(source_text_complete and structure_valid and interpretation_consistent and
            model_attested_coverage and normative_coverage=="complete_simple")
        status="success" if complete else ("partial" if operations or criteria else "failed")
        if normative_coverage in {"incomplete", "ambiguous"}:
            warnings.append(f"normative_source_coverage_{normative_coverage}")
        policy=ModerationPolicy(policy_id=f"policy-{digest[:16]}",source_digest=digest,source_path=str(path),
            source_text_path=str(source_text_path),source_text_sha256=source_text_digest,criteria=criteria,
            extraction_status=status,complete=complete,provenance=provenance,
            source_text_complete=source_text_complete,structure_valid=structure_valid,
            source_text_available=bool(text.strip()),
            interpretation_consistent=interpretation_consistent,model_attested_coverage=model_attested_coverage,
            normative_coverage=normative_coverage,normative_fragments=normative_fragments,
            usable_for_evaluation=usable_for_evaluation,approval_eligibility_basis=approval_basis,
            semantic_completeness=semantic_completeness,
            extraction_warnings=list(dict.fromkeys(warnings)),ambiguity_notes=list(dict.fromkeys(ambiguity)),
            cache_identity=identity,created_at=datetime.now(timezone.utc))
        if self.mcfg.cache_enabled and policy.usable_for_evaluation and policy.extraction_status in {"success", "partial"}:
            _atomic_json(cached_path,{"cache_identity":identity,"policy":policy.model_dump(mode="json")})
        return PolicyExtractionReport(policy=policy,cache_hit=False,duration_seconds=time.perf_counter()-started,operations=operations)

    def _material_spans(self, analysis: MaterialAnalysisResult, enriched: EnrichedMaterial) -> list[_Span]:
        env=enriched.original_envelope
        source_ids=set(env.get("source_ids") or enriched.source_ids)
        artifacts={item.get("artifact_id"):item for item in env.get("artifacts",[])}
        spans=[]
        def add(text: str, *, sid: str | None, aid: str | None, kind: str, locator: dict[str,Any]):
            if not text or not text.strip():return
            if not reference_belongs_to_material(sid, aid, source_ids, artifacts):return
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
        return {"subject":analysis.record.subject[:80],"topic":analysis.record.topic[:120],
            "lesson_type":analysis.record.lesson_type[:48],"source_processing_complete":analysis.metadata.status=="success",
            "enrichment_complete":enriched.processing_status=="success"}

    @staticmethod
    def _verify_claims(claims: list[EvidenceClaim], context: list[_Span]) -> tuple[list[VerifiedEvidence], bool]:
        by_id={span.span_id:span for span in context};verified=[];invalid=False
        for claim in claims:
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
                applicability="applicable",rationale="Правило нельзя выполнить детерминированно: отсутствует проверенный порог или цитата политики.")
        observed=len(record.content) if method.endswith("chars") else len(re.findall(r"\w+",record.content,flags=re.UNICODE))
        passed=(observed>=criterion.threshold if method.startswith("min_") else observed<=criterion.threshold)
        if not complete_input and ((method.startswith("min_") and not passed)
                                   or (method.startswith("max_") and passed)):
            return CriterionEvaluation(criterion_id=criterion.criterion_id,status="insufficient_evidence",
                applicability="applicable",rationale=f"Видимый объём {observed} не позволяет подтвердить {method}={criterion.threshold}: вход обработан частично.")
        status="passed" if passed else "failed"
        return CriterionEvaluation(criterion_id=criterion.criterion_id,status=status,applicability="applicable",
            rationale=f"Детерминированная проверка {method}: измерено {observed}, порог {criterion.threshold}.",
            evidence_basis="deterministic_measure",violations=[] if passed else [f"{method}:{observed}:{criterion.threshold}"],
            recommendations=[] if passed else [f"Исправить измеримое ограничение {method}={criterion.threshold}."])

    @staticmethod
    def _merge_evaluations(criterion: PolicyCriterion, drafts: list[tuple[int,CriterionEvaluationDraft,list[_Span]]],
                           *, full_coverage: bool, total_chunks: int) -> CriterionEvaluation:
        considered=[];rationales=[];supporting=[];violating=[];applicability_evidence=[]
        violations=[];recommendations=[];valid_statuses=[];applicability_by_chunk={};invalid_quote=False
        records=[]
        all_text="\n".join(dict.fromkeys(span.text for _,_,context in drafts for span in context))
        overall_signal=_condition_signal(all_text,criterion.applicability_condition or "") if criterion.kind=="conditional" else None
        for chunk_index,draft,context in drafts:
            if draft.criterion_id!=criterion.criterion_id:continue
            considered.append(chunk_index)
            support,invalid_support=MethodologicalModerationAgent._verify_claims(draft.evidence,context)
            app,invalid_app=MethodologicalModerationAgent._verify_claims(draft.applicability_evidence,context)
            violation,invalid_violation=MethodologicalModerationAgent._verify_claims(draft.violation_evidence,context)
            negated_support=[item for item in support if _claim_is_negated(item.quote,criterion)]
            if negated_support:
                support=[item for item in support if item not in negated_support]
                rationales.append("A cited mention explicitly negates the required element and was not counted as support.")
            invalid_quote|=invalid_support or invalid_app or invalid_violation
            app_text=" ".join(claim.quote for claim in draft.applicability_evidence)
            app_signal=_condition_signal(app_text,criterion.applicability_condition or "") if app_text else None
            explicit=draft.applicability
            if criterion.kind!="conditional":
                # Unconditional rules are always applicable; a model cannot
                # suppress one by returning not_applicable/unknown.
                applicability_by_chunk[chunk_index]="applicable"
                if explicit in {"not_applicable","unknown",None}:
                    rationales.append("Unconditional criterion applicability was normalized to applicable.")
                if draft.status!="not_applicable":
                    records.append((chunk_index,draft,support,violation))
            elif explicit=="applicable":
                # Do not accept a generic/unrelated verified quote as proof of
                # the condition. The citation must contain a relevant trigger.
                if app and app_signal is True and overall_signal is not False:
                    applicability_by_chunk[chunk_index]="applicable"
                    applicability_evidence.extend(app)
                    records.append((chunk_index,draft,support,violation))
                else:
                    applicability_by_chunk[chunk_index]="unknown"
                    rationales.append("Applicability was claimed without a verified condition-specific citation.")
            elif explicit=="unknown":
                # Explicit uncertainty is authoritative and is never upgraded
                # from rationale text alone.
                applicability_by_chunk[chunk_index]="unknown"
            else:
                # Missing or explicitly not_applicable may be normalized only
                # after complete review, with a specific absence basis and no
                # contradictory positive condition signal.
                # The narrow legacy adapter encodes the old duplicate status in
                # rationale while leaving applicability absent. Require the
                # same full-review and criterion-specific basis as native N/A.
                reported_absence=(explicit=="not_applicable" or draft.status=="not_applicable"
                    or draft.rationale.startswith("Legacy not_applicable status normalized;"))
                absence_basis=(overall_signal is False or
                    (draft.absence_after_full_review and
                     _rationale_supports_absence(draft.rationale,criterion.applicability_condition or "")))
                if (reported_absence and full_coverage and total_chunks>0 and absence_basis
                        and overall_signal not in {True,"conflict"}):
                    applicability_by_chunk[chunk_index]="not_applicable"
                elif explicit is None and app and app_signal is True and overall_signal is not False:
                    # Narrow legacy normalization: a missing applicability field
                    # can be inferred as applicable only from a verified quote
                    # that actually names the conditional trigger.
                    applicability_by_chunk[chunk_index]="applicable"
                    applicability_evidence.extend(app)
                    records.append((chunk_index,draft,support,violation))
                else:
                    applicability_by_chunk[chunk_index]="unknown"
            if applicability_by_chunk.get(chunk_index)=="applicable":
                supporting.extend(support);violating.extend(violation)
                if draft.status=="failed":violations.extend(draft.violations)
                recommendations.extend(draft.recommendations)
            if draft.rationale:rationales.append(draft.rationale)

        if criterion.ambiguous or criterion.mandatory is None or not criterion.source_quote_verified:
            applicability="unknown";status="ambiguous" if criterion.ambiguous or criterion.mandatory is None else "insufficient_evidence"
        elif criterion.kind!="conditional":
            applicability="applicable"
            status="insufficient_evidence"
        elif any(value=="applicable" for value in applicability_by_chunk.values()):
            applicability="applicable";status="insufficient_evidence"
        elif (full_coverage and total_chunks>0 and overall_signal is False
              and not any(draft.applicability=="unknown" for _,draft,_ in drafts)):
            # Explicit, source-grounded negation in the complete material is
            # sufficient to resolve absence across all reviewed chunks.
            applicability="not_applicable";status="not_applicable"
        elif (full_coverage and total_chunks>0 and set(applicability_by_chunk)==set(range(total_chunks))
              and all(value=="not_applicable" for value in applicability_by_chunk.values())):
            applicability="not_applicable";status="not_applicable"
        else:
            applicability="unknown";status="insufficient_evidence"

        if applicability=="applicable" and status!="ambiguous":
            pass_statuses=[item for item in records if item[1].status=="passed" and item[2]]
            violation_statuses=[item for item in records if item[1].status=="failed" and item[3]]
            if pass_statuses and violation_statuses:
                status="ambiguous";supporting=[];violating=[]
                rationales.append("Chunks report conflicting supported pass and violation findings.")
            elif violation_statuses:
                status="failed"
            elif pass_statuses:
                status="passed"
            else:
                absence_chunks={index for index,draft,_,_ in records
                    if draft.status=="failed" and draft.absence_after_full_review}
                if (full_coverage and total_chunks>0 and absence_chunks==set(range(total_chunks))
                    and {item[0] for item in records}==set(range(total_chunks))):
                    status="failed"
                elif any(draft.status=="ambiguous" for _,draft,_,_ in records):status="ambiguous"
                else:status="insufficient_evidence"

        if invalid_quote:
            status="insufficient_evidence" if status not in {"ambiguous","not_applicable"} else status
            rationales.append("A proposed citation did not match its own source span and was discarded.")
        if applicability=="unknown":rationales.append("Applicability could not be established from the available source material.")
        if criterion.kind!="conditional" and any(draft.applicability in {"not_applicable","unknown"} for _,draft,_ in drafts):
            rationales.append("Unconditional criteria are always applicable; the model applicability value was disregarded.")
        if status=="failed" and not violating and not (full_coverage and total_chunks>0 and
                {index for index,draft,_,_ in records if draft.status=="failed" and draft.absence_after_full_review}==set(range(total_chunks))):
            status="insufficient_evidence"
        evidence_basis=("complete_context_absence" if status=="failed" and not violating else
            "quoted_source" if status in {"passed","failed"} else "none")
        unique=lambda items:list({json.dumps(item.model_dump(mode="json"),sort_keys=True,ensure_ascii=False):item for item in items}.values())
        return CriterionEvaluation(criterion_id=criterion.criterion_id,status=status,applicability=applicability,
            applicability_evidence=unique(applicability_evidence),
            rationale=" ".join(dict.fromkeys(rationales))[:220] or "Insufficient verified evidence for this criterion.",
            evidence=unique(supporting) if status=="passed" else [],
            violation_evidence=unique(violating) if status=="failed" else [],
            evidence_basis=evidence_basis,violations=list(dict.fromkeys(violations))[:2],
            recommendations=list(dict.fromkeys(recommendations))[:2],chunks_considered=list(dict.fromkeys(considered)))

    @staticmethod
    def _score(policy: ModerationPolicy, evaluations: list[CriterionEvaluation]) -> ScoreSummary:
        by_id={item.criterion_id:item for item in evaluations}
        applicable=[criterion for criterion in policy.criteria if by_id.get(criterion.criterion_id)
            and by_id[criterion.criterion_id].applicability=="applicable"]
        checked=[criterion for criterion in applicable if by_id[criterion.criterion_id].status in {"passed","failed"}]
        passed=sum(by_id[item.criterion_id].status=="passed" for item in checked)
        failed=sum(by_id[item.criterion_id].status=="failed" for item in checked)
        unknown=sum(by_id[item.criterion_id].status in {"insufficient_evidence","ambiguous"} for item in applicable)
        na=sum(by_id[item.criterion_id].applicability=="not_applicable" for item in policy.criteria if item.criterion_id in by_id)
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
        total_criteria=len(policy.criteria)
        resolved=sum(by_id.get(item.criterion_id) is not None and
            by_id[item.criterion_id].applicability in {"applicable","not_applicable"} for item in policy.criteria)
        return ScoreSummary(score=score,method=method,applicable_criteria=len(applicable),
            checked_criteria=len(checked),passed=passed,failed=failed,unknown=unknown,
            not_applicable=na,coverage=coverage,weighted=explicit_weights,
            unknown_applicability=sum(by_id.get(item.criterion_id) is None or
                by_id[item.criterion_id].applicability=="unknown" for item in policy.criteria),
            total_criteria=total_criteria,applicability_resolved_criteria=resolved,
            applicability_resolution_coverage=resolved/total_criteria if total_criteria else 0.0)

    @staticmethod
    def _decision(policy: ModerationPolicy, evaluations: list[CriterionEvaluation],
                  material_coverage: dict[str,Any]) -> Literal["approved","rejected","needs_review"]:
        by_id={item.criterion_id:item for item in evaluations}
        eligible=policy.approval_eligibility_basis in {"complete_model_attested", "complete_simple_coverage"}
        verified_failure=eligible and any(c.mandatory is True and not c.ambiguous and
            by_id.get(c.criterion_id) is not None and by_id[c.criterion_id].status=="failed" and
            by_id[c.criterion_id].applicability=="applicable" and
            by_id[c.criterion_id].evidence_basis in {"quoted_source","complete_context_absence","deterministic_measure"}
            for c in policy.criteria)
        if verified_failure:return "rejected"
        if not eligible or not policy.usable_for_evaluation or not policy.criteria:return "needs_review"
        if material_coverage.get("status")!="complete":return "needs_review"
        if any(c.ambiguous or c.mandatory is None for c in policy.criteria):return "needs_review"
        # A missing optional recommendation may lower score coverage, but by
        # itself it does not prevent approval. Mandatory criteria must resolve.
        for criterion in policy.criteria:
            evaluation=by_id.get(criterion.criterion_id)
            if evaluation is None:
                if criterion.mandatory is True:return "needs_review"
                continue
            if criterion.mandatory is True:
                if evaluation.applicability=="unknown":return "needs_review"
                if criterion.kind!="conditional" and evaluation.applicability=="not_applicable":return "needs_review"
                if evaluation.status in {"insufficient_evidence","ambiguous"}:return "needs_review"
                if evaluation.status not in {"passed","not_applicable"}:return "needs_review"
        return "approved"

    def _analysis_digest(self, analysis: MaterialAnalysisResult, enriched: EnrichedMaterial) -> str:
        record=analysis.record.model_dump(mode="json")
        # Moderation outputs must not invalidate their own cache when an updated row is replayed.
        record.pop("moderation_status",None);record.pop("moderation_score",None)
        def result_content(items, fields):
            return [{key:data.get(key) for key in fields if key in data}
                for data in (item.model_dump(mode="json") for item in items)]
        def stable_locator(value):
            if isinstance(value,dict):
                return {key:stable_locator(item) for key,item in value.items()
                    if key.casefold() not in {"path","file","uri","timestamp","created_at","processed_at","duration_seconds"}}
            if isinstance(value,list):return [stable_locator(item) for item in value]
            return value
        return _sha({"record":record,"input_digest":analysis.metadata.input_digest,
            "content_provenance":[{"source_id":item.source_id,"artifact_id":item.artifact_id,
                "kind":item.kind,"locator":stable_locator(item.locator),"sha256":item.sha256} for item in analysis.metadata.content_provenance],
            "completeness":analysis.metadata.completeness,"analysis_status":analysis.metadata.status,
            "ocr":result_content(enriched.ocr_results,("source_id","artifact_id","status","text","blocks","error")),
            "asr":result_content(enriched.asr_results,("source_id","artifact_id","status","segments","language","error")),
            "vision":result_content(enriched.vision_results,("source_id","artifact_id","status","description","structured_result","error")),
            "subtitles":[{key:item.get(key) for key in ("source_id","artifact_id","text","start_seconds","end_seconds") if key in item}
                for item in enriched.subtitles],"enrichment_status":enriched.processing_status})

    def moderate(self, analysis: MaterialAnalysisResult, enriched: EnrichedMaterial, policy: ModerationPolicy,
                 *, force: bool = False, deadline: float | None = None) -> tuple[MaterialAnalysisResult,ModerationResult]:
        started=time.perf_counter();warnings=[];errors=[];operations=[]
        if analysis.record.id!=enriched.material_id:
            raise ValueError("MaterialAnalysisResult and EnrichedMaterial IDs do not match")
        analysis_digest=self._analysis_digest(analysis,enriched)
        policy_digest=moderation_policy_digest(policy)
        model_digest=self._model_digest()
        system_prompt=_read_prompt("system.txt");evaluation_prompt=_read_prompt("evaluate_policy.txt")
        schema_hash=_sha(CriterionEvaluationBatch.model_json_schema())
        model_cache_safe=getattr(self.provider,"provider_name",self.config.ai.provider)!="ollama" or bool(model_digest)
        cache_identity=_sha({"analysis_digest":analysis_digest,"policy_digest":policy_digest,"model":self.model,
            "model_digest":model_digest,"rule_version":MODERATION_ANALYZER_VERSION,
            "system_prompt_sha256":_sha(system_prompt),"evaluation_prompt_sha256":_sha(evaluation_prompt),
            "schema_hash":schema_hash,"prompt_version":MODERATION_PROMPT_VERSION,
            "schema_version":MODERATION_SCHEMA_VERSION,"policy_prompt_version":POLICY_PROMPT_VERSION,
            "parameters":{"num_ctx":self.config.ai.num_ctx,"num_predict":self.config.ai.num_predict,
                "temperature":self.config.ai.temperature,"think":self.config.ai.think,
                "max_chunks":self.mcfg.max_chunks,"chunk_chars":self.mcfg.chunk_chars,
                "reserve_context_tokens":self.mcfg.reserve_context_tokens,"score_method":self.mcfg.score_method,
                "unknown_criteria_policy":self.mcfg.unknown_criteria_policy,
                "max_input_chars":self.config.ai.max_input_chars,
                "timeout_seconds":self.config.ai.timeout_seconds,"max_retries":self.config.ai.max_retries}})
        result_cache=self.mcfg.cache_dir/"results"/f"{cache_identity}.json"
        if self.mcfg.cache_enabled and model_cache_safe and not force and result_cache.is_file():
            try:cached_text=result_cache.read_text(encoding="utf-8")
            except OSError as exc:
                warnings.append(f"moderation_result_cache_read_error:{type(exc).__name__}")
            else:
                try:cached=ModerationResult.model_validate_json(cached_text)
                except (ValueError,ValidationError) as exc:
                    warnings.append(f"moderation_result_cache_deserialization_error:{type(exc).__name__}")
                else:
                    if cached.cache_identity!=cache_identity:
                        warnings.append("moderation_result_cache_key_mismatch")
                    elif cached.status!="success":
                        warnings.append(f"moderation_result_cache_status_rejected:{cached.status}")
                    else:
                        historical=[op.model_copy(update={"usage_is_historical":True}) for op in cached.operations]
                        hist_calls=sum(op.model_call_count for op in cached.operations)
                        hist_tokens=sum(int((op.usage or {}).get("prompt_eval_count",0) or 0)+
                            int((op.usage or {}).get("eval_count",0) or 0) for op in cached.operations)
                        cached=cached.model_copy(update={"cache_status":"hit","duration_seconds":time.perf_counter()-started,
                            "operations":historical,"usage":{"model_calls_current":0,"tokens_current":0,
                                "model_calls_historical":hist_calls,"tokens_historical":hist_tokens,
                                "cache_hits":0,"cache_misses":0,"result_cache_hits":1,
                                "operation_cache_hits":0,"operation_cache_misses":0}})
                        updated=analysis.model_copy(update={"record":analysis.record.model_copy(update={
                            "moderation_status":cached.decision,"moderation_score":cached.score})})
                        return updated,cached
        if self.mcfg.cache_enabled and not model_cache_safe:
            warnings.append("moderation_result_cache_bypassed:model_digest_unavailable")
        if not policy.usable_for_evaluation or policy.extraction_status not in {"success", "partial"} or not policy.criteria:
            warnings.append("policy_unusable_or_unavailable; material evaluation skipped")
            evaluations=[CriterionEvaluation(criterion_id=item.criterion_id,
                status="ambiguous" if item.ambiguous else "insufficient_evidence",
                rationale="Политика извлечена не полностью либо её происхождение не подтверждено.") for item in policy.criteria]
            coverage={"status":"partial","chunks_total":0,"chunks_processed":0,"chunks_skipped":0,"coverage_by_chunks":0.0,"coverage_by_chars":0.0}
            score=self._score(policy,evaluations);decision="needs_review";status="unavailable" if policy.extraction_status=="unavailable" else "partial"
            warnings.extend(policy.extraction_warnings)
            return self._finish(analysis,policy,analysis_digest,policy_digest,cache_identity,evaluations,coverage,
                score,decision,status,operations,warnings,errors,started,model_digest,cache_status="disabled" if not self.mcfg.cache_enabled else "miss")
        if not policy.complete:
            warnings.append("policy_incomplete_but_usable; evaluation proceeds; automatic decision requires explicit eligibility basis")
            warnings.extend(policy.extraction_warnings)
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
        def compact_criterion(item):
            value={"criterion_id":item.criterion_id,"name":item.name,"rule":item.description,
                "kind":item.kind,"mandatory":item.mandatory}
            if item.applicability_condition:value["condition"]=item.applicability_condition
            return value
        compact_size=lambda item:len(json.dumps(compact_criterion(item),ensure_ascii=False,separators=(",",":")))
        policy_budget=sum(compact_size(item) for item in semantic_criteria)+200
        context_budget=char_budget-policy_budget
        if context_budget<200 and semantic_criteria:
            # Pack several criteria per request group instead of dropping criteria or overflowing context.
            groups=[];group=[];group_chars=0;single_budget=max(200,char_budget-250)
            for criterion in semantic_criteria:
                cost=compact_size(criterion)+100
                if group and group_chars+cost>single_budget:groups.append(group);group=[];group_chars=0
                group.append(criterion);group_chars+=cost
            if group:groups.append(group)
            semantic_groups=groups
            context_budget=max(200,char_budget-max(compact_size(item)+100 for group in groups for item in group)-200)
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
                    criteria=json.dumps([compact_criterion(item) for item in criterion_group],ensure_ascii=False,separators=(",",":")),
                    analysis_context=json.dumps(self._analysis_context(analysis,enriched),ensure_ascii=False,separators=(",",":")),
                    material_context=json.dumps([{"span_id":item.span_id,"kind":item.kind,"text":item.text}
                        for item in context],ensure_ascii=False,separators=(",",":")),
                    material_coverage=json.dumps({"selected_chunk":chunk_index,"chunks_total":len(chunks),
                        "all_selected":len(selection_skips)==0},ensure_ascii=False))
                full_request_chars=len(prompt)+len(_read_prompt("system.txt"))+len(schema_text)
                if full_request_chars>self.config.ai.max_input_chars or full_request_chars>token_char_budget:
                    failed.append(chunk_index);warnings.append("moderation_prompt_exceeds_configured_input_limit");continue
                refs={"source_ids":list(dict.fromkeys(span.source_id for span in context if span.source_id)),
                      "artifact_ids":list(dict.fromkeys(span.artifact_id for span in context if span.artifact_id)),
                      "criteria_ids":[item.criterion_id for item in criterion_group]}
                op=self._call(prompt,schema=CriterionEvaluationBatch,operation_type="methodological_moderation",
                    cache_context={"analysis_digest":analysis_digest,"policy_digest":policy_digest,
                        "criteria_ids":[item.criterion_id for item in criterion_group],"chunk_index":chunk_index,
                        "context_spans":_sha([{"span_id":item.span_id,"kind":item.kind,"text":item.text,
                            "source_id":item.source_id,"artifact_id":item.artifact_id} for item in context]),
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
            evaluation=self._merge_evaluations(criterion,per_criterion,full_coverage=full_coverage,total_chunks=len(chunks))
            if criterion.kind=="conditional" and criterion.verification_method in {"min_chars","max_chars","min_words","max_words"}:
                if evaluation.applicability=="applicable":
                    measured=self._deterministic_evaluation(criterion,analysis.record,complete_input=complete_input)
                    if measured is not None:evaluation=measured.model_copy(update={
                        "applicability":"applicable","applicability_evidence":evaluation.applicability_evidence,
                        "chunks_considered":evaluation.chunks_considered})
                elif evaluation.applicability=="unknown":
                    evaluation=evaluation.model_copy(update={"status":"insufficient_evidence"})
            evaluations.append(evaluation)
        successful_calls=sum(item.status=="success" for item in operations)
        if failed_unique and not successful_calls:status="failed"
        elif failed_unique or skipped or analysis.metadata.status!="success" or enriched.processing_status!="success":
            status="partial"
        else:status="success"
        if status=="success" and (policy.extraction_status!="success" or not policy.complete):
            status="partial"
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
            "result_cache_hits":0,
            "operation_cache_hits":sum(item.cache_status=="hit" for item in operations),
            "operation_cache_misses":sum(item.cache_status=="miss" for item in operations),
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
            policy_assessment={"source_extraction_complete":policy.source_text_complete,
                "source_text_available":policy.source_text_available,
                "structural_validity":policy.structure_valid,"interpretation_consistency":policy.interpretation_consistent,
                "model_attested_coverage":policy.model_attested_coverage,"normative_coverage":policy.normative_coverage,
                "normative_fragments":policy.normative_fragments,"usable_for_evaluation":policy.usable_for_evaluation,
                "approval_eligibility_basis":policy.approval_eligibility_basis},
            material_coverage=coverage,provider=getattr(self.provider,"provider_name",self.config.ai.provider),
            model=self.model,model_digest=model_digest,cache_status=cache_status,cache_identity=cache_identity,
            operations=operations,duration_seconds=time.perf_counter()-started,usage=usage,
            warnings=list(dict.fromkeys(warnings)),errors=list(dict.fromkeys(errors)),created_at=now)
        updated_record=analysis.record.model_copy(update={"moderation_status":decision,"moderation_score":score.score})
        updated_analysis=analysis.model_copy(update={"record":updated_record})
        provider_is_ollama=getattr(self.provider,"provider_name",self.config.ai.provider)=="ollama"
        if self.mcfg.cache_enabled and result.status=="success" and (not provider_is_ollama or bool(model_digest)):
            _atomic_json(self.mcfg.cache_dir/"results"/f"{cache_identity}.json",result.model_dump(mode="json"))
        return updated_analysis,result


_NOT_RESOLVED=object()


def save_moderation_result(result: ModerationResult, output_dir: Path) -> Path:
    output_dir=Path(output_dir);path=output_dir/"materials"/f"{result.material_id}.json"
    _atomic_json(path,result.model_dump(mode="json"));return path

