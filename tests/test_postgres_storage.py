from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, MaterialAnalysisResult
from eduagent.config import load_config
from eduagent.grouping import group_files
from eduagent.inventory import inventory_paths
from eduagent.moderation import (CriterionEvaluation, MethodologicalModerationAgent,
    ModerationResult, PolicyCriterion, ScoreSummary)
from eduagent.storage.postgres import (Base, CriterionEvaluationRow, MaterialIdentityRow,
    MaterialProcessingRow, MaterialRow, MaterialVersionRow, ModerationResultRow,
    PostgresRepository, SchemaVersionRow, SourceIdentityRow, _PostgresAdvisoryLock,
    safe_database_error)


def test_real_local_yaml_contains_strict_storage_configuration():
    config=load_config("configs/local.yaml")
    assert config.storage.enabled is True
    assert config.storage.dsn_env=="EDUAGENT_STORAGE_DSN"
    assert config.storage.schema_name=="eduagent"
    assert config.storage.connect_timeout_seconds==5
    assert config.storage.allow_schema_create is False
    assert load_config("configs/example.yaml").storage.allow_schema_create is False


def make_analysis(material_id="logical-a", text="first version", *, status="success", generated=False):
    now=datetime.now(timezone.utc)
    record=AnalyticalRecord(id=material_id,subject="Математика",topic="Регрессия",content=text,
        annotation="Учебная запись для проверки хранения и версионирования.",lesson_type="theory",
        is_generated=generated)
    metadata=AnalysisMetadata(material_id=material_id,source_ids=["source-1"],input_digest="a"*64,
        model="qwen3.5:4b",status=status,started_at=now,finished_at=now,duration_seconds=0)
    return MaterialAnalysisResult(record=record,metadata=metadata)


def repository(tmp_path):
    result=PostgresRepository(f"sqlite:///{(tmp_path/'v04.sqlite').as_posix()}")
    result.initialize()
    return result


def store(repo, result, digest, run_id, policy_digest=None):
    if policy_digest is not None:
        repo.activate_policy(policy_digest=policy_digest,run_id=run_id)
    return repo.store_analysis(result,content_digest=digest,pipeline_digest="pipeline-1",
        source_fingerprints=[{"source_id":"source-1","sha256":digest}],run_id=run_id,
        stage_states={"analysis":result.metadata.status},coverage={"chunks":1},
        provenance={"source":"fixture"},policy_digest=policy_digest)


def test_analytical_table_matches_current_16_field_pydantic_schema(tmp_path):
    assert set(MaterialRow.__table__.columns.keys())==set(AnalyticalRecord.model_fields)
    assert len(MaterialRow.__table__.columns)==16
    repo=repository(tmp_path)
    try:
        run_id=repo.start_run()
        result=make_analysis(generated=True)
        store(repo,result,"b"*64,run_id)
        saved=repo.current_record(result.record.id)
        assert saved["is_generated"] is True
        assert saved["moderation_status"]=="pending"
        repo.finish_run(run_id,"success",{})
    finally:repo.close()


def test_content_change_keeps_logical_row_adds_version_and_resets_approval(tmp_path):
    repo=repository(tmp_path)
    try:
        run_id=repo.start_run()
        first=make_analysis(text="first content")
        store(repo,first,"b"*64,run_id)
        with Session(repo.engine) as session,session.begin():
            row=session.get(MaterialRow,"logical-a");row.moderation_status="approved";row.moderation_score=100
        state=repo.prepare_material("logical-a",content_digest="c"*64,pipeline_digest="pipeline-1",
            policy_digest=None,run_id=run_id)
        assert state=="changed"
        pending=repo.current_record("logical-a")
        assert pending["moderation_status"]=="pending" and pending["moderation_score"] is None
        second=make_analysis(text="edited content")
        store(repo,second,"c"*64,run_id)
        with Session(repo.engine) as session:
            versions=session.scalars(select(MaterialVersionRow).where(MaterialVersionRow.material_id=="logical-a")).all()
        assert len(versions)==2 and sum(item.is_current for item in versions)==1
        assert repo.current_record("logical-a")["id"]=="logical-a"
    finally:repo.close()


