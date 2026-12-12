import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from types import SimpleNamespace
from typer.testing import CliRunner

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, MaterialAnalysisResult
from eduagent.cli import app
from eduagent.config import load_config
from eduagent.moderation import (CriterionExtractionBatch, MethodologicalModerationAgent, _condition_interpretation, _numeric_constraints,
    PolicyCriterion, CriterionEvaluation, CriterionEvaluationDraft, CriterionEvaluationBatch, ModerationPolicy, _normative_fragments)
from eduagent.multimodal_models import ASRResult, ASRSegment, EnrichedMaterial, OCRResult, VisionResult
from eduagent.providers.base import Capabilities
from eduagent.inventory import inventory_paths
from scripts.benchmark_moderation import evaluation_diagnostics, select_benchmark_paths


POLICY_TEXT=("# Синтетическая демонстрационная методичка — не требования чемпионата.\n\n"
    "Материал обязан содержать учебную цель.\n"
    "Рекомендуется привести пример.\n"
    "Если используются формулы, поясните переменные.\n"
    "Материал должен содержать не менее 20 слов.\n"
    "Это тестовый документ.\n")


class ModerationFakeProvider:
    provider_name="test-provider"
    capabilities=Capabilities(generate_structured=True)
    think=False;num_ctx=4096;num_predict=512;temperature=0;keep_alive="10m";max_retries=0

    def __init__(self):self.calls=0;self.prompts=[];self.invalid_quote=False;self.truncated=False
    def require(self,capability,model):
        if capability!="generate_structured":raise AssertionError(capability)
    def model_digest(self,model):return "fake-moderation-model-digest"
    def generate_structured(self,prompt,*,model,schema,system=None,options=None):
        self.calls+=1;self.prompts.append((prompt,system));title=schema.get("title")
        if self.truncated:
            return {"done":True,"done_reason":"length","message":{"content":"{"}}
        if title=="CriterionExtractionBatch":
            criteria=[
                {"name":"Учебная цель","description":"В материале должна быть обозначена учебная цель.",
                 "kind":"mandatory","mandatory":True,
                 "verification_method":"semantic","source_quote":"Материал обязан содержать учебную цель."},
                {"name":"Пример","description":"Включение примера рекомендуется.",
                 "kind":"recommendation","mandatory":False,
                 "verification_method":"semantic","source_quote":"Рекомендуется привести пример."},
                {"name":"Пояснение формул","description":"Пояснять переменные при наличии формул.",
                 "kind":"conditional","mandatory":True,
                 "applicability_condition":"Материал содержит формулы.","verification_method":"semantic",
                 "source_quote":"Если используются формулы, поясните переменные."},
                {"name":"Минимальный объём","description":"Минимальная длина материала составляет 20 слов.",
                 "kind":"mandatory","mandatory":True,
                 "verification_method":"min_words","threshold":20,
                 "source_quote":"Материал должен содержать не менее 20 слов."},
            ]
            payload={"criteria":criteria,"ambiguity_notes":[],"coverage_assessment":"complete"}
        elif title=="CriterionEvaluationBatch":
            criteria=json.loads(prompt.split("Критерии:\n",1)[1].split("\n\nDerived context",1)[0])
            spans=json.loads(prompt.split("Source spans; цитируй span_id и текст точно:\n",1)[1].split("\n\nПокрытие:",1)[0])
            all_selected=json.loads(prompt.split("Покрытие:\n",1)[1])["all_selected"]
            evaluations=[]
            for criterion in criteria:
                name=criterion["name"]
                if name=="Учебная цель":
                    quote=next((part for span in spans for part in ["Цель обучения"] if part.casefold() in span["text"].casefold()),None)
                    status="passed" if quote else "failed" if all_selected else "insufficient_evidence"
                elif name=="Пример":
                    quote=next((part for span in spans for part in ["пример"] if part.casefold() in span["text"].casefold()),None)
                    status="passed" if quote else "failed" if all_selected else "insufficient_evidence"
                else:
                    quote=next((part for span in spans for part in ["формул"] if part.casefold() in span["text"].casefold()),None)
                    status="passed" if quote else "not_applicable"
                if self.invalid_quote and status=="passed":quote="цитата, которой в контексте нет"
                citation=[]
                if quote:
                    span=next(item for item in spans if quote.casefold() in item["text"].casefold()) if not self.invalid_quote else spans[0]
                    citation=[{"span_id":span["span_id"],"quote":quote}]
                applicability="applicable"
                applicability_citation=[]
                if criterion.get("kind")=="conditional":
                    if status=="not_applicable":
                        applicability="not_applicable"
                        if criterion.get("condition"):
                            reason=f"Условие «{criterion['condition']}» отсутствует после полного просмотра."
                        else:
                            reason="Условие отсутствует после полного просмотра."
                    else:
                        applicability="applicable"
                        applicability_citation=citation
                        reason="Основание проверено в переданном фрагменте."
                else:
                    reason="Основание проверено в переданном фрагменте."
                evaluations.append({"criterion_id":criterion["criterion_id"],"status":status,
                    "applicability":applicability,"applicability_evidence":applicability_citation,
                    "violation_evidence":citation if status=="failed" else [],
                    "rationale":reason,"evidence":citation,
                    "absence_after_full_review":status in {"failed","not_applicable"} and all_selected,
                    "violations":["Требование не обнаружено во всём проверенном материале."] if status=="failed" else [],
                    "recommendations":[]})
            payload={"evaluations":evaluations}
        else:raise AssertionError(f"Unexpected schema: {title}")
        return {"done":True,"done_reason":"stop","prompt_eval_count":123,"eval_count":44,
            "total_duration":500_000_000,"eval_duration":300_000_000,
            "message":{"content":json.dumps(payload,ensure_ascii=False)}}


def make_cfg(tmp_path,**moderation_updates):
    cfg=load_config("configs/local.yaml")
    mod=cfg.moderation.model_copy(update={"output_dir":tmp_path/"moderation-out",
        "cache_dir":tmp_path/"moderation-cache",**moderation_updates})
    return cfg.model_copy(update={"moderation":mod})


