"""Fast contract checks for deterministic PostgreSQL acceptance fixtures."""
from datetime import datetime, timezone
import hashlib
import uuid

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, MaterialAnalysisResult
from eduagent.moderation import (CriterionEvaluation, ModerationPolicy, ModerationResult,
    PolicyCriterion, PolicyExtractionReport, ScoreSummary, VerifiedEvidence)
from eduagent.multimodal_models import EnrichedMaterial


def test_acceptance_analysis_source_ids_live_in_metadata_contract():
    now=datetime.now(timezone.utc)
    record=AnalyticalRecord(id="fixture-material",subject="Тест",topic="Контракт",
        content="Содержимое acceptance fixture.",annotation="Аннотация acceptance fixture.",
        lesson_type="theory",moderation_status="pending")
    metadata=AnalysisMetadata(material_id=record.id,source_ids=["fixture-source"],
        input_digest="a"*64,model="typed-acceptance-double",status="success",
        started_at=now,finished_at=now,duration_seconds=0)
    analysis=MaterialAnalysisResult(record=record,metadata=metadata)

    assert analysis.metadata.source_ids == ["fixture-source"]
    assert not hasattr(analysis,"source_ids")
    evidence=VerifiedEvidence(span_id="fixture-span",source_id=analysis.metadata.source_ids[0],
        kind="text",locator={"offset":0},quote=analysis.record.content)
    evaluation=CriterionEvaluation(criterion_id="fixture-criterion",status="passed",
        applicability="applicable",rationale="Fixture evidence is tied to its source.",
        evidence=[evidence],evidence_basis="quoted_source")
    assert evaluation.evidence[0].source_id == metadata.source_ids[0]

    enriched=EnrichedMaterial(material_id=record.id,title="Fixture",source_ids=metadata.source_ids,
        original_envelope={"source_ids":metadata.source_ids},original_text=record.content,
        processing_status="success",artifact_coverage={"text_status":"complete"})
    criterion=PolicyCriterion(criterion_id="fixture-criterion",name="Цель",
        description="Наличие цели",original_wording="Материал содержит цель обучения.",
        kind="mandatory",mandatory=True,source_quote="Материал содержит цель обучения.",
        source_quote_verified=True,interpretation_source="deterministic_quote_rule")
    policy=ModerationPolicy(policy_id="fixture-policy",source_digest="b"*64,
        source_path="fixture.txt",source_text_path="fixture.txt",source_text_sha256="b"*64,
        criteria=[criterion],extraction_status="success",complete=True,provenance=[],
        source_text_complete=True,source_text_available=True,structure_valid=True,
        interpretation_consistent=True,model_attested_coverage=True,normative_coverage="complete_simple",
        usable_for_evaluation=True,approval_eligibility_basis="complete_simple_coverage",
        semantic_completeness="model_attested",cache_identity="b"*64,created_at=now)
    extraction=PolicyExtractionReport(policy=policy,cache_hit=False,duration_seconds=0)
    result=ModerationResult(moderation_id=str(uuid.uuid4()),material_id=record.id,
        analysis_digest=hashlib.sha256(record.content.encode()).hexdigest(),policy_digest="c"*64,
        status="success",decision="approved",score=100,score_summary=ScoreSummary(score=100,
            method="acceptance_fixture",applicable_criteria=1,checked_criteria=1,passed=1,
            failed=0,unknown=0,not_applicable=0,coverage=1,weighted=False,total_criteria=1,
            applicability_resolved_criteria=1,applicability_resolution_coverage=1),
        evaluations=[evaluation],policy_complete=True,material_coverage={"status":"complete"},
        provider="acceptance-double",model="deterministic",cache_identity="c"*64,
        duration_seconds=0,created_at=now)
    assert enriched.source_ids == metadata.source_ids
    assert extraction.policy.criteria[0].criterion_id == result.evaluations[0].criterion_id