def test_policy_change_invalidates_old_approval_without_changing_content(tmp_path):
    repo=repository(tmp_path)
    try:
        run_id=repo.start_run();result=make_analysis()
        store(repo,result,"b"*64,run_id)
        with Session(repo.engine) as session,session.begin():
            row=session.get(MaterialRow,"logical-a");row.moderation_status="approved";row.moderation_score=100
            metadata=session.get(MaterialProcessingRow,"logical-a");metadata.current_policy_digest="old-policy"
        repo.activate_policy(policy_digest="old-policy",run_id=run_id)
        state=repo.prepare_material("logical-a",content_digest="b"*64,pipeline_digest="pipeline-1",
            policy_digest="new-policy",run_id=run_id)
        assert state=="policy_changed"
        saved=repo.current_record("logical-a")
        assert saved["moderation_status"]=="needs_review" and saved["moderation_score"] is None
        assert repo.has_current("logical-a",content_digest="b"*64,pipeline_digest="pipeline-1",
            policy_digest="new-policy") is False
    finally:repo.close()


def test_dataset_policy_activation_invalidates_source_and_generated_approvals_and_rejects_stale_write(tmp_path):
    repo=repository(tmp_path)
    try:
        run1=repo.start_run();source=make_analysis("source-material")
        generated=make_analysis("generated-material",generated=True)
        store(repo,source,"b"*64,run1,policy_digest="policy-old")
        store(repo,generated,"c"*64,run1,policy_digest="policy-old")
        with Session(repo.engine) as session,session.begin():
            for material_id,digest in (("source-material","b"*64),("generated-material","c"*64)):
                row=session.get(MaterialRow,material_id);row.moderation_status="approved";row.moderation_score=100
                session.add(ModerationResultRow(result_id=f"mod-{material_id}",material_id=material_id,
                    content_digest=digest,policy_digest="policy-old",operation_status="success",
                    decision="approved",score=100,score_summary={},current=True,full_result={},created_at=datetime.now(timezone.utc)))
        assert {item["id"] for item in repo.approved_records()}=={"source-material","generated-material"}
        run2=repo.start_run()
        assert repo.activate_policy(policy_digest="policy-new",run_id=run2)==2
        assert repo.approved_records()==[]
        with Session(repo.engine) as session:
            materials=session.scalars(select(MaterialRow)).all()
            history=session.scalars(select(ModerationResultRow)).all()
        assert {item.moderation_status for item in materials}=={"needs_review"}
        assert len(history)==2 and not any(item.current for item in history)
        with pytest.raises(RuntimeError,match="policy"):
            repo.store_analysis(source,content_digest="b"*64,pipeline_digest="pipeline-1",
                source_fingerprints=[],run_id=run2,stage_states={},coverage={},provenance={},
                policy_digest="policy-old")
    finally:repo.close()


def test_prepare_materials_is_atomic_when_a_later_plan_is_invalid(tmp_path):
    repo=repository(tmp_path)
    try:
        run1=repo.start_run();first=make_analysis("atomic-a");second=make_analysis("atomic-b")
        store(repo,first,"b"*64,run1);store(repo,second,"c"*64,run1)
        run2=repo.start_run()
        plans=[{"material_id":"atomic-a","content_digest":"d"*64,"pipeline_digest":"pipeline-1",
            "policy_digest":None,"stage_fingerprints":{}},{"material_id":"atomic-b"}]
        with pytest.raises(KeyError):repo.prepare_materials(plans,run_id=run2)
        assert repo.current_record("atomic-a")["moderation_status"]=="pending"
        with Session(repo.engine) as session:
            state=session.get(MaterialProcessingRow,"atomic-a")
        assert state.current_content_digest=="b"*64 and state.processing_status=="success"
    finally:repo.close()


def test_moderation_and_per_criterion_evidence_are_persisted_separately(tmp_path):
    repo=repository(tmp_path)
    try:
        run_id=repo.start_run();analysis=make_analysis()
        store(repo,analysis,"b"*64,run_id,policy_digest="policy-current")
        # A bare field value is insufficient: downstream approved-use selection
        # requires a current, successful, digest-matched moderation result.
        with Session(repo.engine) as session,session.begin():
            session.get(MaterialRow,"logical-a").moderation_status="approved"
        assert repo.approved_records()==[]
        policy_criterion=PolicyCriterion(criterion_id="goal",name="Цель",description="Обозначить цель занятия.",
            original_wording="Материал обязан обозначать цель занятия.",kind="mandatory",mandatory=True,
            source_quote="Материал обязан обозначать цель занятия.",source_quote_verified=True)
        now=datetime.now(timezone.utc)
        evaluation=CriterionEvaluation(criterion_id="goal",status="passed",applicability="applicable",
            rationale="Найдена цель.",evidence_basis="quoted_source")
        result=ModerationResult(moderation_id="moderation-1",material_id="logical-a",analysis_digest="a"*64,
            policy_digest="policy-current",status="success",decision="approved",score=100,
            score_summary=ScoreSummary(score=100,method="test",applicable_criteria=1,checked_criteria=1,
                passed=1,failed=0,unknown=0,not_applicable=0,coverage=1,weighted=False,
                total_criteria=1,applicability_resolved_criteria=1,applicability_resolution_coverage=1),
            evaluations=[evaluation],policy_complete=True,policy_assessment={},material_coverage={"status":"complete"},
            provider="ollama",model="qwen3.5:4b",cache_identity="cache-id",duration_seconds=0,created_at=now)
        class Policy:
            criteria=[policy_criterion]
        repo.store_moderation(result,content_digest="b"*64,policy_digest="policy-current",policy=Policy())
        with Session(repo.engine) as session:
            moderation=session.get(ModerationResultRow,"moderation-1")
            stored=session.get(CriterionEvaluationRow,("moderation-1","goal"))
        assert moderation.decision=="approved" and moderation.current
        assert stored.mandatory is True and stored.applicability=="applicable"
        assert repo.current_record("logical-a")["moderation_status"]=="approved"
        assert len(repo.approved_records())==1
    finally:repo.close()