def make_analysis(text="Цель обучения — объяснить основы темы. Приведём простой пример. Материал рассматривает ключевые понятия, последовательность действий и результат занятия для самостоятельной практики.",
                  *,material_id="m1",status="success"):
    now=datetime.now(timezone.utc);sid=f"source-{material_id}"
    record=AnalyticalRecord(id=material_id,subject="Предмет",topic="Тема",content=text,
        annotation="Краткая аннотация учебного материала.",lesson_type="theory")
    metadata=AnalysisMetadata(material_id=material_id,source_ids=[sid],input_digest="a"*64,
        model="qwen3.5:4b",status=status,structural_validation_status="passed",
        started_at=now,finished_at=now,duration_seconds=0)
    result=MaterialAnalysisResult(record=record,metadata=metadata)
    enriched=EnrichedMaterial(material_id=material_id,title="Тест",source_ids=[sid],
        original_envelope={"material_id":material_id,"source_ids":[sid],"source_files":[],
            "blocks":[{"type":"paragraph","text":text,"source_id":sid,"block_index":0}],
            "tables":[],"artifacts":[],"requires_analysis":[]},original_text=text,
        processing_status=status,warnings=[],errors=[])
    return result,enriched


def make_agent(tmp_path,provider=None,**updates):
    provider=provider or ModerationFakeProvider()
    return MethodologicalModerationAgent(make_cfg(tmp_path,**updates),provider=provider),provider


def write_policy(tmp_path,text=POLICY_TEXT,name="policy.md"):
    path=tmp_path/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text,encoding="utf-8");return path


def test_real_local_yaml_has_strict_optional_methodology_config():
    cfg=load_config("configs/local.yaml")
    assert cfg.moderation.enabled and cfg.moderation.model=="qwen3.5:4b"
    assert cfg.moderation.requirements_path is None
    with pytest.raises(Exception):cfg.moderation.model_validate({"unexpected":True})


def test_policy_extraction_validates_exact_source_quotes_and_reuses_policy_cache(tmp_path):
    path=write_policy(tmp_path)
    agent,provider=make_agent(tmp_path)
    first=agent.extract_policy(path)
    assert first.policy.extraction_status=="success" and first.policy.complete
    assert len(first.policy.criteria)==4 and all(item.source_quote_verified for item in first.policy.criteria)
    assert first.policy.source_digest and Path(first.policy.source_text_path).read_text(encoding="utf-8").startswith("# Синтетическая")
    assert first.policy.provenance[0]["source_id"]
    calls=provider.calls
    second=agent.extract_policy(path)
    assert second.cache_hit and provider.calls==calls
    assert second.policy.policy_id==first.policy.policy_id


def test_policy_cache_invalidates_when_requirements_change(tmp_path):
    path=write_policy(tmp_path)
    agent,provider=make_agent(tmp_path)
    first=agent.extract_policy(path)
    path.write_text(POLICY_TEXT+"Дополнение: материал должен иметь заключение.\n",encoding="utf-8")
    second=agent.extract_policy(path)
    assert not second.cache_hit
    assert second.policy.source_digest!=first.policy.source_digest
    assert provider.calls==2


def test_missing_empty_unsupported_and_corrupt_requirements_never_fake_policy(tmp_path):
    agent,_=make_agent(tmp_path)
    missing=agent.extract_policy(tmp_path/"absent.md")
    assert missing.policy.extraction_status=="unavailable" and not missing.policy.complete
    assert not missing.policy.criteria
    empty=write_policy(tmp_path,"",name="empty.md")
    assert agent.extract_policy(empty).policy.extraction_status=="failed"
    unsupported=write_policy(tmp_path,"body",name="policy.xlsx")
    assert agent.extract_policy(unsupported).policy.extraction_status=="failed"
    corrupt=write_policy(tmp_path,"not a docx zip",name="broken.docx")
    assert agent.extract_policy(corrupt).policy.extraction_status=="failed"


def test_moderation_decisions_score_and_cache_replay_without_changing_content(tmp_path):
    provider=ModerationFakeProvider();agent,provider=make_agent(tmp_path,provider)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    analysis,enriched=make_analysis()
    original_content=analysis.record.content
    updated,result=agent.moderate(analysis,enriched,policy)
    assert result.status=="success" and result.decision=="approved"
    assert result.score==100 and result.score_summary.checked_criteria==3
    assert result.score_summary.not_applicable==1 and result.score_summary.weighted is False
    assert updated.record.moderation_status=="approved" and updated.record.moderation_score==100
    assert updated.record.content==original_content and updated.record.id==analysis.record.id
    assert updated.record.previous_ids==analysis.record.previous_ids and updated.record.next_ids==analysis.record.next_ids
    calls=provider.calls
    replay,replay_result=agent.moderate(analysis,enriched,policy)
    assert replay_result.cache_status=="hit" and provider.calls==calls
    assert replay_result.usage["model_calls_current"]==0 and replay_result.usage["tokens_current"]==0
    assert replay_result.usage["model_calls_historical"]>0 and replay_result.usage["result_cache_hits"]==1
    assert all(operation.usage_is_historical for operation in replay_result.operations)
    assert replay_result.decision=="approved" and replay.record.content==original_content
    updated_replay,updated_replay_result=agent.moderate(updated,enriched,policy)
    assert updated_replay_result.cache_status=="hit" and provider.calls==calls
    assert updated_replay.record.content==original_content
    policy_with_runtime_path=policy.model_copy(update={"source_path":"D:/random/run/methodology.md",
        "created_at":datetime.now(timezone.utc),"provenance":[{"source_id":"method-source","path":"D:/random/run/methodology.md"}]})
    _,stable_policy_replay=agent.moderate(analysis,enriched,policy_with_runtime_path)
    assert stable_policy_replay.cache_status=="hit" and provider.calls==calls


