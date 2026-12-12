from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from eduagent.analysis import AnalysisMetadata, AnalyticalRecord, MaterialAnalysisResult
from eduagent.config import EduAgentConfig
from eduagent.inventory import inventory_paths
from eduagent.storage.postgres import (MaterialProcessingRow, MaterialSourceRow, MaterialVersionRow,
    PostgresRepository)
from eduagent.storage.sync import sync_sources
from eduagent.storage.sync import effective_requirements_path
from sqlalchemy import select
from sqlalchemy.orm import Session


def test_effective_requirements_path_override_is_consistent_for_relative_and_absolute(tmp_path,monkeypatch):
    config_path=tmp_path/"configs"/"local.yaml";config_path.parent.mkdir()
    yaml_doc=config_path.parent/"methodology.pdf";yaml_doc.write_bytes(b"policy")
    cli_doc=tmp_path/"override.pdf";cli_doc.write_bytes(b"override")
    source_root=tmp_path/"materials";source_root.mkdir()
    (source_root/"lesson.txt").write_text("lesson",encoding="utf-8")
    yaml_inside=source_root/"requirements.pdf";yaml_inside.write_bytes(b"yaml policy")
    override_inside=source_root/"override.pdf";override_inside.write_bytes(b"cli policy")
    config=EduAgentConfig.model_validate({"moderation":{"requirements_path":"methodology.pdf"}})
    assert effective_requirements_path(config,config_path)==yaml_doc.resolve()
    assert effective_requirements_path(config,config_path,cli_doc)==cli_doc.resolve()
    config.moderation.requirements_path=Path("..")/"materials"/"requirements.pdf"
    selected=effective_requirements_path(config,config_path)
    files,_=inventory_paths([source_root],exclude_paths=[selected])
    assert {item.filename for item in files}=={"lesson.txt","override.pdf"}
    monkeypatch.chdir(tmp_path)
    cli_selected=effective_requirements_path(config,config_path,Path("materials/override.pdf"))
    files,_=inventory_paths([source_root],exclude_paths=[cli_selected])
    assert {item.filename for item in files}=={"lesson.txt","requirements.pdf"}


class FakeEnriched:
    def __init__(self, material_id: str, source_ids: list[str]):
        self.material_id=material_id
        self.source_ids=source_ids
        self.processing_status="success"
        self.artifact_coverage={"text_status":"complete"}

    def model_dump(self, mode="python"):
        return {"material_id":self.material_id,"source_ids":self.source_ids,
            "processing_status":self.processing_status,"artifact_coverage":self.artifact_coverage}