def test_education_graph_edges_atomically_materialize_previous_next_from_one_source(tmp_path):
    from types import SimpleNamespace
    from eduagent.education import build_education_graph

    repo=repository(tmp_path)
    try:
        run_id=repo.start_run()
        policy_criterion=PolicyCriterion(criterion_id="goal",name="Цель",description="Проверка цели.",
            original_wording="Материал обязан обозначать цель.",kind="mandatory",mandatory=True,
            source_quote="Материал обязан обозначать цель.",source_quote_verified=True)
        policy=SimpleNamespace(criteria=[policy_criterion])
        policy_digest="policy-graph"
        for material_id, content_digest in (("prev","b"*64),("next","c"*64)):
            result=make_analysis(material_id,text=f"content-{material_id}")
            if material_id=="prev":
                result=result.model_copy(update={"record":result.record.model_copy(update={
                    "learning_outcomes":["Определять скорость движения"]})})
            else:
                result=result.model_copy(update={"record":result.record.model_copy(update={
                    "prerequisites":["Определять скорость движения"]})})
            store(repo,result,content_digest,run_id,policy_digest=policy_digest)
            moderation=ModerationResult(moderation_id=f"moderation-{material_id}",material_id=material_id,
                analysis_digest=result.metadata.input_digest,policy_digest=policy_digest,status="success",
                decision="approved",score=100,score_summary=ScoreSummary(score=100,method="test",
                    applicable_criteria=1,checked_criteria=1,passed=1,failed=0,unknown=0,
                    not_applicable=0,coverage=1,weighted=False,total_criteria=1,
                    applicability_resolved_criteria=1,applicability_resolution_coverage=1),
                evaluations=[CriterionEvaluation(criterion_id="goal",status="passed",
                    applicability="applicable",rationale="Есть подтверждение.",evidence_basis="quoted_source")],
                policy_complete=True,policy_assessment={},material_coverage={"status":"complete"},
                provider="ollama",model="qwen3.5:4b",cache_identity=f"cache-{material_id}",duration_seconds=0,
                created_at=datetime.now(timezone.utc))
            repo.store_moderation(moderation,content_digest=content_digest,
                policy_digest=policy_digest,policy=policy)

        records=repo.approved_records()
        graph=build_education_graph(records)
        assert [(edge["previous_id"],edge["next_id"]) for edge in graph["edges"]]==[("prev","next")]
        import hashlib,json
        semantic_input=[{key:value for key,value in row.items() if key not in {"previous_ids","next_ids"}}
            for row in records]
        input_digest=hashlib.sha256(json.dumps(semantic_input,ensure_ascii=False,sort_keys=True,
            separators=(",",":"),default=str).encode("utf-8")).hexdigest()
        with pytest.raises(ValueError,match="input changed"):
            repo.persist_educational_graph(graph=graph,material_ids=["prev","next"],run_id=run_id,
                input_digest="d"*64,output_digest="e"*64)
        count=repo.persist_educational_graph(graph=graph,material_ids=["prev","next"],run_id=run_id,
            input_digest=input_digest,output_digest="e"*64)
        assert count==2
        assert repo.current_record("prev")["next_ids"]==["next"]
        assert repo.current_record("next")["previous_ids"]==["prev"]
        with Session(repo.engine) as session:
            previous_version=session.scalar(select(MaterialVersionRow).where(MaterialVersionRow.material_id=="prev"))
            next_version=session.scalar(select(MaterialVersionRow).where(MaterialVersionRow.material_id=="next"))
        assert previous_version.analytical_record["next_ids"]==["next"]
        assert next_version.analytical_record["previous_ids"]==["prev"]
    finally:repo.close()