def test_verified_mandatory_violation_rejects_but_recommendation_is_scored(tmp_path):
    agent,provider=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    analysis,enriched=make_analysis("Этот материал содержит двадцать слов и рассматривает учебную тему без примера.")
    updated,result=agent.moderate(analysis,enriched,policy)
    mandatory=next(item for item in result.evaluations if item.criterion_id==next(c.criterion_id for c in policy.criteria if c.name=="Учебная цель"))
    assert mandatory.status=="failed" and mandatory.evidence_basis=="complete_context_absence"
    assert result.decision==updated.record.moderation_status=="rejected"
    assert result.score is not None and result.score<100


def test_missing_recommendation_can_reduce_score_without_forcing_rejection(tmp_path):
    agent,_=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    text="Цель обучения — объяснить основы. Материал последовательно раскрывает понятия и действия для самостоятельной практики в аудитории. Дополнительно рассматриваются основные определения, задания, упражнения, самостоятельная работа и краткое повторение изученного."
    analysis,enriched=make_analysis(text)
    updated,result=agent.moderate(analysis,enriched,policy)
    recommendation=next(item for item in result.evaluations if item.criterion_id==next(
        c.criterion_id for c in policy.criteria if c.name=="Пример"))
    assert recommendation.status=="failed"
    assert result.decision==updated.record.moderation_status=="approved"
    assert result.score<100


def test_unverified_quote_downgrades_evaluation_and_never_approves(tmp_path):
    provider=ModerationFakeProvider();provider.invalid_quote=True
    agent,_=make_agent(tmp_path,provider)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    analysis,enriched=make_analysis()
    updated,result=agent.moderate(analysis,enriched,policy)
    assert result.decision!="approved"
    assert all(item.quote_verified for evaluation in result.evaluations for item in evaluation.evidence)
    assert any(item.status=="insufficient_evidence" for item in result.evaluations)


def test_partial_upstream_or_incomplete_context_requires_manual_review(tmp_path):
    agent,_=make_agent(tmp_path,chunk_chars=300,max_chunks=1)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    text=" ".join(["Цель обучения объяснена в этом разделе."]*30)
    analysis,enriched=make_analysis(text,material_id="long",status="partial")
    updated,result=agent.moderate(analysis,enriched,policy)
    assert result.material_coverage["coverage_by_chunks"]<1
    assert result.decision=="needs_review" and updated.record.moderation_status=="needs_review"
    assert any(item.status in {"insufficient_evidence","ambiguous"} for item in result.evaluations)


def test_analysis_digest_change_invalidates_moderation_cache(tmp_path):
    agent,provider=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    first,enriched=make_analysis()
    _,result1=agent.moderate(first,enriched,policy)
    changed,_=make_analysis("Цель обучения — другая формулировка. Пример и дополнительные слова для объёма.")
    _,result2=agent.moderate(changed,enriched.model_copy(update={"original_text":changed.record.content,
        "original_envelope":enriched.original_envelope|{"blocks":[{"type":"paragraph","text":changed.record.content,
            "source_id":enriched.source_ids[0],"block_index":0}]}}),policy)
    assert result1.cache_identity!=result2.cache_identity
    assert result2.cache_status=="miss"


def test_result_cache_identity_ignores_runtime_file_path_in_provenance(tmp_path):
    agent,_=make_agent(tmp_path)
    analysis,enriched=make_analysis()
    metadata_a=AnalysisMetadata.model_validate(analysis.metadata.model_dump(mode="python")|{"content_provenance":[{
        "source_id":enriched.source_ids[0],"kind":"text_block","locator":{"file":"C:/temp/run-a/input.txt","block_index":0}}]})
    metadata_b=AnalysisMetadata.model_validate(analysis.metadata.model_dump(mode="python")|{"content_provenance":[{
        "source_id":enriched.source_ids[0],"kind":"text_block","locator":{"file":"D:/another/random/path/input.txt","block_index":0}}]})
    first=analysis.model_copy(update={"metadata":metadata_a});second=analysis.model_copy(update={"metadata":metadata_b})
    assert agent._analysis_digest(first,enriched)==agent._analysis_digest(second,enriched)


def test_truncated_or_invalid_structured_response_is_technical_failure(tmp_path):
    provider=ModerationFakeProvider();agent,_=make_agent(tmp_path,provider)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    analysis,enriched=make_analysis()
    provider.truncated=True
    updated,result=agent.moderate(analysis,enriched,policy,force=True)
    assert result.status=="failed" and result.decision=="needs_review"
    assert updated.record.moderation_status=="needs_review" and result.score is None
    assert not list((tmp_path/"moderation-cache"/"results").glob("*.json"))


def test_rejected_operation_is_successful_and_cacheable(tmp_path):
    agent,_=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    analysis,enriched=make_analysis("Материал содержит двадцать слов и не обозначает цель обучения.")
    _,first=agent.moderate(analysis,enriched,policy)
    assert first.status=="success" and first.decision=="rejected"
    _,second=agent.moderate(analysis,enriched,policy)
    assert second.cache_status=="hit" and second.decision=="rejected"


def test_invalid_policy_model_output_does_not_create_complete_policy(tmp_path):
    class BadPolicyProvider(ModerationFakeProvider):
        def generate_structured(self,prompt,*,model,schema,system=None,options=None):
            self.calls+=1
            return {"done":True,"done_reason":"stop","message":{"content":json.dumps({"criteria":[],"unexpected":1})}}
    agent,_=make_agent(tmp_path,BadPolicyProvider())
    report=agent.extract_policy(write_policy(tmp_path),force=True)
    assert report.policy.extraction_status!="success" and not report.policy.complete


