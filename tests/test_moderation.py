import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, MaterialAnalysisResult
from eduagent.cli import app
from eduagent.config import load_config
from eduagent.moderation import (CriterionExtractionBatch, MethodologicalModerationAgent,
    PolicyCriterion, CriterionEvaluation, ModerationPolicy)
from eduagent.multimodal_models import ASRResult, ASRSegment, EnrichedMaterial, OCRResult, VisionResult
from eduagent.providers.base import Capabilities
from eduagent.inventory import inventory_paths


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
            payload={"criteria":criteria,"ambiguity_notes":[]}
        elif title=="CriterionEvaluationBatch":
            criteria=json.loads(prompt.split("Критерии:\n",1)[1].split("\n\nПроизводные поля",1)[0])
            spans=json.loads(prompt.split("Исходные фрагменты материала с span_id, provenance и locator:\n",1)[1].split("\n\nПокрытие переданного контекста",1)[0])
            all_selected=json.loads(prompt.split("Покрытие переданного контекста:\n",1)[1])["all_selected"]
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
                evaluations.append({"criterion_id":criterion["criterion_id"],"status":status,
                    "rationale":"Основание проверено в переданном фрагменте.","evidence":citation,
                    "absence_after_full_review":status=="failed" and all_selected,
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
    assert replay_result.decision=="approved" and replay.record.content==original_content
    updated_replay,updated_replay_result=agent.moderate(updated,enriched,policy)
    assert updated_replay_result.cache_status=="hit" and provider.calls==calls
    assert updated_replay.record.content==original_content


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
                 "verification_method":"semantic","source_quote":"Материал не должен иметь заключение."}],"ambiguity_notes":[]}
            return {"done":True,"done_reason":"stop","message":{"content":json.dumps(payload,ensure_ascii=False)}}
    agent,_=make_agent(tmp_path,ContradictoryProvider())
    path=write_policy(tmp_path,"Материал обязан иметь заключение.\nМатериал не должен иметь заключение.\n")
    policy=agent.extract_policy(path).policy
    assert policy.extraction_status=="success" and len(policy.criteria)==2
    assert all(item.ambiguous and item.mandatory is None for item in policy.criteria)
    assert "contradictory_requirements_detected" in policy.extraction_warnings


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


def test_cli_exposes_policy_and_moderation_help():
    runner=CliRunner()
    assert runner.invoke(app,["moderation","policy","--help"]).exit_code==0
    assert runner.invoke(app,["moderate","--help"]).exit_code==0