def test_source_and_material_identity_survive_rename_and_same_path_edit(tmp_path):
    root=tmp_path/"inputs";root.mkdir();path=root/"lesson.txt";path.write_text("same bytes",encoding="utf-8")
    repo=repository(tmp_path)
    try:
        first_files,_=inventory_paths([root]);first_materials=group_files(first_files,"file")
        first_sources=repo.resolve_source_identities(first_files)
        first_materials=repo.resolve_material_identities(first_materials,first_sources)
        original_material_id=first_materials[0].material_id
        original_identity=first_sources[first_files[0].source_id]

        moved=root/"renamed.txt";path.rename(moved)
        moved_files,_=inventory_paths([root]);moved_sources=repo.resolve_source_identities(moved_files)
        moved_materials=repo.resolve_material_identities(group_files(moved_files,"file"),moved_sources)
        assert moved_sources[moved_files[0].source_id]==original_identity
        assert moved_materials[0].material_id==original_material_id

        moved.write_text("edited at same path",encoding="utf-8")
        edited_files,_=inventory_paths([root]);edited_sources=repo.resolve_source_identities(edited_files)
        edited_materials=repo.resolve_material_identities(group_files(edited_files,"file"),edited_sources)
        assert edited_sources[edited_files[0].source_id]==original_identity
        assert edited_materials[0].material_id==original_material_id
    finally:repo.close()


def test_duplicate_binaries_do_not_become_one_logical_material(tmp_path):
    root=tmp_path/"dupes";root.mkdir()
    (root/"a.txt").write_text("identical",encoding="utf-8")
    (root/"b.txt").write_text("identical",encoding="utf-8")
    repo=repository(tmp_path)
    try:
        files,_=inventory_paths([root]);source_ids=repo.resolve_source_identities(files)
        materials=repo.resolve_material_identities(group_files(files,"file"),source_ids)
        assert len(set(source_ids.values()))==2
        assert len({item.material_id for item in materials})==2
    finally:repo.close()


def test_schema_version_is_created_and_unknown_version_fails_closed(tmp_path):
    repo=repository(tmp_path)
    try:
        with Session(repo.engine) as session:
            version=session.get(SchemaVersionRow,"eduagent")
        assert version.version==1
        with Session(repo.engine) as session,session.begin():
            row=session.get(SchemaVersionRow,"eduagent");row.version=2
        with pytest.raises(RuntimeError,match="incompatible schema"):
            repo.initialize()
    finally:repo.close()


def test_invalid_dsn_diagnostic_never_echoes_secret():
    secret="not-a-valid-dsn-password"
    with pytest.raises(ValueError) as error:
        PostgresRepository(secret)
    assert secret not in str(error.value)
    assert "was not logged" in str(error.value)


def test_nested_database_exception_redacts_url_encoded_password():
    dsn="postgresql+psycopg://user:p%40ss%3Aword@localhost:5432/eduagent_test"
    try:
        try:raise RuntimeError("connection rejected p@ss:word")
        except RuntimeError as nested:raise ValueError("database operation failed") from nested
    except ValueError as exc:
        message=safe_database_error(exc,dsn)
    assert "p@ss:word" not in message
    assert dsn not in message
    assert "RuntimeError" in message and "ValueError" in message


def test_advisory_lock_uncertain_release_discards_connection_instead_of_pooling():
    connection=Mock()
    connection.scalar.side_effect=RuntimeError("unlock transport failure")
    lock=_PostgresAdvisoryLock(connection,(1,2))
    with pytest.raises(RuntimeError,match="unlock transport failure"):
        lock.release()
    connection.invalidate.assert_called_once()
    connection.close.assert_called_once()
    assert lock.released is True


def test_partial_analysis_is_persisted_but_not_treated_as_complete_cache_hit(tmp_path):
    repo=repository(tmp_path)
    try:
        run_id=repo.start_run()
        result=make_analysis(status="partial")
        store(repo,result,"b"*64,run_id)
        assert repo.current_record("logical-a") is not None
        assert not repo.has_current("logical-a",content_digest="b"*64,
            pipeline_digest="pipeline-1",policy_digest=None)
    finally:repo.close()