def test_contradictory_requirements_are_preserved_as_ambiguous(tmp_path):
    class ContradictoryProvider(ModerationFakeProvider):
        def generate_structured(self,prompt,*,model,schema,system=None,options=None):
            self.calls+=1
            payload={"criteria":[
                {"name":"Заключение","description":"Требовать заключение.","kind":"mandatory","mandatory":True,
                 "verification_method":"semantic","source_quote":"Материал обязан иметь заключение."},
                {"name":"Заключение","description":"Не требовать заключение.","kind":"exception","mandatory":False,
                  "verification_method":"semantic","source_quote":"Материал не должен иметь заключение."}],"ambiguity_notes":[],"coverage_assessment":"complete"}
            return {"done":True,"done_reason":"stop","message":{"content":json.dumps(payload,ensure_ascii=False)}}
    agent,_=make_agent(tmp_path,ContradictoryProvider())
    path=write_policy(tmp_path,"Материал обязан иметь заключение.\nМатериал не должен иметь заключение.\n")
    policy=agent.extract_policy(path).policy
    assert policy.extraction_status=="partial" and not policy.complete and len(policy.criteria)==2
    assert all(item.ambiguous and item.mandatory is None for item in policy.criteria)
    assert "contradictory_requirements_detected" in policy.extraction_warnings


def test_contradictory_evaluation_status_and_applicability_fail_closed():
    from eduagent.moderation import CriterionEvaluationDraft
    contradictory=CriterionEvaluationDraft.model_validate({"criterion_id":"conditional",
        "status":"passed","applicability":"not_applicable","rationale":"Требование выполнено.",
        "absence_after_full_review":False})
    assert contradictory.status=="passed"
    assert contradictory.applicability=="unknown"
    assert "Contradictory status/applicability" in contradictory.rationale
    legacy=CriterionEvaluationDraft.model_validate({"criterion_id":"legacy",
        "status":"not_applicable","applicability":"applicable","rationale":"Не применяется.",
        "absence_after_full_review":False})
    assert legacy.status=="insufficient_evidence" and legacy.applicability=="unknown"


def test_methodology_source_is_excluded_from_regular_inventory(tmp_path):
    inputs=tmp_path/"inputs";inputs.mkdir()
    requirement=inputs/"methodology.md";requirement.write_text("Synthetic policy",encoding="utf-8")
    lesson=inputs/"lesson.txt";lesson.write_text("Учебный материал",encoding="utf-8")
    files,_=inventory_paths([inputs],exclude_paths=[requirement])
    assert [item.filename for item in files]==["lesson.txt"]


def test_partial_upstream_does_not_fail_minimum_length_from_truncated_text(tmp_path):
    agent,_=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    analysis,enriched=make_analysis("Коротко.",status="partial")
    _,result=agent.moderate(analysis,enriched,policy)
    length_criterion=next(item for item in policy.criteria if item.verification_method=="min_words")
    evaluation=next(item for item in result.evaluations if item.criterion_id==length_criterion.criterion_id)
    assert evaluation.status=="insufficient_evidence"
    assert evaluation.evidence_basis=="none"
    assert result.decision=="needs_review"


def test_uncertain_model_coverage_with_five_covered_rules_still_evaluates_partial_policy(tmp_path):
    source=(POLICY_TEXT+"При лабораторной работе требуется описать безопасность.\n")
    fifth_quote="При лабораторной работе требуется описать безопасность."
    class FiveRuleUncertainProvider(ModerationFakeProvider):
        def generate_structured(self,prompt,*,model,schema,system=None,options=None):
            response=super().generate_structured(prompt,model=model,schema=schema,system=system,options=options)
            if schema.get("title")=="CriterionExtractionBatch":
                payload=json.loads(response["message"]["content"])
                payload["criteria"].append({"name":"Безопасность лабораторной работы",
                    "description":"При лабораторной работе требуется описать безопасность.",
                    "kind":"conditional","mandatory":True,"applicability_condition":"При лабораторной работе",
                    "verification_method":"semantic","source_quote":fifth_quote})
                payload["coverage_assessment"]="uncertain"
                response["message"]["content"]=json.dumps(payload,ensure_ascii=False)
            return response
    provider=FiveRuleUncertainProvider();agent,_=make_agent(tmp_path,provider)
    path=write_policy(tmp_path,source)
    report=agent.extract_policy(path)
    policy=report.policy
    assert len(policy.criteria)==5
    assert not policy.complete and not policy.model_attested_coverage
    assert policy.source_text_complete and policy.structure_valid and policy.interpretation_consistent
    assert policy.normative_coverage=="complete_simple" and policy.usable_for_evaluation
    assert policy.approval_eligibility_basis=="complete_simple_coverage"
    calls=provider.calls
    replay=agent.extract_policy(path)
    assert replay.cache_hit and provider.calls==calls

    analysis,enriched=make_analysis()
    _,result=agent.moderate(analysis,enriched,policy)
    assert result.status=="partial" and result.evaluations
    assert result.material_coverage.get("status")=="complete"
    assert any(op.operation_type=="methodological_moderation" for op in result.operations)
    minimum=next(c for c in policy.criteria if c.verification_method=="min_words")
    minimum_result=next(e for e in result.evaluations if e.criterion_id==minimum.criterion_id)
    assert minimum_result.status=="passed" and minimum_result.evidence_basis=="deterministic_measure"
    assert result.score is not None
    assert result.policy_assessment["approval_eligibility_basis"]=="complete_simple_coverage"
    model_calls=provider.calls
    _,operation_replay=agent.moderate(analysis,enriched,policy)
    assert provider.calls==model_calls
    assert operation_replay.usage["model_calls_current"]==0
    assert operation_replay.usage["operation_cache_hits"]>0

    source_partial=policy.model_copy(update={"source_text_complete":False,"extraction_status":"partial",
        "approval_eligibility_basis":"not_eligible"})
    another_analysis,another_enriched=make_analysis(material_id="source-partial")
    _,source_partial_result=agent.moderate(another_analysis,another_enriched,source_partial)
    assert source_partial.usable_for_evaluation and not source_partial.source_text_complete
    assert any(op.operation_type=="methodological_moderation" for op in source_partial_result.operations)
    assert source_partial_result.decision!="approved"