def test_sync_rechecks_sources_skips_unchanged_inference_and_versions_edits(tmp_path,monkeypatch):
    import eduagent.storage.sync as sync_module

    source_root=tmp_path/"inputs";source_root.mkdir()
    source_file=source_root/"lesson.txt"
    source_file.write_text("Первый текст учебного материала с достаточным количеством символов.",encoding="utf-8")
    monkeypatch.setenv("EDUAGENT_STORAGE_DSN",f"sqlite:///{(tmp_path/'sync.sqlite').as_posix()}")
    config=EduAgentConfig.model_validate({
        "app":{"results_dir":str(tmp_path/"results"),"cache_dir":str(tmp_path/"cache"),
            "parallelism":1,"timeout_seconds":30},
        "source":{"locations":[str(source_root)],"grouping_mode":"file"},
        "storage":{"enabled":True,"dsn_env":"EDUAGENT_STORAGE_DSN","schema":"eduagent",
            "connect_timeout_seconds":5},
        "ai":{"provider":"ollama","mode":"local","base_url":"http://127.0.0.1:11434",
            "models":{"default":"qwen3.5:4b"},"model_roles":{"text_analysis":"qwen3.5:4b"},
            "cloud_enabled":False,"allow_fallback":False,"think":False},
    })

    counters={"enrich":0,"analysis":0}

    class FakeEnrichment:
        def __init__(self,_config):pass
        def enrich(self,envelope,**_kwargs):
            counters["enrich"]+=1
            return FakeEnriched(envelope.material_id,envelope.source_ids)

    class FakeAnalyst:
        def __init__(self,_config):pass
        def _model_digest(self):return "fixture-model-digest-v1"
        def load_resumable(self,*_args):return None
        def analyze(self,enriched,**_kwargs):
            counters["analysis"]+=1
            now=datetime.now(timezone.utc)
            record=AnalyticalRecord(id=enriched.material_id,subject="Математика",topic="Материал",
                content="Содержимое получено тестовой границей аналитического агента.",
                annotation="Проверочная аннотация материала, сформированная тестовой границей.",
                lesson_type="theory",moderation_status="pending")
            metadata=AnalysisMetadata(material_id=enriched.material_id,source_ids=enriched.source_ids,
                input_digest="a"*64,model="qwen3.5:4b",status="success",started_at=now,
                finished_at=now,duration_seconds=0,metrics={"model_calls_current":1},
                completeness={"status":"complete"})
            return MaterialAnalysisResult(record=record,metadata=metadata)

    monkeypatch.setattr(sync_module,"MultimodalEnrichmentEngine",FakeEnrichment)
    monkeypatch.setattr(sync_module,"MaterialAnalysisAgent",FakeAnalyst)
    monkeypatch.setattr(sync_module,"write_result",lambda *_args,**_kwargs:tmp_path/"analysis.json")
    config_path=tmp_path/"config.yaml";config_path.write_text("{}",encoding="utf-8")
    # Sync is intentionally DML-only; tests explicitly provision the empty SQLite schema.
    provisioned=PostgresRepository.from_env(config.storage)
    try:provisioned.initialize()
    finally:provisioned.close()

    first=sync_sources(config,config_path=config_path)
    assert first["status"]=="success" and first["new_materials"]==1
    assert counters=={"enrich":1,"analysis":1}
    repo=PostgresRepository.from_env(config.storage)
    try:
        with Session(repo.engine) as session:
            rows=session.scalars(select(MaterialVersionRow)).all()
            logical_id=rows[0].material_id
    finally:repo.close()

    second=sync_sources(config,config_path=config_path)
    assert second["status"]=="success" and second["files_seen"]==1
    assert second["unchanged_materials"]==1 and second["skipped_materials"]==1
    assert counters=={"enrich":1,"analysis":1}

    config.source.locations=[str(tmp_path/"temporarily-unavailable")]
    incomplete_scan=sync_sources(config,config_path=config_path)
    assert incomplete_scan["status"]=="partial"
    assert incomplete_scan["deletion_detection_complete"] is False
    assert incomplete_scan["removed_materials"]==0
    repo=PostgresRepository.from_env(config.storage)
    try:
        with Session(repo.engine) as session:
            state=session.get(MaterialProcessingRow,logical_id)
        assert state.active is True
    finally:repo.close()

    config.source.locations=[str(source_root)]
    recovered=sync_sources(config,config_path=config_path)
    assert recovered["unchanged_materials"]==1 and recovered["skipped_materials"]==1
    assert counters=={"enrich":1,"analysis":1}

    source_file.write_text("Изменённый текст материала: добавлено новое содержимое для версии два.",encoding="utf-8")
    third=sync_sources(config,config_path=config_path)
    assert third["status"]=="success" and third["changed_materials"]==1
    assert counters=={"enrich":2,"analysis":2}
    repo=PostgresRepository.from_env(config.storage)
    try:
        with Session(repo.engine) as session:
            versions=session.scalars(select(MaterialVersionRow).where(
                MaterialVersionRow.material_id==logical_id)).all()
        assert len(versions)==2
        assert sum(row.is_current for row in versions)==1
    finally:repo.close()