def test_source_resolution_claims_canonical_uri_before_duplicate_digest(tmp_path):
    root=tmp_path/"inputs";root.mkdir()
    original=root/"z.txt";original.write_text("same bytes",encoding="utf-8")
    repo=repository(tmp_path)
    try:
        old,_=inventory_paths([root]);old_map=repo.resolve_source_identities(old)
        original_identity=old_map[old[0].source_id]
        original_uri=old[0].uri
        (root/"a.txt").write_text("same bytes",encoding="utf-8")
        files,_=inventory_paths([root])
        for ordered in (files,list(reversed(files))):
            mapped=repo.resolve_source_identities(ordered)
            by_uri={item.uri:mapped[item.source_id] for item in ordered}
            assert by_uri[original_uri]==original_identity
            assert by_uri[(root/"a.txt").resolve().as_uri()]!=original_identity
    finally:repo.close()


def test_ambiguous_digest_move_gets_new_identity_and_partial_scan_preserves_old(tmp_path):
    root=tmp_path/"inputs";root.mkdir()
    (root/"one.txt").write_text("dup",encoding="utf-8")
    (root/"two.txt").write_text("dup",encoding="utf-8")
    repo=repository(tmp_path)
    try:
        files,_=inventory_paths([root]);initial=repo.resolve_source_identities(files)
        original_ids=set(initial.values())
        (root/"one.txt").unlink();(root/"two.txt").unlink()
        (root/"new.txt").write_text("dup",encoding="utf-8")
        new_files,_=inventory_paths([root]);moved=repo.resolve_source_identities(new_files)
        assert moved[new_files[0].source_id] not in original_ids
        with Session(repo.engine) as session:
            before={row.source_identity_id:row.active for row in session.scalars(select(SourceIdentityRow)).all()}
        preserved=repo.resolve_source_identities([],complete_scan=False)
        assert preserved=={}
        with Session(repo.engine) as session:
            after={row.source_identity_id:row.active for row in session.scalars(select(SourceIdentityRow)).all()}
        assert after==before
    finally:repo.close()


def test_partial_group_scan_does_not_replace_complete_material_membership(tmp_path):
    root=tmp_path/"folder";root.mkdir()
    (root/"one.txt").write_text("one",encoding="utf-8")
    (root/"two.txt").write_text("two",encoding="utf-8")
    repo=repository(tmp_path)
    try:
        complete,_=inventory_paths([root]);source_map=repo.resolve_source_identities(complete)
        material=repo.resolve_material_identities(group_files(complete,"folder"),source_map)[0]
        original=repo.get_material_identity_rows()
        (root/"one.txt").unlink()
        partial,_=inventory_paths([root]);partial_sources=repo.resolve_source_identities(partial,complete_scan=False)
        resolved=repo.resolve_material_identities(group_files(partial,"folder"),partial_sources,
            complete_scan=False)[0]
        stored=next(item for item in repo.get_material_identity_rows() if item["material_id"]==material.material_id)
        assert resolved.material_id==material.material_id
        assert stored["source_identity_ids"]==next(item["source_identity_ids"] for item in original
            if item["material_id"]==material.material_id)
    finally:repo.close()


def test_generated_material_is_not_deactivated_by_filesystem_inventory(tmp_path):
    repo=repository(tmp_path)
    try:
        run_id=repo.start_run();generated=make_analysis("generated-1",generated=True)
        store(repo,generated,"e"*64,run_id)
        assert repo.set_active_materials([])==0
        with Session(repo.engine) as session:
            state=session.get(MaterialProcessingRow,"generated-1")
        assert state.active is True
    finally:repo.close()


def test_schema_status_and_snapshot_round_trip_is_idempotent(tmp_path):
    left=repository(tmp_path);right=PostgresRepository(f"sqlite:///{(tmp_path/'other.sqlite').as_posix()}")
    right.initialize()
    try:
        assert left.schema_state()["state"]=="compatible"
        run_id=left.start_run();result=make_analysis()
        store(left,result,"f"*64,run_id)
        snapshot=left.export_snapshot()
        assert snapshot["format"]=="eduagent-postgres-snapshot"
        first=right.import_snapshot(snapshot);second=right.import_snapshot(snapshot)
        assert first==second
        assert right.current_record("logical-a")["content"]=="first version"
        assert right.table_counts()["materials"]==1
        def canonical_tables(value):
            return {table:sorted(json.dumps(row,ensure_ascii=False,sort_keys=True,default=str)
                for row in rows) for table,rows in value["tables"].items()}
        assert canonical_tables(left.export_snapshot())==canonical_tables(right.export_snapshot())
        before_invalid=right.export_snapshot()
        incompatible=dict(snapshot);incompatible["schema_version"]=-1
        with pytest.raises(ValueError):
            right.import_snapshot(incompatible)
        assert canonical_tables(before_invalid)==canonical_tables(right.export_snapshot())
    finally:left.close();right.close()