def test_uncovered_rule_and_unresolved_exception_prevent_automatic_approval(tmp_path):
    class FiveRuleProvider(ModerationFakeProvider):
        def generate_structured(self,prompt,*,model,schema,system=None,options=None):
            response=super().generate_structured(prompt,model=model,schema=schema,system=system,options=options)
            if schema.get("title")=="CriterionExtractionBatch":
                payload=json.loads(response["message"]["content"])
                payload["criteria"].append({"name":"Безопасность лабораторной работы",
                    "description":"Требование для лабораторной работы.","kind":"conditional","mandatory":True,
                    "applicability_condition":"При лабораторной работе","verification_method":"semantic",
                    "source_quote":"При лабораторной работе требуется описать безопасность."})
                payload["coverage_assessment"]="complete"
                response["message"]["content"]=json.dumps(payload,ensure_ascii=False)
            return response
    full=POLICY_TEXT+"При лабораторной работе требуется описать безопасность.\nМатериал обязан содержать вывод.\n"
    agent,provider=make_agent(tmp_path,FiveRuleProvider())
    policy=agent.extract_policy(write_policy(tmp_path,full)).policy
    assert policy.model_attested_coverage and not policy.complete
    assert policy.usable_for_evaluation and policy.normative_coverage=="incomplete"
    assert policy.approval_eligibility_basis=="not_eligible"
    _,result=agent.moderate(*make_analysis(),policy)
    assert any(op.operation_type=="methodological_moderation" for op in result.operations)
    assert result.decision!="approved"

    exception_text="Материал обязан иметь заключение, кроме случаев лабораторной работы."
    exception_criterion=PolicyCriterion(criterion_id="exception",name="Заключение",description="Правило",
        original_wording=exception_text,kind="mandatory",mandatory=True,verification_method="semantic",
        source_quote=exception_text,source_quote_verified=True)
    fragments,coverage=_normative_fragments(exception_text,[exception_criterion])
    assert coverage=="ambiguous" and fragments[0]["status"]=="ambiguous"
    ambiguous_policy=policy.model_copy(update={"criteria":[*policy.criteria,exception_criterion],
        "normative_coverage":"ambiguous","approval_eligibility_basis":"not_eligible","complete":False})
    purported_failure=CriterionEvaluation(criterion_id=exception_criterion.criterion_id,status="failed",
        applicability="applicable",rationale="Тест неоднозначного исключения.",evidence_basis="quoted_source")
    assert MethodologicalModerationAgent._decision(ambiguous_policy,[purported_failure],{"status":"complete"})=="needs_review"


def test_exact_normative_coverage_accepts_russian_yo_e_variants():
    text = "Каждый материал должен содержать не менее 40 слов."
    criterion = PolicyCriterion(criterion_id="minimum", name="Минимальный объём",
        description="Каждый материал должен содержать не менее 40 слов.",
        original_wording="Каждый материал должен содержать не менее 40 слов.",
        kind="mandatory", mandatory=True, verification_method="min_words", threshold=40,
        source_quote="Каждый материал должен содержать не менее 40 слов.", source_quote_verified=True)
    fragments, coverage = _normative_fragments(
        "Каждый материал должен содержать не менее 40 слов.\n", [criterion])
    assert coverage == "complete_simple"
    assert fragments[0]["status"] == "covered"

    conditional_text = "Если объёма или evidence недостаточно для проверки, решение должно быть needs_review."
    conditional = PolicyCriterion(criterion_id="review", name="Недостаточность evidence",
        description=conditional_text, original_wording=conditional_text,
        kind="conditional", mandatory=True, applicability_condition="Если объёма или evidence недостаточно",
        verification_method="semantic", source_quote=
            "Если объема или evidence недостаточно для проверки, решение должно быть needs_review.",
        source_quote_verified=True)
    fragments, coverage = _normative_fragments(conditional_text, [conditional])
    assert coverage == "complete_simple" and fragments[0]["criterion_ids"] == ["review"]


def test_saved_real_ollama_policy_response_replay_stays_fail_closed():
    fixture = Path(__file__).parent / "fixtures" / "real_ai_e2e" / "policy_extraction_qwen_20261212.json"
    saved = json.loads(fixture.read_text(encoding="utf-8"))
    assert saved["provenance"]["kind"] == "saved_real_ollama_response_replay_only"
    assert saved["provenance"]["run_id"] == "42a85514-b4d6-4f99-8ed6-27fec8b0a9b3"
    batch = CriterionExtractionBatch.model_validate(saved["response"])
    criteria, _ = MethodologicalModerationAgent._deduplicate_criteria(
        batch.criteria, saved["source_text"],
        [{"type": "text", "text": saved["source_text"]}], "saved-policy-source")
    fragments, coverage = _normative_fragments(saved["source_text"], criteria)
    assert batch.coverage_assessment == "uncertain"
    assert coverage == "incomplete"
    assert fragments[0]["status"] == "uncovered"
    assert fragments[1]["status"] == "covered"  # Saved quote differs only by ё/е.
    assert not all(item["status"] == "covered" for item in fragments)
    uncertainty = next(item for item in criteria if item.ambiguity_reason)
    assert uncertainty.ambiguous is True


def test_empty_policy_does_not_call_material_moderation_provider(tmp_path):
    agent,provider=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path,"",name="empty.md")).policy
    before=provider.calls
    _,result=agent.moderate(*make_analysis(),policy)
    assert provider.calls==before and not result.evaluations
    assert result.decision=="needs_review"