def test_partial_inventory_does_not_persist_truncated_group_membership(tmp_path,monkeypatch):
    import eduagent.storage.sync as sync_module
    from eduagent.multimodal_models import EnrichedMaterial

    root=tmp_path/"inputs";group=root/"Topic";group.mkdir(parents=True)
    (group/"lesson.txt").write_text("Урок содержит исходный полный текст и пример.",encoding="utf-8")
    (group/"worksheet.txt").write_text("Рабочий лист содержит второй обязательный фрагмент.",encoding="utf-8")
    dsn=f"sqlite:///{(tmp_path/'partial.sqlite').as_posix()}"
    monkeypatch.setenv("EDUAGENT_STORAGE_DSN",dsn)
    config=EduAgentConfig.model_validate({
        "app":{"results_dir":str(tmp_path/"results"),"cache_dir":str(tmp_path/"cache"),
            "parallelism":1,"timeout_seconds":30},
        "source":{"locations":[str(root)],"grouping_mode":"folder"},
        "storage":{"enabled":True,"dsn_env":"EDUAGENT_STORAGE_DSN","schema":"eduagent",
            "connect_timeout_seconds":5},
        "ai":{"provider":"ollama","mode":"local","base_url":"http://127.0.0.1:11434",
            "models":{"default":"qwen3.5:4b"},"cloud_enabled":False,"allow_fallback":False},
        "moderation":{"enabled":False},
    })
    counters={"enrich":0,"analysis":0}

    class FakeEnrichment:
        def __init__(self,_config):pass
        def enrich(self,envelope,**_kwargs):
            counters["enrich"]+=1
            return EnrichedMaterial(material_id=envelope.material_id,title=envelope.title,
                source_ids=envelope.source_ids,original_envelope=envelope.model_dump(mode="json"),
                original_text=envelope.text,processing_status="success",
                artifact_coverage={"text_status":"complete"})

    class FakeAnalyst:
        def __init__(self,_config):pass
        def _model_digest(self):return "fixture-model-digest-v1"
        def load_resumable(self,*_args):return None
        def analyze(self,enriched,**_kwargs):
            counters["analysis"]+=1
            now=datetime.now(timezone.utc)
            record=AnalyticalRecord(id=enriched.material_id,subject="Проверочная дисциплина",
                topic="Полный групповой материал",content=enriched.original_text,
                annotation="Тестовая аннотация, отражающая фактически извлечённый материал.",
                lesson_type="theory",moderation_status="pending")
            metadata=AnalysisMetadata(material_id=enriched.material_id,source_ids=enriched.source_ids,
                input_digest=__import__("hashlib").sha256(enriched.original_text.encode()).hexdigest(),
                model="acceptance-test-double",status="success",started_at=now,finished_at=now,
                duration_seconds=0,metrics={"model_calls_current":1},completeness={"status":"complete"})
            return MaterialAnalysisResult(record=record,metadata=metadata)

    monkeypatch.setattr(sync_module,"MultimodalEnrichmentEngine",FakeEnrichment)
    monkeypatch.setattr(sync_module,"MaterialAnalysisAgent",FakeAnalyst)
    monkeypatch.setattr(sync_module,"write_result",lambda *_args,**_kwargs:tmp_path/"analysis.json")
    config_path=tmp_path/"config.yaml";config_path.write_text("{}",encoding="utf-8")
    provisioned=PostgresRepository.from_env(config.storage)
    try:provisioned.initialize()
    finally:provisioned.close()

    initial=sync_sources(config,config_path=config_path)
    assert initial["status"]=="success" and initial["new_materials"]==1
    assert counters=={"enrich":1,"analysis":1}
    repo=PostgresRepository.from_env(config.storage)
    try:
        with Session(repo.engine) as session:
            version=session.scalars(select(MaterialVersionRow)).one()
            material_id=version.material_id;content_digest=version.content_digest
            initial_sources=session.scalars(select(MaterialSourceRow).where(
                MaterialSourceRow.material_id==material_id,MaterialSourceRow.active.is_(True))).all()
            assert len(initial_sources)==2
            source_ids={row.source_id for row in initial_sources}
    finally:repo.close()

    missing=tmp_path/"unavailable-root"
    config.source.locations=[str(root),str(missing)]
    incomplete=sync_sources(config,config_path=config_path)
    assert incomplete["status"]=="partial"
    assert incomplete["deletion_detection_complete"] is False
    assert incomplete["removed_materials"]==0
    assert counters=={"enrich":1,"analysis":1}
    repo=PostgresRepository.from_env(config.storage)
    try:
        with Session(repo.engine) as session:
            versions=session.scalars(select(MaterialVersionRow).where(
                MaterialVersionRow.material_id==material_id)).all()
            active_sources=session.scalars(select(MaterialSourceRow).where(
                MaterialSourceRow.material_id==material_id,MaterialSourceRow.active.is_(True))).all()
            state=session.get(MaterialProcessingRow,material_id)
        assert len(versions)==1 and versions[0].content_digest==content_digest
        assert {row.source_id for row in active_sources}==source_ids
        assert state.active is True and state.current_content_digest==content_digest
    finally:repo.close()


def test_processing_fingerprints_are_stage_specific_and_content_addressed(monkeypatch):
    import eduagent.storage.sync as sync_module
    from eduagent.analysis import AnalysisPayload
    config=EduAgentConfig.model_validate({"ai":{"provider":"ollama","mode":"local",
        "base_url":"http://127.0.0.1:11434","models":{"default":"qwen3.5:4b"},
        "cloud_enabled":False,"allow_fallback":False}})
    monkeypatch.setattr(sync_module,"_prompt_sha",lambda *parts:"a"*64)
    first=sync_module._processing_fingerprints(config,model_digests={"analysis":"digest-a",
        "moderation":"digest-m","vision":"not-used","asr":"not-used","ocr":"not-used"})
    # A moderation prompt change affects only moderation; it cannot force extraction/enrichment/analysis.
    monkeypatch.setattr(sync_module,"_prompt_sha",lambda *parts:"b"*64 if parts[:2]==("v2","moderation") else "a"*64)
    moderation_prompt=sync_module._processing_fingerprints(config,model_digests={"analysis":"digest-a",
        "moderation":"digest-m","vision":"not-used","asr":"not-used","ocr":"not-used"})
    assert moderation_prompt["pipeline"]==first["pipeline"]
    assert moderation_prompt["moderation"]!=first["moderation"]
    # Changing the model's actual digest, despite an unchanged model name, invalidates analysis.
    model_changed=sync_module._processing_fingerprints(config,model_digests={"analysis":"digest-b",
        "moderation":"digest-m","vision":"not-used","asr":"not-used","ocr":"not-used"})
    assert model_changed["pipeline"]!=first["pipeline"]
    # A schema change is also part of the analysis identity; README or test files are not read here.
    monkeypatch.setattr(AnalysisPayload,"model_json_schema",classmethod(lambda cls,*a,**k:{"type":"object","properties":{"schema_test":{"type":"string"}}}))
    schema_changed=sync_module._processing_fingerprints(config,model_digests={"analysis":"digest-a",
        "moderation":"digest-m","vision":"not-used","asr":"not-used","ocr":"not-used"})
    assert schema_changed["pipeline"]!=first["pipeline"]
