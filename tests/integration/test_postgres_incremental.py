"""Real PostgreSQL sync acceptance with typed deterministic AI boundaries.

Activated only by scripts/run_incremental_acceptance.py on fresh dedicated
schemas. This test never falls back to the application's storage DSN.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, EvidenceReference, MaterialAnalysisResult
from eduagent.config import EduAgentConfig
from eduagent.inventory import inventory_paths
from eduagent.moderation import (CriterionEvaluation, ManualReview, ModerationPolicy,
    ModerationResult, PolicyCriterion, PolicyExtractionReport, ScoreSummary,
    VerifiedEvidence, moderation_policy_digest)
from eduagent.multimodal_models import EnrichedMaterial
from eduagent.storage.postgres import (MaterialIdentityRow, MaterialProcessingRow,
    MaterialRow, MaterialSourceRow, MaterialStageRow, MaterialVersionRow, MethodologyPolicyRow,
    ModerationResultRow, PostgresRepository, ProcessingRunRow, SourceAliasRow,
    SourceIdentityRow, CriterionEvaluationRow)
from eduagent.storage.sync import sync_sources


def _write_scenario_report(report: dict) -> None:
    destination=os.environ.get("EDUAGENT_INCREMENTAL_SCENARIO_REPORT")
    if not destination:return
    path=Path(destination);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+".tmp")
    temporary.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
    os.replace(temporary,path)


@pytest.fixture
def incremental_repo():
    if os.environ.get("EDUAGENT_INCREMENTAL_ACCEPTANCE")!="1":
        pytest.skip("explicit incremental acceptance opt-in is required")
    dsn=os.environ.get("EDUAGENT_TEST_POSTGRES_DSN","").strip()
    schema=os.environ.get("EDUAGENT_TEST_POSTGRES_SCHEMA","").strip()
    if not dsn:pytest.skip("EDUAGENT_TEST_POSTGRES_DSN is unset")
    url=make_url(dsn)
    if (url.get_backend_name()!="postgresql" or url.database!="eduagent_test"
        or (url.host or "").casefold() not in {"localhost","127.0.0.1","::1"}
        or url.username!="eduagent_participant"
        or not schema.startswith("eduagent_inc_")):
        pytest.fail("incremental acceptance target failed the loopback/database/user/schema guard")
    repo=PostgresRepository(dsn,schema=schema)
    diagnosis=repo.diagnose()
    if not diagnosis.get("ready") or diagnosis.get("schema_create") or diagnosis.get("database_create_schema"):
        repo.close();pytest.fail("incremental acceptance requires an initialized DML-only schema")
    yield repo
    repo.close()


def _counts(repo) -> dict[str,int]:
    with Session(repo.engine) as session:
        return {"materials":session.scalar(select(func.count()).select_from(MaterialRow)),
            "source_identities":session.scalar(select(func.count()).select_from(SourceIdentityRow)),
            "source_aliases":session.scalar(select(func.count()).select_from(SourceAliasRow)),
            "material_identities":session.scalar(select(func.count()).select_from(MaterialIdentityRow)),
            "material_sources":session.scalar(select(func.count()).select_from(MaterialSourceRow)),
            "versions":session.scalar(select(func.count()).select_from(MaterialVersionRow)),
            "runs":session.scalar(select(func.count()).select_from(ProcessingRunRow)),
            "policies":session.scalar(select(func.count()).select_from(MethodologyPolicyRow)),
            "moderation_results":session.scalar(select(func.count()).select_from(ModerationResultRow)),
            "criterion_evaluations":session.scalar(select(func.count()).select_from(CriterionEvaluationRow))}


def _exactly_one(values,description: str):
    matches=list(values)
    assert len(matches)==1,f"{description}: expected exactly one match, found {len(matches)}"
    return matches[0]


def _assert_initial_s01_persisted_contract(*,rows:list[MaterialRow],versions:list[MaterialVersionRow],
        identities:list[SourceIdentityRow],links:list[MaterialSourceRow],
        material_identity_rows:list[MaterialIdentityRow],policies:list[MethodologyPolicyRow],
        moderations:list[ModerationResultRow],evaluations:list[CriterionEvaluationRow],
        processing:list[MaterialProcessingRow],stage_rows:list[MaterialStageRow],
        runs:list[ProcessingRunRow],approved:list[dict]):
    """The same full S01 persistence assertions run on host PG and local ORM fixtures."""
    assert len(rows)==2 and len(versions)==2 and all(r.content for r in rows)
    assert any("Линейная регрессия" in row.content for row in rows)
    assert any("Классификация" in row.content for row in rows)
    assert len(AnalyticalRecord.model_fields)==16
    assert all(all(getattr(r,field) is not None or field=="moderation_score"
        for field in AnalyticalRecord.model_fields) for r in rows)
    assert len(identities)==4 and len(links)==4
    assert len(material_identity_rows)==2 and all(len(row.source_identity_ids)==2 for row in material_identity_rows)
    assert len(policies)==1 and len(moderations)==2 and len(evaluations)==2
    assert len(processing)==2 and all(row.provenance and row.coverage and row.stage_states for row in processing)
    assert all({"inventory","extract","enrich","analysis","moderation"}<=set(row.stage_states) for row in processing)
    assert stage_rows and all(row.status in {"success","pending"} for row in stage_rows)
    run=_exactly_one(runs,"S01 persisted processing run")
    assert run.status=="success"
    assert all(row.current and row.operation_status=="success" and row.decision=="approved" for row in moderations)
    assert all(row.mandatory is True and row.applicability=="applicable" and row.evidence for row in evaluations)
    assert all(row.is_current and row.source_fingerprints and row.analytical_record for row in versions)
    assert all(sum(version.is_current for version in versions if version.material_id==row.id)==1 for row in rows)
    assert all(r["moderation_status"]=="approved" for r in approved)


def test_acceptance_s01_persisted_assertions_execute_without_postgres(tmp_path):
    """Exercise the acceptance assertions against mapped ORM rows and SQLite FKs."""
    repo=PostgresRepository(f"sqlite:///{tmp_path/'acceptance-contract.sqlite'}")
    try:
        repo.initialize()
        now=datetime.now(timezone.utc);policy_digest="d"*64
        records=[];source_identity_rows=[];source_alias_rows=[];material_source_rows=[]
        material_identity_rows=[];version_rows=[];processing_rows=[];stage_rows=[]
        moderation_rows=[];evaluation_rows=[]
        material_ids=["contract-linear","contract-classification"]
        for index,(material_id,topic,phrase) in enumerate(zip(material_ids,
                ("Регрессия","Классификация"),("Линейная регрессия","Классификация"))):
            record=AnalyticalRecord(id=material_id,subject="Дисциплина",topic=topic,
                content=f"{phrase}: содержимое acceptance contract.",annotation="Проверочная аннотация материала.",
                media_description="",lesson_type="theory",key_concepts=[phrase],prerequisites=[],
                learning_outcomes=["Проверить контракт"],difficulty="basic",moderation_status="approved",
                moderation_score=100,previous_ids=[],next_ids=[],is_generated=False)
            records.append(MaterialRow(**record.model_dump()))
            source_ids=[];source_identity_ids=[]
            for source_index in range(2):
                sid=f"contract-source-{index}-{source_index}";identity_id=f"contract-identity-{index}-{source_index}"
                uri=f"file:///acceptance/{index}/{source_index}.txt";digest=(str(index+1)*64)
                source_ids.append(sid);source_identity_ids.append(identity_id)
                source_identity_rows.append(SourceIdentityRow(source_identity_id=identity_id,current_uri=uri,
                    last_sha256=digest,active=True,first_seen_at=now,last_seen_at=now))
                source_alias_rows.append(SourceAliasRow(source_id=sid,source_identity_id=identity_id,uri=uri,
                    last_sha256=digest,first_seen_at=now,last_seen_at=now))
                material_source_rows.append(MaterialSourceRow(material_id=material_id,source_id=sid,
                    source_identity_id=identity_id,uri=uri,sha256=digest,active=True,last_seen_at=now))
            material_identity_rows.append(MaterialIdentityRow(material_id=material_id,grouping_mode="folder",
                group_key=f"group-{material_id}",source_identity_ids=source_identity_ids,
                active=True,created_at=now,updated_at=now))
            digest=("a" if index==0 else "b")*64
            version_rows.append(MaterialVersionRow(version_id=f"contract-version-{index}",material_id=material_id,
                content_digest=digest,analytical_record=record.model_dump(mode="json"),
                source_fingerprints=[{"source_id":sid,"sha256":str(index+1)*64} for sid in source_ids],
                created_at=now,is_current=True))
            processing_rows.append(MaterialProcessingRow(material_id=material_id,current_content_digest=digest,
                pipeline_digest="contract-pipeline",processing_status="success",source_ids=source_ids,
                stage_states={name:"success" for name in ("inventory","extract","enrich","analysis","moderation")},
                coverage={"text":"complete"},provenance={"fixture":True},errors=[],warnings=[],
                current_policy_digest=policy_digest,active=True,last_seen_run_id="contract-run",updated_at=now))
            for stage in ("inventory","extract","enrich","analysis","moderation"):
                stage_rows.append(MaterialStageRow(stage_run_id=f"{material_id}-{stage}",run_id="contract-run",
                    material_id=material_id,stage=stage,input_digest=digest,output_digest=digest,
                    status="success",details={},created_at=now))
            result_id=f"contract-moderation-{index}"
            moderation_rows.append(ModerationResultRow(result_id=result_id,material_id=material_id,
                content_digest=digest,policy_digest=policy_digest,operation_status="success",decision="approved",
                score=100,score_summary={"coverage":1.0},current=True,full_result={"ok":True},created_at=now))
            evaluation_rows.append(CriterionEvaluationRow(result_id=result_id,criterion_id="objective",
                criterion_kind="mandatory",mandatory=True,applicability="applicable",evaluation_status="passed",
                evidence=[{"source_id":min(source_ids),"quote":record.content}],full_evaluation={"status":"passed"}))
        policy=MethodologyPolicyRow(policy_digest=policy_digest,policy_id="contract-policy",source_digest="c"*64,
            schema_version="policy-v1",extraction_status="success",approval_eligibility_basis="complete_simple",
            details={"criteria":1},created_at=now)
        run=ProcessingRunRow(run_id="contract-run",status="success",started_at=now,finished_at=now,
            summary={"processed":2},errors=[])
        with Session(repo.engine) as session:
            session.add(run);session.flush()
            session.add_all(records);session.flush()
            session.add(policy);session.add_all(source_identity_rows);session.flush()
            session.add_all([*source_alias_rows,*material_source_rows,*material_identity_rows,
                *version_rows,*processing_rows,*stage_rows,*moderation_rows]);session.flush()
            session.add_all(evaluation_rows);session.commit()
            _assert_initial_s01_persisted_contract(rows=session.scalars(select(MaterialRow)).all(),
                versions=session.scalars(select(MaterialVersionRow)).all(),
                identities=session.scalars(select(SourceIdentityRow)).all(),
                links=session.scalars(select(MaterialSourceRow)).all(),
                material_identity_rows=session.scalars(select(MaterialIdentityRow)).all(),
                policies=session.scalars(select(MethodologyPolicyRow)).all(),
                moderations=session.scalars(select(ModerationResultRow)).all(),
                evaluations=session.scalars(select(CriterionEvaluationRow)).all(),
                processing=session.scalars(select(MaterialProcessingRow)).all(),
                stage_rows=session.scalars(select(MaterialStageRow)).all(),
                runs=session.scalars(select(ProcessingRunRow)).all(),approved=repo.approved_records())
    finally:
        repo.close()


def _run_incremental_scenario_sequence(incremental_repo,tmp_path,monkeypatch,*,backend: str):
    import eduagent.storage.sync as sync_module

    from hashlib import sha256
    scenario_ids=[f"S{i:02d}" for i in range(1,13)]
    report={"run_id":str(uuid.uuid4()),"scenarios":{key:{"status":"not_run"} for key in scenario_ids},
        "baseline_counts":_counts(incremental_repo),"mock_calls":{"enrichment":[],"analysis":[],
            "policy_extraction":[],"moderation":[],"source_scans":[],"real_ollama_requests":0},"errors":[]}
    active="S01";scenario_tick=time.perf_counter()
    try:
        assert all(value==0 for key,value in report["baseline_counts"].items() if key!="runs"),\
            "primary acceptance schema must be empty before incremental scenarios"
        input_root=tmp_path/"synthetic_lessons"
        group_a=input_root/"Topic A";group_b=input_root/"Topic B"
        group_a.mkdir(parents=True);group_b.mkdir(parents=True)
        lesson_a=group_a/"lesson.txt";worksheet_a=group_a/"worksheet.md"
        lesson_b=group_b/"lesson.txt";worksheet_b=group_b/"worksheet.md"
        lesson_a.write_text("Линейная регрессия связывает признаки с числовым прогнозом. Цель: оценить зависимость.",encoding="utf-8")
        worksheet_a.write_text("Практикум вычисляет коэффициенты по обучающим наблюдениям.",encoding="utf-8")
        lesson_b.write_text("Классификация относит наблюдение к одному из заданных классов. Цель: различать категории.",encoding="utf-8")
        worksheet_b.write_text("Контрольный пример сравнивает предсказанные классы с эталонными метками.",encoding="utf-8")
        methodology=input_root/"methodology.txt"
        methodology.write_text("Учебный материал обязан формулировать учебную цель.",encoding="utf-8")
        config_path=tmp_path/"acceptance.yaml";config_path.write_text("{}",encoding="utf-8")
        cfg=EduAgentConfig.model_validate({
            "app":{"results_dir":str(tmp_path/"results"),"cache_dir":str(tmp_path/"extract_cache"),
                "cache_enabled":True,"parallelism":1,"timeout_seconds":20},
            "source":{"locations":[str(input_root)],"grouping_mode":"folder","manifest_name":"acceptance-manifest.json"},
            "extraction":{"grouping_depth":1},
            "storage":{"enabled":True,"dsn_env":"EDUAGENT_TEST_POSTGRES_DSN",
                "schema":incremental_repo.schema or "eduagent","connect_timeout_seconds":5,"allow_schema_create":False},
            "ai":{"provider":"ollama","mode":"local","base_url":"http://127.0.0.1:11434",
                "models":{"default":"qwen3.5:4b"},"cloud_enabled":False,"allow_fallback":False,
                "overall_budget_seconds":120},
            "analysis":{"enabled":True,"output_dir":str(tmp_path/"analysis"),
                "cache_dir":str(tmp_path/"analysis_cache"),"minimum_content_chars":1},
            "moderation":{"enabled":True,"requirements_path":str(methodology),
                "output_dir":str(tmp_path/"moderation"),"cache_dir":str(tmp_path/"moderation_cache")},
        })
        counters=report["mock_calls"]
        policy_cache={};analysis_cache={};failure={"marker":None,"used":False,"interrupt_at":None,"analysis_since_interrupt":0}

        class FakeEnrichment:
            class _OCR:
                def probe(self):return {"available":True,"executable":"fixture-tesseract","version":"fixture-1"}
                def _language_data_fingerprints(self,_exe):return {"rus":"fixture-lang-digest"}
            class _VisionProvider:
                def model_digest(self,_model):return "fixture-vision-model-digest-v1"
            def __init__(self,_config):self.ocr=self._OCR()
            def _provider(self):return self._VisionProvider()
            def enrich(self,envelope,**_kwargs):
                counters["enrichment"].append({"material_id":envelope.material_id,
                    "source_ids":list(envelope.source_ids),"input_sha256":sha256(envelope.text.encode()).hexdigest()})
                return EnrichedMaterial(material_id=envelope.material_id,title=envelope.title,
                    source_ids=envelope.source_ids,original_envelope=envelope.model_dump(mode="json"),
                    original_text=envelope.text,processing_status="success",
                    artifact_coverage={"text_status":"complete","input_chars":len(envelope.text)})

        class FakeAnalyst:
            def __init__(self,_config):pass
            # The sync cache is deliberately uncacheable when a model digest
            # cannot be verified. This fixture declares an immutable fake
            # model identity so the S02 unchanged-run assertion stays valid.
            def _model_digest(self):return "fixture-analysis-model-digest-v1"
            def load_resumable(self,enriched,_output_dir):
                digest=sha256(enriched.original_text.encode()).hexdigest()
                cached=analysis_cache.get(enriched.material_id)
                return cached if cached and cached.metadata.input_digest==digest else None
            def analyze(self,enriched,**_kwargs):
                if failure["interrupt_at"] is not None:
                    failure["analysis_since_interrupt"]+=1
                    if failure["analysis_since_interrupt"]==failure["interrupt_at"]:
                        raise KeyboardInterrupt("controlled acceptance interruption after prior material checkpoint")
                if failure["marker"] and failure["marker"] in enriched.original_text and not failure["used"]:
                    failure["used"]=True
                    counters["analysis"].append({"material_id":enriched.material_id,"injected_failure":True})
                    raise RuntimeError("controlled deterministic analysis failure")
                digest=sha256(enriched.original_text.encode()).hexdigest()
                if not enriched.original_text.strip():raise AssertionError("analysis mock refuses empty content")
                now=datetime.now(timezone.utc)
                first=next((line.strip() for line in enriched.original_text.splitlines() if line.strip()),enriched.title)
                record=AnalyticalRecord(id=enriched.material_id,subject="Синтетическая учебная дисциплина",
                    topic=first[:140],content=enriched.original_text,
                    annotation=f"Аннотация основана на фактическом содержимом: {first[:100]}",
                    media_description="",lesson_type="theory",key_concepts=[first[:80]],
                    prerequisites=[],learning_outcomes=[f"Разобрать: {first[:80]}"],difficulty="basic",
                    moderation_status="pending")
                first_text_block=next((block for block in enriched.original_envelope.get("blocks",[])
                    if block.get("text") and block.get("source_id")),None)
                assert first_text_block is not None,\
                    f"analysis fixture has no text-block provenance for {enriched.material_id}"
                evidence_source_id=first_text_block["source_id"]
                metadata=AnalysisMetadata(material_id=enriched.material_id,source_ids=enriched.source_ids,
                    input_digest=digest,model="typed-acceptance-double",status="success",
                    started_at=now,finished_at=now,duration_seconds=0,
                    metrics={"model_calls_current":1},completeness={"status":"complete","input_chars":len(enriched.original_text)},
                    content_provenance=[EvidenceReference(source_id=evidence_source_id,
                        kind="source_text",locator={"first_nonempty_text_block":True})])
                result=MaterialAnalysisResult(record=record,metadata=metadata)
                analysis_cache[enriched.material_id]=result
                counters["analysis"].append({"material_id":enriched.material_id,"input_sha256":digest})
                return result

        class FakeModeration:
            def __init__(self,_config):pass
            def _model_digest(self):return "fixture-moderation-model-digest-v1"
            def extract_policy(self,path,**_kwargs):
                content=Path(path).read_text(encoding="utf-8")
                digest=sha256(content.encode()).hexdigest()
                cached=policy_cache.get(digest)
                cache_hit=cached is not None
                if cached is None:
                    quote=next((line.strip() for line in content.splitlines() if len(line.strip())>=4),content[:100])
                    criterion=PolicyCriterion(criterion_id="synthetic-objective",name="Учебная цель",
                        description="Зафиксирована цель обучения материала.",original_wording=quote,
                        kind="mandatory",mandatory=True,source_quote=quote,source_quote_verified=True,
                        interpretation_source="deterministic_quote_rule")
                    policy=ModerationPolicy(policy_id="incremental-test-policy",source_digest=digest,
                        source_path=str(path),source_text_path=str(path),source_text_sha256=digest,
                        criteria=[criterion],extraction_status="success",complete=True,provenance=[],
                        source_text_complete=True,source_text_available=True,structure_valid=True,
                        interpretation_consistent=True,model_attested_coverage=True,normative_coverage="complete_simple",
                        usable_for_evaluation=True,approval_eligibility_basis="complete_simple_coverage",
                        semantic_completeness="model_attested",cache_identity=digest,created_at=datetime.now(timezone.utc))
                    policy_cache[digest]=policy;counters["policy_extraction"].append({"sha256":digest,"cache_hit":False})
                else:
                    policy=cached;counters["policy_extraction"].append({"sha256":digest,"cache_hit":True})
                return PolicyExtractionReport(policy=policy,cache_hit=cache_hit,duration_seconds=0)
            def moderate(self,analysis,enriched,policy,**_kwargs):
                digest=moderation_policy_digest(policy)
                counters["moderation"].append({"material_id":analysis.record.id,"policy_digest":digest})
                updated=analysis.model_copy(update={"record":analysis.record.model_copy(update={
                    "moderation_status":"approved","moderation_score":100.0})})
                criterion=_exactly_one(policy.criteria,f"moderation fixture criterion for {analysis.record.id}")
                evaluation=CriterionEvaluation(criterion_id=criterion.criterion_id,
                    status="passed",applicability="applicable",rationale="Цель приведена в фактически извлечённом содержимом.",
                    evidence=[VerifiedEvidence(span_id="acceptance-span",source_id=_exactly_one(
                        (reference.source_id for reference in analysis.metadata.content_provenance),
                        f"moderation fixture evidence source for {analysis.record.id}"),
                        kind="text",locator={"offset":0},quote=analysis.record.content[:80])],
                    evidence_basis="quoted_source")
                result=ModerationResult(moderation_id=str(uuid.uuid4()),material_id=analysis.record.id,
                    analysis_digest=sha256(analysis.record.content.encode()).hexdigest(),policy_digest=digest,
                    status="success",decision="approved",score=100,score_summary=ScoreSummary(score=100,
                        method="acceptance_fixture",applicable_criteria=1,checked_criteria=1,passed=1,
                        failed=0,unknown=0,not_applicable=0,coverage=1,weighted=False,total_criteria=1,
                        applicability_resolved_criteria=1,applicability_resolution_coverage=1),
                    evaluations=[evaluation],policy_complete=True,material_coverage={"status":"complete"},
                    provider="acceptance-double",model="deterministic",cache_identity=digest,
                    duration_seconds=0,created_at=datetime.now(timezone.utc))
                return updated,result

        monkeypatch.setattr(sync_module,"MultimodalEnrichmentEngine",FakeEnrichment)
        monkeypatch.setattr(sync_module,"MaterialAnalysisAgent",FakeAnalyst)
        monkeypatch.setattr(sync_module,"MethodologicalModerationAgent",FakeModeration)
        # Keep the real atomic analysis-result export in the isolated tmp_path.
        original_inventory=sync_module.inventory_paths
        def observed_inventory(*args,**kwargs):
            found=original_inventory(*args,**kwargs)
            counters["source_scans"].append({"files_seen":len(found[0]),"errors":len(found[1]),
                "roots":len(args[0]) if args else None})
            return found
        monkeypatch.setattr(sync_module,"inventory_paths",observed_inventory)
        def guarded_provider(*_args,**_kwargs):
            counters["real_ollama_requests"]+=1
            raise AssertionError("real AI provider access is forbidden in acceptance")
        import eduagent.ai_engine as ai_engine
        monkeypatch.setattr(ai_engine,"make_provider",guarded_provider)
        # Observe and block the actual Ollama HTTP boundary as well. This makes
        # the reported zero a measured count, not a constant in the report.
        import httpx
        original_http_request=httpx.Client.request
        def guarded_http_request(client,method,url,*args,**kwargs):
            if str(url).startswith("http://127.0.0.1:11434/") or str(url).startswith("http://localhost:11434/"):
                counters["real_ollama_requests"]+=1
                raise AssertionError("Ollama HTTP access is forbidden in deterministic acceptance")
            return original_http_request(client,method,url,*args,**kwargs)
        monkeypatch.setattr(httpx.Client,"request",guarded_http_request)

        moderation_preconditions=[]
        original_moderate=FakeModeration.moderate
        def observe_moderate(agent,analysis,enriched,policy,**kwargs):
            state=incremental_repo.current_record(analysis.record.id)
            moderation_preconditions.append({"material_id":analysis.record.id,
                "status_before_moderation":state["moderation_status"] if state else None})
            return original_moderate(agent,analysis,enriched,policy,**kwargs)
        monkeypatch.setattr(FakeModeration,"moderate",observe_moderate)

        last_sync_summary={"value":None}
        source_scan_scenarios=[]
        def run():
            scans_before=len(counters["source_scans"])
            try:
                value=sync_sources(cfg,config_path=config_path)
                last_sync_summary["value"]=value
                return value
            finally:
                source_scan_scenarios.extend([active]*max(0,len(counters["source_scans"])-scans_before))
        call_offsets={key:0 for key in ("enrichment","analysis","policy_extraction","moderation","source_scans")}
        def pass_scenario(sid,before,actions,checks,observed,*,after_counts=None):
            calls={}
            for key,offset in call_offsets.items():
                current=counters[key]
                calls[key]=current[offset:] if isinstance(current,list) else []
                call_offsets[key]=len(current)
            report["scenarios"][sid]={"status":"passed","started_at":datetime.now(timezone.utc).isoformat(),
                "duration_seconds":round(time.perf_counter()-scenario_tick,4),
                "counts_before":before,"counts_after":after_counts or _counts(incremental_repo),"actions":actions,
                "expected":checks,"assertions":checks,"observed":observed,"mock_agent_calls":calls,
                "real_ollama_requests":counters["real_ollama_requests"]}

        active="S01";scenario_tick=time.perf_counter();before=_counts(incremental_repo);first=run()
        if not (first["status"]=="success" and first["new_materials"]==2
                and first["processed_materials"]==2):
            diagnostic={"run_id":first.get("run_id"),"status":first.get("status"),
                "counts":{key:first.get(key) for key in ("files_seen","new_materials",
                    "changed_materials","processed_materials","success","partial","failed")},
                "errors":first.get("errors",[]),"material_ids":[],"stage_rows":[],
                "assertions":{"status":"success","new_materials":2,"processed_materials":2}}
            try:
                with Session(incremental_repo.engine) as session:
                    diagnostic["material_ids"]=[row.id for row in session.scalars(select(MaterialRow)).all()]
                    rows=session.scalars(select(MaterialProcessingRow)).all()
                    diagnostic["processing"]=[{"material_id":row.material_id,"status":row.processing_status,
                        "errors":row.errors,"stage_states":row.stage_states} for row in rows]
                    stages=session.scalars(select(MaterialStageRow)).all()
                    diagnostic["stage_rows"]=[{"material_id":row.material_id,"stage":row.stage,
                        "status":row.status,"details":row.details} for row in stages if row.status in {"failed","partial"}]
                    run_row=session.get(ProcessingRunRow,first.get("run_id")) if first.get("run_id") else None
                    diagnostic["run_record"]=(None if run_row is None else
                        {"status":run_row.status,"summary":run_row.summary,"errors":run_row.errors})
            except Exception as diagnostic_error:
                diagnostic["diagnostic_collection_error"]={"type":type(diagnostic_error).__name__,
                    "message":str(diagnostic_error)[:500]}
            raise AssertionError("S01 production sync did not meet expected success: "+
                json.dumps(diagnostic,ensure_ascii=False,default=str))
        assert counters["real_ollama_requests"]==0
        with Session(incremental_repo.engine) as session:
            rows=session.scalars(select(MaterialRow)).all();versions=session.scalars(select(MaterialVersionRow)).all()
            identities=session.scalars(select(SourceIdentityRow)).all();links=session.scalars(select(MaterialSourceRow)).all()
            material_identity_rows=session.scalars(select(MaterialIdentityRow)).all()
            policies=session.scalars(select(MethodologyPolicyRow)).all();moderations=session.scalars(select(ModerationResultRow)).all()
            evaluations=session.scalars(select(CriterionEvaluationRow)).all()
            material_ids=[row.id for row in rows]
            processing=session.scalars(select(MaterialProcessingRow).where(
                MaterialProcessingRow.material_id.in_(material_ids))).all()
            stage_rows=session.scalars(select(MaterialStageRow).where(MaterialStageRow.material_id.in_(material_ids))).all()
            runs=session.scalars(select(ProcessingRunRow)).all()
        _assert_initial_s01_persisted_contract(rows=rows,versions=versions,identities=identities,
            links=links,material_identity_rows=material_identity_rows,policies=policies,
            moderations=moderations,evaluations=evaluations,processing=processing,
            stage_rows=stage_rows,runs=runs,approved=incremental_repo.approved_records())
        initial_materials={row.id for row in rows}
        identity_rows=incremental_repo.get_material_identity_rows()
        material_ids_by_group={};group_keys_by_name={}
        for group_name in ("Topic A","Topic B"):
            matched=_exactly_one((row for row in identity_rows
                if row["grouping_mode"]=="folder" and row["group_key"].endswith(":"+group_name)),
                f"S01 baseline material identity for {group_name}")
            material_ids_by_group[group_name]=matched["material_id"]
            group_keys_by_name[group_name]=matched["group_key"]
        assert set(material_ids_by_group.values())==initial_materials,\
            "S01 group-to-material identities must be one-to-one"
        pass_scenario("S01",before,["production sync over real files and PostgreSQL"],
            ["two material rows", "16-field analytical records", "source/material identities and links",
             "versions/provenance/stages/policy/moderation/evaluations", "methodology excluded"],
            {"summary":first,"material_ids":sorted(initial_materials),"counts":_counts(incremental_repo)})
        with incremental_repo.engine.connect() as conn:
            initial_source_ids=set(conn.scalars(select(SourceAliasRow.source_id)).all())
            initial_material_ids=set(conn.scalars(select(MaterialRow.id)).all())

        active="S02";scenario_tick=time.perf_counter();before=_counts(incremental_repo);calls_before=json.loads(json.dumps(counters));second=run()
        assert second["status"]=="success" and second["files_seen"]==4 and second["skipped_materials"]==2
        assert len(counters["analysis"])==len(calls_before["analysis"])
        assert len(counters["enrichment"])==len(calls_before["enrichment"])
        assert len(counters["moderation"])==len(calls_before["moderation"])
        assert _counts(incremental_repo)["versions"]==before["versions"]
        with incremental_repo.engine.connect() as conn:
            assert set(conn.scalars(select(SourceAliasRow.source_id)).all())==initial_source_ids
            assert set(conn.scalars(select(MaterialRow.id)).all())==initial_material_ids
        assert second["run_id"]!=first["run_id"] and _counts(incremental_repo)["runs"]==before["runs"]+1
        pass_scenario("S02",before,["repeat production inventory and sync"],
            ["scan observed 4 source files", "no inference calls", "no new versions", "new run row"],
            {"summary":second,"agent_call_deltas":{"enrichment":0,"analysis":0,"moderation":0}})

        active="S03";scenario_tick=time.perf_counter();before=_counts(incremental_repo);group_c=input_root/"Topic C";group_c.mkdir()
        (group_c/"lesson.txt").write_text("Кластеризация выявляет группы наблюдений без заданных меток.",encoding="utf-8")
        added=run();assert added["new_materials"]==1 and added["processed_materials"]==1
        assert _counts(incremental_repo)["materials"]==before["materials"]+1
        assert _counts(incremental_repo)["versions"]==before["versions"]+1
        group_c_id=_exactly_one((row["material_id"] for row in incremental_repo.get_material_identity_rows()
            if row["grouping_mode"]=="folder" and row["group_key"].endswith(":Topic C")),
            "S03 Topic C material identity")
        pass_scenario("S03",before,["add one new grouped TXT material"],["exactly one new material and version"],
            {"summary":added,"material_id":group_c_id})

        active="S04";scenario_tick=time.perf_counter();before=_counts(incremental_repo)
        target_id=material_ids_by_group["Topic A"]
        assert any(row["id"]==target_id for row in incremental_repo.approved_records()),\
            f"S04 stable Topic A material {target_id} is not eligible in the current approved selection"
        old_digest=incremental_repo.current_record(target_id)["content"]
        with Session(incremental_repo.engine) as session:
            old_content_digest=session.scalar(select(MaterialVersionRow.content_digest).where(
                MaterialVersionRow.material_id==target_id,MaterialVersionRow.is_current.is_(True)))
            old_target_source_ids={row.source_id for row in session.scalars(select(MaterialSourceRow).where(
                MaterialSourceRow.material_id==target_id,MaterialSourceRow.active.is_(True))).all()}
        old_versions=[row for row in versions if row.material_id==target_id]
        lesson_a.write_text("Линейная регрессия после редактирования включает новый признак и меняет числовой прогноз.",encoding="utf-8")
        preconditions_before=len(moderation_preconditions)
        edited=run();assert edited["changed_materials"]==1
        edited_record=incremental_repo.current_record(target_id)
        assert edited_record is not None and edited_record["content"]!=old_digest
        with Session(incremental_repo.engine) as session:
            current_versions=session.scalars(select(MaterialVersionRow).where(MaterialVersionRow.material_id==target_id)).all()
            old_current=session.scalars(select(ModerationResultRow).where(ModerationResultRow.material_id==target_id,
                ModerationResultRow.current.is_(False))).all()
        assert len(current_versions)==2 and sum(item.is_current for item in current_versions)==1
        current_digest=_exactly_one((row.content_digest for row in current_versions if row.is_current),
            f"S04 current version digest for {target_id}")
        assert current_digest!=old_content_digest
        with Session(incremental_repo.engine) as session:
            assert {row.source_id for row in session.scalars(select(MaterialSourceRow).where(
                MaterialSourceRow.material_id==target_id,MaterialSourceRow.active.is_(True))).all()}==old_target_source_ids
        current_preconditions=[item for item in moderation_preconditions[preconditions_before:]
            if item["material_id"]==target_id]
        moderation_precondition=_exactly_one(current_preconditions,
            f"S04 current-run moderation precondition for {target_id}")
        assert old_current and moderation_precondition["status_before_moderation"]=="pending",\
            f"S04 expected one current-run moderation observation for {target_id}; got {current_preconditions}"
        pass_scenario("S04",before,["edit existing source then sync"],
            ["stable material id", "new digest/version", "old version retained", "old moderation no longer current",
             "pending observed before new moderation"],
            {"summary":edited,"material_id":target_id,"versions":len(current_versions),"status_before_moderation":"pending"})

        active="S05";scenario_tick=time.perf_counter();before=_counts(incremental_repo);old_path=worksheet_b;new_path=group_b/"renamed-worksheet.md"
        old_path.rename(new_path);renamed=run()
        with Session(incremental_repo.engine) as session:
            aliases=session.scalars(select(SourceAliasRow).where(SourceAliasRow.uri.in_(
                [old_path.resolve().as_uri(),new_path.resolve().as_uri()]))).all()
        assert len(aliases)>=2
        identity_ids={row.source_identity_id for row in aliases}
        assert len(identity_ids)==1 and renamed["changed_materials"]==0
        assert _counts(incremental_repo)["versions"]==before["versions"]
        pass_scenario("S05",before,["rename one file without changing bytes"],
            ["one stable source identity", "old/new URI aliases retained", "no content version"],
            {"summary":renamed,"stable_source_identity_id":_exactly_one(identity_ids,"S05 renamed source identity"),
             "path_derived_source_ids":[row.source_id for row in aliases]})

        active="S06";scenario_tick=time.perf_counter();before=_counts(incremental_repo)
        with Session(incremental_repo.engine) as session:
            original_alias=_exactly_one(session.scalars(select(SourceAliasRow).where(
                SourceAliasRow.uri==new_path.resolve().as_uri())).all(),
                f"S06 original source alias for {new_path}")
            existing_identity=original_alias.source_identity_id
            existing_path_source_id=original_alias.source_id
        topic_b_id=material_ids_by_group["Topic B"]
        original_record_before=incremental_repo.current_record(topic_b_id)
        assert original_record_before is not None,f"S06 baseline material {topic_b_id} disappeared before copy"
        with Session(incremental_repo.engine) as session:
            versions_before=len(session.scalars(select(MaterialVersionRow).where(
                MaterialVersionRow.material_id==topic_b_id)).all())
            moderations_before=len(session.scalars(select(ModerationResultRow).where(
                ModerationResultRow.material_id==topic_b_id)).all())
        copy_path=group_b/"000-identical-copy.md"
        copy_path.write_bytes(new_path.read_bytes());copied=run()
        with Session(incremental_repo.engine) as session:
            sources=session.scalars(select(MaterialSourceRow).where(
                MaterialSourceRow.material_id==topic_b_id,MaterialSourceRow.active.is_(True))).all()
        assert len({row.source_identity_id for row in sources})==3
        assert copied["status"]=="success" and copied["failed"]==0,\
            f"S06 sync must succeed without processing failures: {copied}"
        assert copied["changed_materials"]==1 and len(sources)==3
        identity_after=_exactly_one((row for row in incremental_repo.get_material_identity_rows()
            if row["material_id"]==topic_b_id),f"S06 persistent identity for baseline material {topic_b_id}")
        assert identity_after["group_key"]==group_keys_by_name["Topic B"],\
            f"S06 existing folder group key changed: {identity_after}"
        assert identity_after["source_identity_ids"] and \
            set(identity_after["source_identity_ids"])=={row.source_identity_id for row in sources},\
            f"S06 material identity membership differs from active source links: identity={identity_after}, links={sources}"
        assert _counts(incremental_repo)["materials"]==before["materials"],\
            "S06 must not create or merge a logical material when adding an identical source"
        with Session(incremental_repo.engine) as session:
            versions_after=session.scalars(select(MaterialVersionRow).where(
                MaterialVersionRow.material_id==topic_b_id)).all()
            uri_aliases=session.scalars(select(SourceAliasRow).where(
                SourceAliasRow.uri.in_([new_path.resolve().as_uri(),copy_path.resolve().as_uri()]))).all()
            moderation_rows=session.scalars(select(ModerationResultRow).where(
                ModerationResultRow.material_id==topic_b_id)).all()
        uri_identities={row.uri:row.source_identity_id for row in uri_aliases}
        assert set(uri_identities)=={new_path.resolve().as_uri(),copy_path.resolve().as_uri()},\
            f"S06 expected original and copied URI aliases; found {uri_identities}"
        assert len(versions_after)==versions_before+1 and sum(row.is_current for row in versions_after)==1,\
            f"S06 group content change must add one current version while retaining history: {versions_after}"
        assert uri_identities[new_path.resolve().as_uri()]==existing_identity
        assert uri_identities[copy_path.resolve().as_uri()]!=existing_identity
        with Session(incremental_repo.engine) as session:
            copied_source_id=_exactly_one(session.scalars(select(SourceAliasRow.source_id).where(
                SourceAliasRow.uri==copy_path.resolve().as_uri())).all(),f"S06 copy source alias for {copy_path}")
            original_source_id=_exactly_one(session.scalars(select(SourceAliasRow.source_id).where(
                SourceAliasRow.uri==new_path.resolve().as_uri())).all(),f"S06 original source alias for {new_path}")
        assert original_source_id==existing_path_source_id,\
            "S06 the earlier-sorting copy must not take over the original path-derived source ID"
        assert copied_source_id!=existing_path_source_id,\
            "S06 the copied path must have its own path-derived source ID"
        current_record=incremental_repo.current_record(topic_b_id)
        approved_by_id={row["id"]:row for row in incremental_repo.approved_records()}
        assert topic_b_id in approved_by_id,\
            f"S06 material {topic_b_id} lost approved eligibility: current={current_record}, moderation_rows={moderation_rows}"
        assert current_record["moderation_status"]=="approved",\
            f"S06 current material status is not approved: {current_record}"
        assert len(moderation_rows)==moderations_before+1 and sum(row.current for row in moderation_rows)==1,\
            f"S06 must retain prior moderation history and create one current decision: {moderation_rows}"
        current_digest=_exactly_one((row.content_digest for row in versions_after if row.is_current),
            f"S06 current content digest for {topic_b_id}")
        assert all(not row.current for row in moderation_rows if row.content_digest!=current_digest),\
            f"S06 stale moderation decisions must not remain current: {moderation_rows}"
        current_moderation=_exactly_one((row for row in moderation_rows if row.current),
            f"S06 current moderation result for {topic_b_id}")
        assert current_moderation.content_digest==current_digest and \
            current_moderation.operation_status=="success" and current_moderation.decision=="approved",\
            f"S06 current moderation does not match the edited material version: {current_moderation}"
        pass_scenario("S06",before,["add lexically earlier byte-identical copy"],
            ["persistent material ID retained", "original path identity retained", "copy got distinct identity",
             "three source links agree with group identity", "one new content version retained with history",
             "material remains in approved selection", "no logical duplicate created"],
            {"summary":copied,"material_id":topic_b_id,"source_identity_ids":sorted(row.source_identity_id for row in sources),
             "topic_after_reanalysis":current_record["topic"],"moderation_history_rows":len(moderation_rows)})

        active="S07";scenario_tick=time.perf_counter();before=_counts(incremental_repo)
        group_d=input_root/"Topic D";group_e=input_root/"Topic E";group_d.mkdir();group_e.mkdir()
        same="Повторяющийся бинарный digest для неоднозначного перемещения."
        d_file=group_d/"a.txt";e_file=group_e/"b.txt";d_file.write_text(same,encoding="utf-8");e_file.write_text(same,encoding="utf-8")
        created=run()
        with Session(incremental_repo.engine) as session:
            old_identity_ids={row.current_uri:row.source_identity_id for row in
                session.scalars(select(SourceIdentityRow)).all() if row.current_uri in
                {d_file.resolve().as_uri(),e_file.resolve().as_uri()}}
        d_new=input_root/"Topic F";e_new=input_root/"Topic G";d_new.mkdir();e_new.mkdir()
        d_file.rename(d_new/"z.txt");e_file.rename(e_new/"y.txt")
        moved=run()
        new_d=_exactly_one((row for row in incremental_repo.get_material_identity_rows()
            if row["grouping_mode"]=="folder" and row["group_key"].endswith(":Topic F")),
            "S07 Topic F material identity")
        new_e=_exactly_one((row for row in incremental_repo.get_material_identity_rows()
            if row["grouping_mode"]=="folder" and row["group_key"].endswith(":Topic G")),
            "S07 Topic G material identity")
        assert new_d["material_id"]!=new_e["material_id"]
        assert not set(new_d["source_identity_ids"])&set(new_e["source_identity_ids"])
        assert all(new_id not in old_identity_ids.values() for new_id in [*new_d["source_identity_ids"],*new_e["source_identity_ids"]])
        assert len(old_identity_ids)==2
        moved_identity_map={"Topic F":sorted(new_d["source_identity_ids"]),
            "Topic G":sorted(new_e["source_identity_ids"])}
        repeated_move=run();assert repeated_move["status"]=="success"
        replay_map={row["group_key"].rsplit(":",1)[-1]:sorted(row["source_identity_ids"])
            for row in incremental_repo.get_material_identity_rows()
            if row["group_key"].endswith(("Topic F","Topic G"))}
        assert replay_map==moved_identity_map
        pass_scenario("S07",before,["create two same-digest sources then move both to new URIs"],
            ["ambiguous candidates not merged", "new groups retain distinct identities"],
            {"created_summary":created,"move_summary":moved,"replay_summary":repeated_move,
             "old_identity_ids":old_identity_ids,"new_identity_ids":moved_identity_map})

        active="S08";scenario_tick=time.perf_counter();before=_counts(incremental_repo)
        generated_id="acceptance-generated-"+str(uuid.uuid4())
        run_id=incremental_repo.start_run()
        now=datetime.now(timezone.utc)
        generated_record=AnalyticalRecord(id=generated_id,subject="Синтетическая дисциплина",
            topic="Generated fixture",content="Явно синтетическая generated запись.",
            annotation="Сгенерированный тестовый материал сохранён без реализации агента генерации.",
            lesson_type="theory",moderation_status="pending",is_generated=True)
        generated_meta=AnalysisMetadata(material_id=generated_id,source_ids=[],input_digest="b"*64,
            model="test-fixture",status="success",started_at=now,finished_at=now,duration_seconds=0)
        incremental_repo.store_analysis(MaterialAnalysisResult(record=generated_record,metadata=generated_meta),
            content_digest="c"*64,pipeline_digest="acceptance-generated",source_fingerprints=[],run_id=run_id,
            stage_states={"analysis":"success"},coverage={"text":"synthetic"},provenance={"fixture":True})
        incremental_repo.attach_sources(generated_id,[],{})
        group_c_file=_exactly_one(group_c.glob("lesson.txt"),"S08 Topic C lesson file")
        group_c_file.unlink();deleted=run()
        with Session(incremental_repo.engine) as session:
            deleted_state=session.get(MaterialProcessingRow,group_c_id)
            generated_state=session.get(MaterialProcessingRow,generated_id)
            old_c_versions=session.scalars(select(MaterialVersionRow).where(
                MaterialVersionRow.material_id==group_c_id)).all()
        assert generated_state is not None and generated_state.active
        assert deleted["removed_materials"]>=1 and deleted_state is not None and not deleted_state.active
        assert len(old_c_versions)==1
        with Session(incremental_repo.engine) as session:
            assert session.scalar(select(func.count()).select_from(MaterialSourceRow).where(
                MaterialSourceRow.material_id==group_c_id,MaterialSourceRow.active.is_(True)))==0
        pass_scenario("S08",before,["insert generated fixture, remove one source material, sync"],
            ["deleted logical material deactivated without deleting history", "generated record remains active"],
            {"summary":deleted,"generated_material_id":generated_id,"generated_active":generated_state.active})

        active="S09";scenario_tick=time.perf_counter();before=_counts(incremental_repo)
        # Two independent DOCX materials intentionally embed the same image
        # bytes. Real office extraction/inventory must preserve two origins and
        # must not semantically merge the lessons.
        from PIL import Image,ImageDraw
        from docx import Document
        from docx.shared import Inches
        shared_png=tmp_path/"shared-attachment.png"
        image=Image.new("RGB",(80,48),"white");ImageDraw.Draw(image).ellipse((12,8,66,42),fill="red");image.save(shared_png)
        shared_docs=[]
        for folder_name,lesson_text in (("Topic H","Отдельный материал о проверке качества данных."),
                ("Topic I","Другой материал о подготовке выборки данных.")):
            folder=input_root/folder_name;folder.mkdir()
            path=folder/"lesson.docx";document=Document();document.add_paragraph(lesson_text)
            document.add_picture(str(shared_png),width=Inches(1))
            document.save(path);shared_docs.append(path)
        shared_added=run();assert shared_added["new_materials"]==2
        doc_rows=[]
        for path in shared_docs:
            source=_exactly_one((item for item in inventory_paths([input_root])[0]
                if item.uri==path.resolve().as_uri()),f"S09 inventory source for {path.name}")
            doc_rows.append(source)
        shared_material_ids=[]
        with Session(incremental_repo.engine) as session:
            for source in doc_rows:
                link=session.scalar(select(MaterialSourceRow).where(MaterialSourceRow.source_id==source.source_id,
                    MaterialSourceRow.active.is_(True)))
                assert link is not None
                shared_material_ids.append(link.material_id)
            assert len(set(shared_material_ids))==2
        extracted=json.loads((cfg.app.results_dir/"extraction.json").read_text(encoding="utf-8"))
        extracted_by_id={item["source_id"]:item for item in extracted["results"]}
        image_artifacts_by_source={source.source_id:_exactly_one((item for item in extracted_by_id[source.source_id]["media_files"]
            if item.get("type")=="image"),f"S09 extracted image for source {source.source_id}")
            for source in doc_rows}
        assert len(image_artifacts_by_source)==2,"S09 expects exactly two shared-image appearances from its two DOCX files"
        shared_digests={item["sha256"] for item in image_artifacts_by_source.values()}
        shared_parents={item["parent_id"] for item in image_artifacts_by_source.values()}
        assert len(shared_digests)==1 and len(shared_parents)==2,\
            f"S09 shared bytes must retain separate source parents: {image_artifacts_by_source}"
        prior_sources={row["id"]:{"content":row["content"]} for row in incremental_repo.approved_records()}
        before_incomplete=_counts(incremental_repo)
        missing=tmp_path/"unavailable-root";cfg.source.locations=[str(input_root),str(missing)]
        incomplete=run();assert incomplete["status"]=="partial" and not incomplete["deletion_detection_complete"]
        after_incomplete=_counts(incremental_repo)
        assert all(after_incomplete[key]==value for key,value in before_incomplete.items() if key!="runs")
        assert after_incomplete["runs"]==before_incomplete["runs"]+1
        assert {row["id"]:{"content":row["content"]} for row in incremental_repo.approved_records()}==prior_sources
        with Session(incremental_repo.engine) as session:
            shared_links=session.scalars(select(MaterialSourceRow).where(
                MaterialSourceRow.material_id.in_(shared_material_ids),MaterialSourceRow.active.is_(True))).all()
        assert len(shared_links)==2
        pass_scenario("S09",before,["add two grouped DOCX lessons sharing one embedded image; then scan with unavailable root"],
            ["partial status diagnosed", "no identity/deactivation/version mutation", "group membership retained"],
            {"summary":incomplete,"shared_attachment_sha256":_exactly_one(shared_digests,"S09 shared image digest"),
             "separate_material_ids":shared_material_ids,"distinct_parent_ids":sorted(shared_parents),
             "existing_approved_ids":sorted(prior_sources)})
        cfg.source.locations=[str(input_root)]

        active="S10";scenario_tick=time.perf_counter();before=_counts(incremental_repo);analysis_calls_before=len(counters["analysis"])
        moderation_before=len(counters["moderation"]);versions_before=before["versions"]
        policy_before=_exactly_one(policy_cache.keys(),"S10 baseline cached policy")
        old_moderation_policy_digest=_exactly_one({item["policy_digest"] for item in counters["moderation"]
            if item["material_id"] in initial_materials},"S10 baseline moderation policy digest")
        preconditions_before=len(moderation_preconditions)
        methodology.write_text("Учебный материал обязан формулировать учебную цель.\nРекомендуется включать пример.",encoding="utf-8")
        policy_changed=run()
        assert policy_changed["policy_changed_materials"]>=1, json.dumps(policy_changed,ensure_ascii=False,default=str)
        assert len(counters["analysis"])==analysis_calls_before
        assert len(counters["moderation"])>moderation_before
        assert _counts(incremental_repo)["versions"]==versions_before
        assert len(policy_cache)>=2 and policy_before in policy_cache
        with Session(incremental_repo.engine) as session:
            old_policy_rows=session.scalars(select(ModerationResultRow).where(
                ModerationResultRow.policy_digest==old_moderation_policy_digest)).all()
            assert old_policy_rows and all(not row.current for row in old_policy_rows)
        current_preconditions=moderation_preconditions[preconditions_before:]
        assert current_preconditions and all(item["status_before_moderation"]!="approved"
            for item in current_preconditions)
        pass_scenario("S10",before,["edit policy only and resync"],
            ["policy digest changes", "no content versions", "analysis reused", "moderation reruns"],
            {"summary":policy_changed,"policy_digests":sorted(policy_cache),
             "analysis_call_delta":len(counters["analysis"])-analysis_calls_before,
             "moderation_call_delta":len(counters["moderation"])-moderation_before})

        active="S11";scenario_tick=time.perf_counter();before=_counts(incremental_repo)
        target_file=lesson_a;previous_content=incremental_repo.current_record(target_id)["content"]
        target_file.write_text("FAIL_AGENT. Линейная регрессия обновлена и требует безопасного повтора.",encoding="utf-8")
        failure["marker"]="FAIL_AGENT";failure["used"]=False
        healthy_file=lesson_b;healthy_file.write_text("Классификация обновляет второй материал и продолжает обработку.",encoding="utf-8")
        failed=run();assert failed["status"]=="partial" and failure["used"]
        assert failed["failed"]>=1
        failed_id=_exactly_one((item["material_id"] for item in counters["analysis"]
            if item.get("injected_failure")),"S11 injected analysis failure event")
        assert failed_id==target_id,\
            f"S11 injected failure should target the stable Topic A material {target_id}, got {failed_id}"
        assert incremental_repo.current_record(failed_id)["moderation_status"]=="pending"
        assert incremental_repo.current_record(failed_id)["content"]==previous_content
        failure["marker"]=None;recovered=run()
        assert recovered["changed_materials"]>=1 and incremental_repo.current_record(failed_id)["moderation_status"]=="approved"
        pass_scenario("S11",before,["inject one analysis failure, then recover"],
            ["old approval not reused", "previous content/history retained", "failure isolated", "retry succeeds"],
            {"failure_summary":failed,"recovery_summary":recovered,"failed_material_id":failed_id})

        active="S12";scenario_tick=time.perf_counter();before=_counts(incremental_repo)
        lesson_a.write_text("Линейная регрессия получает изменение перед прерыванием.",encoding="utf-8")
        healthy_file.write_text("Классификация получает изменение перед прерыванием.",encoding="utf-8")
        failure["interrupt_at"]=2;failure["analysis_since_interrupt"]=0
        try:run()
        except KeyboardInterrupt:pass
        else:raise AssertionError("controlled interruption was not raised")
        with Session(incremental_repo.engine) as session:
            latest=session.scalar(select(ProcessingRunRow).order_by(ProcessingRunRow.started_at.desc()))
            saved=int(session.scalar(select(func.count()).select_from(MaterialRow)) or 0)
        assert latest.status=="cancelled" and saved>=before["materials"]
        failure["interrupt_at"]=None;resumed=run()
        assert resumed["status"]=="success" and resumed["changed_materials"]>=1
        assert all(row["moderation_status"]=="approved" for row in incremental_repo.approved_records())
        pass_scenario("S12",before,["interrupt after one material checkpoint, then resume"],
            ["run marked cancelled", "saved rows preserved", "resume completes without duplicate logical IDs"],
            {"interruption_kind":"controlled KeyboardInterrupt","process_terminated":False,
             "resume_summary":resumed,"logical_material_count":_counts(incremental_repo)["materials"]})

        active="S14";scenario_tick=time.perf_counter()
        destination_schema=os.environ.get("EDUAGENT_INCREMENTAL_DEST_SCHEMA","").strip()
        if not destination_schema.startswith("eduagent_inc_dest_"):
            raise AssertionError("S14 requires a separate eduagent_inc_dest_<suffix> schema")
        if backend=="postgres":
            destination=PostgresRepository(os.environ["EDUAGENT_INCREMENTAL_TEST_DSN"],schema=destination_schema)
        elif backend=="sqlite":
            destination=PostgresRepository(os.environ["EDUAGENT_INCREMENTAL_DEST_SQLITE_DSN"],schema=destination_schema)
            destination.initialize()
        else:
            raise AssertionError(f"unsupported scenario test backend: {backend}")
        try:
            if backend=="postgres":
                diagnosis=destination.diagnose()
                if not diagnosis.get("ready") or diagnosis.get("schema_create"):
                    raise AssertionError("S14 destination must be initialized and DML-only")
            else:
                assert destination.schema_state()["state"]=="compatible",\
                    "S14 SQLite destination adapter must use the initialized compatible local schema"
            destination_before=_counts(destination)
            if any(value for key,value in destination_before.items() if key!="runs"):
                raise AssertionError("S14 destination schema must be empty before import")
            snapshot=incremental_repo.export_snapshot()
            imported=destination.import_snapshot(snapshot)
            source_snapshot=incremental_repo.export_snapshot()
            destination_snapshot=destination.export_snapshot()
            assert source_snapshot["schema_version"]==destination_snapshot["schema_version"]
            def canonical_tables(value):
                return {table:sorted(json.dumps(row,ensure_ascii=False,sort_keys=True,default=str)
                    for row in rows) for table,rows in value["tables"].items()}
            assert canonical_tables(source_snapshot)==canonical_tables(destination_snapshot)
            count_once=_counts(destination)
            repeated=destination.import_snapshot(snapshot)
            count_twice=_counts(destination)
            assert count_once==count_twice
            assert canonical_tables(destination.export_snapshot())==canonical_tables(source_snapshot)
            incompatible=dict(snapshot);incompatible["schema_version"]=-1
            try:destination.import_snapshot(incompatible)
            except ValueError:pass
            else:raise AssertionError("incompatible snapshot version must be rejected")
            assert _counts(destination)==count_twice
            assert canonical_tables(destination.export_snapshot())==canonical_tables(source_snapshot)
            pass_scenario("S14",destination_before,["export source snapshot; import twice into separate destination schema"],
                ["all versioned tables round-trip", "second import is count-idempotent",
                 "incompatible schema version rejected without mutation"],
                {"imported_rows":imported,"repeat_import_rows":repeated,
                 "destination_counts":count_twice,"schema_version":snapshot["schema_version"]},
                after_counts=count_twice)
        finally:
            destination.close()
    except BaseException as exc:
        from eduagent.storage.postgres import safe_database_error
        report["errors"].append({"scenario":active,"type":type(exc).__name__,
            "message":safe_database_error(exc,os.environ.get("EDUAGENT_INCREMENTAL_TEST_DSN"))})
        report["scenarios"].setdefault(active,{})["status"]="failed"
        if active=="S06":
            try:
                stable_id=locals().get("material_ids_by_group",{}).get("Topic B")
                with Session(incremental_repo.engine) as session:
                    material=session.get(MaterialRow,stable_id) if stable_id else None
                    identity=session.get(MaterialIdentityRow,stable_id) if stable_id else None
                    links=session.scalars(select(MaterialSourceRow).where(
                        MaterialSourceRow.material_id==stable_id)).all() if stable_id else []
                    versions=session.scalars(select(MaterialVersionRow).where(
                        MaterialVersionRow.material_id==stable_id)).all() if stable_id else []
                    moderation=session.scalars(select(ModerationResultRow).where(
                        ModerationResultRow.material_id==stable_id)).all() if stable_id else []
                    run_row=session.get(ProcessingRunRow,(last_sync_summary["value"] or {}).get("run_id")) \
                        if last_sync_summary["value"] else None
                with Session(incremental_repo.engine) as session:
                    aliases=session.scalars(select(SourceAliasRow)).all()
                report["scenario_diagnostics"]={"S06":{
                    "last_sync_summary":last_sync_summary["value"],
                    "material_id":stable_id,
                    "material":{"id":material.id,"topic":material.topic,
                        "moderation_status":material.moderation_status} if material else None,
                    "material_identity":{"material_id":identity.material_id,"grouping_mode":identity.grouping_mode,
                        "group_key":identity.group_key,"source_identity_ids":identity.source_identity_ids,
                        "active":identity.active} if identity else None,
                    "active_material_sources":[{"source_id":row.source_id,"source_identity_id":row.source_identity_id,
                        "uri":row.uri,"sha256":row.sha256} for row in links if row.active],
                    "source_aliases":[{"source_id":row.source_id,"source_identity_id":row.source_identity_id,
                        "uri":row.uri,"sha256":row.last_sha256} for row in aliases
                        if row.uri.endswith(("renamed-worksheet.md","000-identical-copy.md"))],
                    "versions":[{"version_id":row.version_id,"content_digest":row.content_digest,
                        "is_current":row.is_current} for row in versions],
                    "moderation_results":[{"result_id":row.result_id,"content_digest":row.content_digest,
                        "policy_digest":row.policy_digest,"operation_status":row.operation_status,
                        "decision":row.decision,"current":row.current} for row in moderation],
                    "approved_material_ids":[row["id"] for row in incremental_repo.approved_records()],
                    "processing_run":{"run_id":run_row.run_id,"status":run_row.status,
                        "errors":run_row.errors,"summary":run_row.summary} if run_row else None}}
            except Exception as diagnostic_error:
                report.setdefault("scenario_diagnostics",{})["S06_collection_error"]={
                    "type":type(diagnostic_error).__name__,"message":str(diagnostic_error)[:500]}
        for sid in scenario_ids:
            if report["scenarios"][sid]["status"]=="not_run" and int(sid[1:])>int(active[1:]):
                report["scenarios"][sid]={"status":"blocked","reason":f"prerequisite {active} failed"}
        raise
    finally:
        report["finished_at"]=datetime.now(timezone.utc).isoformat()
        report["final_counts"]=_counts(incremental_repo)
        report["source_scan_runs"]=source_scan_scenarios
        _write_scenario_report(report)
    return report


def test_postgres_production_sync_incremental_s01_s12(incremental_repo,tmp_path,monkeypatch):
    _run_incremental_scenario_sequence(incremental_repo,tmp_path,monkeypatch,backend="postgres")


def test_incremental_acceptance_s01_s12_sqlite_replay(tmp_path,monkeypatch):
    """Replay the same S01–S12 scenario function on real SQLite repository methods.

    This is behavior preflight only; PostgreSQL privileges, dialect, DDL, and
    concurrency assertions remain host-only.
    """
    primary_dsn=f"sqlite:///{(tmp_path/'scenario-primary.sqlite').as_posix()}"
    destination_dsn=f"sqlite:///{(tmp_path/'scenario-destination.sqlite').as_posix()}"
    monkeypatch.setenv("EDUAGENT_TEST_POSTGRES_DSN",primary_dsn)
    monkeypatch.setenv("EDUAGENT_INCREMENTAL_TEST_DSN",primary_dsn)
    monkeypatch.setenv("EDUAGENT_INCREMENTAL_DEST_SQLITE_DSN",destination_dsn)
    monkeypatch.setenv("EDUAGENT_INCREMENTAL_TEST_SCHEMA","eduagent_inc_sqlite_replay")
    monkeypatch.setenv("EDUAGENT_INCREMENTAL_DEST_SCHEMA","eduagent_inc_dest_sqlite_replay")
    scenario_report_path=tmp_path/"sqlite-scenario-replay.json"
    monkeypatch.setenv("EDUAGENT_INCREMENTAL_SCENARIO_REPORT",str(scenario_report_path))
    repo=PostgresRepository(primary_dsn,schema="eduagent_inc_sqlite_replay")
    try:
        repo.initialize()
        report=_run_incremental_scenario_sequence(repo,tmp_path,monkeypatch,backend="sqlite")
        expected={f"S{i:02}" for i in range(1,13)}|{"S14"}
        actual={sid for sid,scenario in report["scenarios"].items() if scenario.get("status")=="passed"}
        status_text=json.dumps({sid:scenario.get("status") for sid,scenario in report["scenarios"].items()},sort_keys=True)
        assert expected<=actual, f"SQLite replay did not complete all shared scenarios: statuses={status_text}"
        persisted=json.loads(scenario_report_path.read_text(encoding="utf-8"))
        assert {sid for sid,row in persisted["scenarios"].items() if row.get("status")=="passed"}>=expected,\
            "persisted SQLite scenario report is incomplete"
    finally:
        repo.close()