def test_benchmark_distinguishes_policy_block_from_partial_evaluation_and_fallback():
    operation=SimpleNamespace(operation_type="methodological_moderation",status="success",
        structured_result={"evaluations":[]},model_call_count=1,usage_is_historical=False,
        provenance={"criteria_ids":["semantic-1"]})
    evaluation=SimpleNamespace(evidence_basis="deterministic_measure")
    partial_result=SimpleNamespace(status="partial",errors=[],decision="needs_review",
        material_coverage={"status":"complete"},operations=[operation],evaluations=[evaluation])
    usable_partial=SimpleNamespace(usable_for_evaluation=True,complete=False,
        approval_eligibility_basis="not_eligible")
    diag=evaluation_diagnostics(usable_partial,partial_result)
    assert diag["evaluation_state"]=="partial_policy_evaluation"
    assert diag["material_evaluated"] and diag["model_inference_performed"]
    assert diag["deterministic_criteria_evaluated"]==1 and diag["semantic_criteria_submitted"]==1
    assert not diag["technical_failure"] and diag["legitimate_needs_review"]
    assert not diag["decision_comparable"]

    blocked_policy=SimpleNamespace(usable_for_evaluation=False,complete=False,
        approval_eligibility_basis="not_eligible")
    fallback=SimpleNamespace(status="partial",errors=[],decision="needs_review",
        material_coverage={"status":"partial"},operations=[],evaluations=[])
    blocked=evaluation_diagnostics(blocked_policy,fallback)
    assert blocked["evaluation_state"]=="blocked_by_policy"
    assert blocked["blocked_by_policy"] and not blocked["material_evaluated"]
    assert not blocked["legitimate_needs_review"]

    deterministic_result=SimpleNamespace(status="partial",errors=[],decision="approved",
        material_coverage={"status":"complete"},operations=[],evaluations=[evaluation])
    eligible_simple_policy=SimpleNamespace(usable_for_evaluation=True,complete=False,
        approval_eligibility_basis="complete_simple_coverage")
    justified=evaluation_diagnostics(eligible_simple_policy,deterministic_result)
    assert justified["material_evaluated"] and justified["decision_comparable"]
    assert not justified["model_inference_performed"]


def test_benchmark_limit_zero_selects_documented_default_six(tmp_path):
    names=("compliant","mandatory_violation","recommendation_only","insufficient",
        "conditional_na","conditional_mandatory_violation","multimedia","prompt_injection",
        "long_limited_coverage")
    for name in names:(tmp_path/f"{name}.txt").write_text("synthetic",encoding="utf-8")
    selected=select_benchmark_paths(tmp_path,limit=None)
    assert [path.stem for path in selected]==list(names[:6])
    explicit=select_benchmark_paths(tmp_path,selected_cases=list(names[:6]))
    assert explicit==selected
    all_paths=select_benchmark_paths(tmp_path,limit=len(names))
    assert len(all_paths)==len(names)


def test_conditional_and_numeric_policy_rules_are_normalized_from_quotes(tmp_path):
    agent,_=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    conditional=next(item for item in policy.criteria if item.kind=="conditional")
    numeric=next(item for item in policy.criteria if item.verification_method=="min_words")
    assert conditional.mandatory is True and conditional.applicability_condition
    assert conditional.interpretation_source=="deterministic_quote_rule"
    assert numeric.threshold==20 and numeric.source_quote_verified
    assert _numeric_constraints("Не более 400 символов.")[0]==[("max_chars",400,"max")]
    assert _numeric_constraints("От 10 до 20 слов.")[0]==[("min_words",10,"minimum"),("max_words",20,"maximum")]
    assert _numeric_constraints("От 10 до 20 слов и не менее 4 страниц.")[1] is True
    assert _numeric_constraints("От 10 слов до 20 символов.")[1] is True
    assert _numeric_constraints("Материал содержит не менее 20 слов, кроме приложений.")[1] is True
    listed=_condition_interpretation("Если материал содержит таблицы, диаграммы и схемы, необходимо указать подписи.")
    assert listed["kind"]=="conditional" and listed["mandatory"] is True
    assert "таблицы, диаграммы и схемы" in listed["condition"]
    recommended=_condition_interpretation("При демонстрации опыта рекомендуется указать меры предосторожности.")
    assert recommended["kind"]=="conditional" and recommended["mandatory"] is False


def test_optional_unknown_evidence_does_not_block_approval_but_mandatory_unknown_does(tmp_path):
    agent,_=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    evaluations=[]
    for criterion in policy.criteria:
        if criterion.mandatory is False:
            evaluations.append(CriterionEvaluation(criterion_id=criterion.criterion_id,status="insufficient_evidence",
                applicability="unknown",rationale="Optional evidence unavailable."))
        elif criterion.verification_method=="min_words":
            evaluations.append(CriterionEvaluation(criterion_id=criterion.criterion_id,status="passed",
                applicability="applicable",evidence_basis="deterministic_measure",rationale="Measured."))
        elif criterion.kind=="conditional":
            evaluations.append(CriterionEvaluation(criterion_id=criterion.criterion_id,status="not_applicable",
                applicability="not_applicable",rationale="Condition absent after complete review."))
        else:
            evaluations.append(CriterionEvaluation(criterion_id=criterion.criterion_id,status="passed",
                applicability="applicable",evidence_basis="quoted_source",rationale="Found."))
    coverage={"status":"complete"}
    assert agent._decision(policy,evaluations,coverage)=="approved"
    mandatory=next(item for item in evaluations if item.applicability=="not_applicable")
    evaluations[evaluations.index(mandatory)]=mandatory.model_copy(update={"applicability":"unknown","status":"insufficient_evidence"})
    assert agent._decision(policy,evaluations,coverage)=="needs_review"


def test_quote_verification_and_evidence_status_are_not_interchangeable(tmp_path):
    from eduagent.moderation import _Span
    agent,_=make_agent(tmp_path)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    criterion=next(item for item in policy.criteria if item.name=="Учебная цель")
    span=_Span(span_id="span-1",text="Цель обучения сформулирована.",source_id="s1",kind="text_block")
    passed=CriterionEvaluationDraft(criterion_id=criterion.criterion_id,status="passed",applicability="applicable",
        rationale="Есть цель.",evidence=[{"span_id":"span-1","quote":"Цель обучения сформулирована."}])
    failed=CriterionEvaluationDraft(criterion_id=criterion.criterion_id,status="failed",applicability="applicable",
        rationale="Есть нарушение.",violation_evidence=[{"span_id":"span-1","quote":"Цель обучения сформулирована."}])
    merged=agent._merge_evaluations(criterion,[(0,passed,[span]),(0,failed,[span])],full_coverage=True,total_chunks=1)
    assert merged.status=="ambiguous" and not merged.evidence and not merged.violation_evidence


def test_existing_ocr_asr_subtitle_and_vision_are_cited_with_artifact_provenance(tmp_path):
    agent,_=make_agent(tmp_path)
    analysis,enriched=make_analysis("Обычный исходный абзац для контекста.")
    sid=enriched.source_ids[0]
    artifact_ids=["image-artifact","audio-artifact","video-artifact"]
    enriched=enriched.model_copy(update={
        "original_envelope":enriched.original_envelope|{"artifacts":[
            {"artifact_id":aid,"source_id":sid} for aid in artifact_ids]},
        "ocr_results":[OCRResult(operation_id="ocr-op",material_id="m1",source_id=sid,
            artifact_id=artifact_ids[0],status="success",text="OCR: схема содержит красный круг.")],
        "asr_results":[ASRResult(operation_id="asr-op",material_id="m1",source_id=sid,
            artifact_id=artifact_ids[1],status="success",segments=[ASRSegment(text="Лекция о последовательности действий.",
                start_seconds=1.0,end_seconds=2.5)])],
        "subtitles":[{"text":"Субтитр с подписью диаграммы.","source_id":sid,
            "artifact_id":artifact_ids[2],"start_seconds":3.0,"end_seconds":4.0}],
        "vision_results":[VisionResult(operation_id="vision-op",material_id="m1",source_id=sid,
            artifact_id=artifact_ids[0],status="success",description="Изображение учебной схемы.")],
    })
    spans=agent._material_spans(analysis,enriched)
    by_kind={kind:next(item for item in spans if item.kind==kind) for kind in ("ocr","asr","subtitle","vision")}
    assert by_kind["ocr"].artifact_id==artifact_ids[0] and by_kind["ocr"].source_id==sid
    assert by_kind["asr"].locator["start_seconds"]==1.0 and by_kind["asr"].artifact_id==artifact_ids[1]
    assert by_kind["subtitle"].locator["end_seconds"]==4.0 and by_kind["subtitle"].artifact_id==artifact_ids[2]
    assert by_kind["vision"].artifact_id==artifact_ids[0] and "схемы" in by_kind["vision"].text


def test_moderation_accepts_child_artifact_when_root_belongs_to_material(tmp_path):
    agent, _ = make_agent(tmp_path)
    analysis, enriched = make_analysis()
    root_id = enriched.source_ids[0]
    child_id = "embedded-image-source"
    artifact_id = "normalized-image"
    envelope = dict(enriched.original_envelope)
    envelope["artifacts"] = [{"artifact_id": artifact_id, "artifact_type": "normalized_image",
        "source_id": child_id, "parent_id": root_id, "root_id": root_id}]
    enriched = enriched.model_copy(update={
        "original_envelope": envelope,
        "ocr_results": [OCRResult(operation_id="nested-ocr", material_id=analysis.record.id,
            source_id=child_id, artifact_id=artifact_id, status="success", text="Схема содержит график.")],
        "vision_results": [VisionResult(operation_id="nested-vision", material_id=analysis.record.id,
            source_id=child_id, artifact_id=artifact_id, status="success", description="Учебная схема.")],
    })
    spans = agent._material_spans(analysis, enriched)
    assert {item.kind for item in spans} >= {"ocr", "vision"}
    assert all(item.source_id == child_id and item.artifact_id == artifact_id
        for item in spans if item.kind in {"ocr", "vision"})


def test_cli_exposes_policy_and_moderation_help():
    runner=CliRunner()
    assert runner.invoke(app,["moderation","policy","--help"]).exit_code==0
    assert runner.invoke(app,["moderate","--help"]).exit_code==0


def test_applicability_contract_missing_and_explicit_unknown_are_distinct():
    omitted=CriterionEvaluationDraft.model_validate({"criterion_id":"c1","status":"not_applicable",
        "rationale":"Условие не обнаружено."})
    explicit=CriterionEvaluationDraft.model_validate({"criterion_id":"c1","status":"insufficient_evidence",
        "applicability":"unknown","absence_after_full_review":False,"rationale":"Неизвестно."})
    assert omitted.applicability is None and omitted.status=="insufficient_evidence"
    assert explicit.applicability=="unknown"
    schema=CriterionEvaluationBatch.model_json_schema()
    draft_schema=schema["$defs"]["CriterionEvaluationDraft"]
    assert "applicability" in draft_schema["required"] and "absence_after_full_review" in draft_schema["required"]


def test_unconditional_rule_cannot_be_not_applicable():
    criterion=PolicyCriterion(criterion_id="u",name="Цель",description="Обозначить цель.",
        original_wording="Материал обязан обозначать цель.",kind="mandatory",mandatory=True,
        source_quote="Материал обязан обозначать цель.",source_quote_verified=True)
    draft=CriterionEvaluationDraft(criterion_id="u",status="insufficient_evidence",applicability="not_applicable",
        rationale="Правило неприменимо.",absence_after_full_review=True)
    merged=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,draft,[])],full_coverage=True,total_chunks=1)
    assert merged.applicability=="applicable" and merged.status=="insufficient_evidence"


def test_conditional_absence_requires_full_source_and_relevant_basis():
    from eduagent.moderation import _Span
    criterion=PolicyCriterion(criterion_id="conditional",name="Формулы",description="Пояснить обозначения.",
        original_wording="Если используются формулы, поясните обозначения.",kind="conditional",mandatory=True,
        applicability_condition="Материал использует формулы",source_quote="Если используются формулы, поясните обозначения.",
        source_quote_verified=True)
    span=_Span(span_id="s1",text="Цель обучения определена. Формулы не используются.",source_id="source",kind="text_block")
    draft=CriterionEvaluationDraft(criterion_id="conditional",status="insufficient_evidence",applicability="not_applicable",
        rationale="Условие использования формул отсутствует после полного просмотра.",absence_after_full_review=True)
    full=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,draft,[span])],full_coverage=True,total_chunks=1)
    partial=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,draft,[span])],full_coverage=False,total_chunks=1)
    unsupported=CriterionEvaluationDraft(criterion_id="conditional",status="insufficient_evidence",applicability="not_applicable",
        rationale="Основание проверено.",absence_after_full_review=False)
    neutral=_Span(span_id="s2",text="Цель обучения определена для занятия.",source_id="source",kind="text_block")
    no_basis=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,unsupported,[neutral])],full_coverage=True,total_chunks=1)
    legacy_missing=CriterionEvaluationDraft.model_validate({"criterion_id":"conditional","status":"not_applicable",
        "rationale":"Условие использования формул отсутствует после полного просмотра.",
        "absence_after_full_review":True})
    legacy=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,legacy_missing,[neutral])],full_coverage=True,total_chunks=1)
    explicit_unknown=CriterionEvaluationDraft(criterion_id="conditional",status="insufficient_evidence",applicability="unknown",
        rationale="Неизвестно, используются ли формулы.",absence_after_full_review=True)
    unknown=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,explicit_unknown,[span])],full_coverage=True,total_chunks=1)
    unrelated=CriterionEvaluationDraft(criterion_id="conditional",status="passed",applicability="applicable",
        rationale="Есть учебная цель.",evidence=[{"span_id":"s2","quote":"Цель обучения определена"}],
        applicability_evidence=[{"span_id":"s2","quote":"Цель обучения определена"}],absence_after_full_review=False)
    unrelated_result=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,unrelated,[neutral])],full_coverage=True,total_chunks=1)
    assert full.applicability=="not_applicable"
    assert partial.applicability=="unknown"
    assert no_basis.applicability=="unknown"
    assert legacy.applicability=="not_applicable"
    assert unknown.applicability=="unknown"
    assert unrelated_result.applicability=="unknown" and unrelated_result.status=="insufficient_evidence"


def test_negative_required_element_and_mention_do_not_count_as_presence():
    from eduagent.moderation import _Span
    criterion=PolicyCriterion(criterion_id="example",name="Пример",description="Привести пример.",
        original_wording="Материал обязан приводить пример.",kind="mandatory",mandatory=True,
        source_quote="Материал обязан приводить пример.",source_quote_verified=True)
    span=_Span(span_id="s1",text="В материале прямо сказано: пример отсутствует.",source_id="source",kind="text_block")
    draft=CriterionEvaluationDraft(criterion_id="example",status="passed",applicability="applicable",
        rationale="Есть упоминание примера.",evidence=[{"span_id":"s1","quote":"пример отсутствует"}],absence_after_full_review=False)
    merged=MethodologicalModerationAgent._merge_evaluations(criterion,[(0,draft,[span])],full_coverage=True,total_chunks=1)
    assert merged.status!="passed"


def test_score_reports_applicability_resolution_over_all_criteria(tmp_path):
    agent,_=make_agent(tmp_path);policy=agent.extract_policy(write_policy(tmp_path)).policy
    evaluations=[]
    for criterion in policy.criteria:
        state="unknown" if criterion.kind=="conditional" else "applicable"
        evaluations.append(CriterionEvaluation(criterion_id=criterion.criterion_id,status="passed",
            applicability=state,evidence_basis="quoted_source",rationale="Test."))
    summary=agent._score(policy,evaluations)
    assert summary.coverage==1.0
    assert summary.unknown_applicability==1
    assert summary.total_criteria==4 and summary.applicability_resolution_coverage==0.75


def test_v4_acceptance_fixtures_match_minimum_word_rule_and_partial_status(tmp_path):
    import re
    from scripts.generate_moderation_fixtures import generate_v4
    generated=generate_v4(tmp_path)
    root=Path(generated["directory"]);labels=json.loads((root/"expected_labels.json").read_text(encoding="utf-8"))
    expected_policy=json.loads((root/"expected_policy.json").read_text(encoding="utf-8"))
    assert len(expected_policy["criteria"])==5
    for name in ("compliant","mandatory_violation","recommendation_only","conditional_na","conditional_mandatory_violation"):
        text=(root/"materials"/f"{name}.txt").read_text(encoding="utf-8")
        assert len(re.findall(r"\w+",text,flags=re.UNICODE))>=labels["minimum_words"]
    assert labels["expected_decisions"]["insufficient"]=="rejected"
    assert labels["source_statuses"]["insufficient_partial"]=="partial"
    assert labels["expected_decisions"]["insufficient_partial"]=="needs_review"
    analysis,enriched=__import__("scripts.benchmark_moderation",fromlist=["build_input"]).build_input(
        root/"materials"/"insufficient_partial.txt",source_status="partial")
    agent,_=make_agent(tmp_path);policy=agent.extract_policy(write_policy(tmp_path)).policy
    _,result=agent.moderate(analysis,enriched,policy)
    criterion=next(item for item in policy.criteria if item.verification_method=="min_words")
    measured=next(item for item in result.evaluations if item.criterion_id==criterion.criterion_id)
    assert measured.status=="insufficient_evidence" and result.decision=="needs_review"


def test_short_semantic_criteria_are_sent_as_one_batch(tmp_path):
    provider=ModerationFakeProvider();agent,_=make_agent(tmp_path,provider)
    policy=agent.extract_policy(write_policy(tmp_path)).policy
    _,result=agent.moderate(*make_analysis(),policy)
    operations=[item for item in result.operations if item.operation_type=="methodological_moderation"]
    assert len(operations)==1
    assert len(operations[0].provenance["criteria_ids"])==3

