"""Incremental end-to-end synchronization from configured sources to PostgreSQL."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..ai_envelope import build_envelopes
from ..analysis import MaterialAnalysisAgent, MaterialAnalysisResult, write_result
from ..config import EduAgentConfig
from ..enrichment import MultimodalEnrichmentEngine
from ..extractors.service import ExtractionService
from ..grouping import group_files
from ..inventory import inventory_paths, load_previous_manifest, write_manifest, sha256_file
from ..moderation import MethodologicalModerationAgent, moderation_policy_digest, save_moderation_result
from ..multimodal_models import EnrichedMaterial
from ..models import LearningMaterial
from ..prompts import prompt_path
from .postgres import PostgresRepository, safe_database_error


def _digest(value: Any) -> str:
    raw=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,temp_name=tempfile.mkstemp(prefix=f".{path.name}.",suffix=".tmp",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8",newline="\n") as stream:
            json.dump(payload,stream,ensure_ascii=False,indent=2,default=str)
            stream.flush();os.fsync(stream.fileno())
        os.replace(temp_name,path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


def _prompt_sha(*parts: str) -> str:
    return hashlib.sha256(prompt_path(*parts).read_bytes()).hexdigest()


def _processing_fingerprints(config: EduAgentConfig, *, model_digests: dict[str, str | None] | None = None,
                             unverified_nonce: str | None = None) -> dict[str, str]:
    """Stage-specific identities: docs/tests are excluded, prompt bytes and schemas are included."""
    from ..analysis import (ANALYSIS_SCHEMA_VERSION, ANALYZER_VERSION, RULES_VERSION, AnalysisPayload)
    from ..enrichment import EducationalImageAnalysis, VISION_PROMPT_VERSION, VISION_SCHEMA_VERSION
    from ..extractors.recursive import RECURSIVE_EXTRACTION_VERSION
    from ..extractors.registry import ExtractorRegistry
    from ..grouping import GROUPING_VERSION
    from ..moderation import (CriterionExtractionBatch, CriterionEvaluationBatch, MODERATION_ANALYZER_VERSION,
        MODERATION_SCHEMA_VERSION, POLICY_SCHEMA_VERSION)

    digests = model_digests or {}
    extraction = {
        "grouping_mode":config.source.grouping_mode,
        "grouping_depth":config.extraction.grouping_depth,
        "filename_pattern":config.extraction.filename_pattern,
        "extraction":config.extraction.model_dump(mode="json"),
        "extractor_versions":{handler.name:handler.version for handler in ExtractorRegistry().handlers}
            |{"recursive":RECURSIVE_EXTRACTION_VERSION,"result_schema":3,"grouping":GROUPING_VERSION},
    }
    enrichment = {
        "settings":config.multimodal.model_dump(mode="json"),
        "ocr_algorithm":"eduagent-tesseract-adapter-v1",
        "ocr_engine_digest":digests.get("ocr"),
        "asr_algorithm":"eduagent-faster-whisper-adapter-v1",
        "asr_model_digest":digests.get("asr"),
        "vision_prompt_version":VISION_PROMPT_VERSION,
        "vision_prompt_sha256":_prompt_sha("v2", "educational_vision.txt"),
        "vision_schema_version":VISION_SCHEMA_VERSION,
        "vision_schema":EducationalImageAnalysis.model_json_schema(),
        "vision_model":config.multimodal.vision.model or config.ai.model_roles.get("image_analysis")
            or config.ai.models.get("vision") or config.ai.models.get("default"),
        "vision_model_digest":digests.get("vision"),
        "ai_parameters":{"num_ctx":config.ai.num_ctx,"num_predict":config.ai.num_predict,
            "temperature":config.ai.temperature,"think":config.ai.think,
            "max_input_chars":config.ai.max_input_chars},
    }
    analysis = {
        "enabled":config.analysis.enabled,"model":config.analysis.model or config.ai.model_roles.get("text_analysis")
            or config.ai.models.get("default"),
        "model_digest":digests.get("analysis"),
        "analyzer_version":ANALYZER_VERSION,"rules_version":RULES_VERSION,
        "schema_version":ANALYSIS_SCHEMA_VERSION,"schema":AnalysisPayload.model_json_schema(),
        "prompt_files":{name:_prompt_sha("v4", "material_analysis", name) for name in
            ("system.txt","short.txt","long_chunk.txt","examples.txt","aggregate.txt")},
        "settings":{"max_chunks":config.analysis.max_chunks,"chunk_chars":config.analysis.chunk_chars,
            "max_aggregate_chars":config.analysis.max_aggregate_chars,
            "reserve_context_tokens":config.analysis.reserve_context_tokens,
            "minimum_content_chars":config.analysis.minimum_content_chars,"num_predict":config.analysis.num_predict,
            "lesson_types":config.analysis.lesson_types},
        "ai_parameters":{"provider":config.ai.provider,"mode":config.ai.mode,
            "num_ctx":config.ai.num_ctx,"num_predict":config.ai.num_predict,
            "temperature":config.ai.temperature,"think":config.ai.think,
            "max_input_chars":config.ai.max_input_chars,"timeout_seconds":config.ai.timeout_seconds,
            "max_retries":config.ai.max_retries},
    }
    moderation = {
        "enabled":config.moderation.enabled,
        "model":config.moderation.model or config.ai.model_roles.get("methodological_moderation")
            or config.ai.models.get("default"),
        "model_digest":digests.get("moderation"),
        "analyzer_version":MODERATION_ANALYZER_VERSION,
        "policy_schema_version":POLICY_SCHEMA_VERSION,"policy_schema":CriterionExtractionBatch.model_json_schema(),
        "result_schema_version":MODERATION_SCHEMA_VERSION,"result_schema":CriterionEvaluationBatch.model_json_schema(),
        "policy_prompts":{name:_prompt_sha("v2","moderation",name) for name in
            ("system.txt","extract_policy.txt","evaluate_policy.txt")},
        "settings":{"max_chunks":config.moderation.max_chunks,"chunk_chars":config.moderation.chunk_chars,
            "reserve_context_tokens":config.moderation.reserve_context_tokens,
            "max_policy_chunk_chars":config.moderation.max_policy_chunk_chars,
            "score_method":config.moderation.score_method,
            "unknown_criteria_policy":config.moderation.unknown_criteria_policy},
        "ai_parameters":{"num_ctx":config.ai.num_ctx,"num_predict":config.ai.num_predict,
            "temperature":config.ai.temperature,"think":config.ai.think,
            "max_input_chars":config.ai.max_input_chars,"timeout_seconds":config.ai.timeout_seconds,
            "max_retries":config.ai.max_retries},
    }
    if unverified_nonce is not None:
        # An absent digest cannot prove that the local weights are unchanged.
        # Make this run's derived AI identity uncacheable instead of asserting a hit.
        analysis["unverified_model_nonce"] = unverified_nonce
        if config.moderation.enabled:
            moderation["unverified_model_nonce"] = unverified_nonce
        if config.multimodal.vision.enabled:
            enrichment["unverified_model_nonce"] = unverified_nonce
    return {"extraction":_digest(extraction),"enrichment":_digest(enrichment),
        "analysis":_digest(analysis),"moderation":_digest(moderation),
        "pipeline":_digest({"extraction":_digest(extraction),"enrichment":_digest(enrichment),
                            "analysis":_digest(analysis)})}


def _pipeline_digest(config: EduAgentConfig, *, model_digests: dict[str, str | None] | None = None,
                     unverified_nonce: str | None = None) -> str:
    """Core extraction/enrichment/analysis identity; moderation is tracked independently."""
    return _processing_fingerprints(config,model_digests=model_digests,
        unverified_nonce=unverified_nonce)["pipeline"]


def _content_digest(material: LearningMaterial, sources_by_id: dict[str, Any], stable_sources: dict[str,str]) -> str:
    fingerprints=sorted((stable_sources[item],sources_by_id[item].sha256) for item in material.source_file_ids)
    return _digest({"grouping_mode":material.grouping_mode,"sources":fingerprints})


def _source_snapshot_error(sources: list[Any]) -> str | None:
    """Verify that inference is still bound to the exact bytes observed by inventory."""
    for source in sources:
        path=source.local_path
        if path is None:
            return f"source_snapshot_unverifiable:{source.source_id}:no_local_snapshot_path"
        try:
            if not path.is_file():return f"source_snapshot_missing:{source.source_id}"
            stat=path.stat()
            if stat.st_size!=source.size_bytes:return f"source_snapshot_size_changed:{source.source_id}"
            if sha256_file(path)!=source.sha256:return f"source_snapshot_digest_changed:{source.source_id}"
        except OSError as exc:
            return f"source_snapshot_read_failed:{source.source_id}:{type(exc).__name__}"
    return None


def effective_requirements_path(config: EduAgentConfig, config_path: Path,
                                override: Path | None = None) -> Path | None:
    """Resolve the same methodology path for inventory exclusion and policy loading."""
    selected=override if override is not None else config.moderation.requirements_path
    if selected is None:
        return None
    path=Path(selected)
    return path.resolve() if path.is_absolute() else (Path.cwd()/path).resolve() if override is not None else (config_path.parent/path).resolve()


def _write_material_outputs(base: Path, materials: list[LearningMaterial], extraction: dict[str,Any], files, errors,
                            manifest_path: Path) -> None:
    _atomic_json(base/"materials.json",[item.model_dump(mode="json") for item in materials])
    _atomic_json(base/"extraction.json",extraction)
    write_manifest(files,errors,manifest_path)


def sync_sources(config: EduAgentConfig, *, config_path: Path,
                 requirements_path: Path | None = None, budget_seconds: int | None = None,
                 force: bool = False) -> dict[str,Any]:
    """Re-inventory, reuse caches, process only stale materials and checkpoint each record."""
    if not config.storage.enabled:
        raise ValueError("PostgreSQL storage is disabled in this configuration")
    repository=PostgresRepository.from_env(config.storage)
    try:
        repository.require_initialized()
        sync_lock=repository.acquire_sync_lock()
    except Exception:
        repository.close();raise
    base=config.app.results_dir
    run_budget=min(budget_seconds or config.ai.overall_budget_seconds,config.ai.overall_budget_seconds)
    started_wall=datetime.now(timezone.utc);deadline_mono=time.monotonic()+run_budget
    deadline_wall=started_wall+timedelta(seconds=run_budget)
    try:
        run_id=repository.start_run(deadline_at=deadline_wall)
    except BaseException:
        sync_lock.release();repository.close();raise
    errors:list[dict[str,Any]]=[]
    dsn=os.environ.get(config.storage.dsn_env,"")
    summary:dict[str,Any]={"run_id":run_id,"started_at":started_wall.isoformat(),
        "deadline_at":deadline_wall.isoformat(),"files_seen":0,"new_materials":0,
        "changed_materials":0,"unchanged_materials":0,"removed_materials":0,"policy_changed_materials":0,
        "processed_materials":0,"skipped_materials":0,"success":0,"partial":0,"failed":0,
        "insufficient_content":0,
        "deletion_detection_complete":False,
        "decisions":{"pending":0,"approved":0,"rejected":0,"needs_review":0},
        "extract_cache_hits":0,"extract_cache_misses":0,"analysis_model_calls":0,
        "moderation_model_calls":0,"elapsed_seconds":0.0,"budget_exhausted":False,
        # Keep the error list present throughout the run. Cancellation can occur
        # before the normal-completion path assigns summary["errors"].
        "errors":errors}
    try:
        roots=[Path(value) if Path(value).is_absolute() else (config_path.parent/Path(value)).resolve()
            for value in config.source.locations]
        previous_path=base/config.source.manifest_name
        previous=load_previous_manifest(previous_path)
        selected_requirements=effective_requirements_path(config,config_path,requirements_path)
        excluded=[selected_requirements] if selected_requirements else []
        files,scan_errors=inventory_paths(roots,previous,exclude_paths=excluded)
        summary["files_seen"]=len(files)
        errors.extend({"stage":"inventory",**item} for item in scan_errors)
        write_manifest(files,scan_errors,previous_path)

        extraction_service=ExtractionService(config.app.cache_dir,base/"extracted",
            cache_enabled=config.app.cache_enabled,parallelism=config.app.parallelism,
            options=config.extraction.model_dump()|{"timeout_seconds":config.app.timeout_seconds,
                "recursive_extraction":True})
        extraction=extraction_service.run(roots,force=force,exclude_paths=excluded)
        summary["extract_cache_hits"]=sum(item.get("cache_status")=="hit" or item.get("status")=="cached"
            for item in extraction.get("results",[]))
        summary["extract_cache_misses"]=sum(item.get("cache_status")=="miss" for item in extraction.get("results",[]))
        errors.extend({"stage":"extract",**item} for item in extraction.get("errors",[]))
        by_source={item.source_id:item for item in files}
        if config.source.grouping_mode=="manifest" and config.source.grouping_manifest_path is None:
            raise ValueError("source.grouping_mode=manifest requires source.grouping_manifest_path")
        materials=group_files(files,config.source.grouping_mode,depth=config.extraction.grouping_depth,
            pattern=config.extraction.filename_pattern,manifest=config.source.grouping_manifest_path)
        if scan_errors:
            # A partial inventory cannot prove complete group membership. Do not
            # resolve identities, mark rows inactive, or persist a digest built
            # from only the visible subset of a grouped material. Keep the
            # diagnostics and resume on the next complete scan.
            summary["deletion_detection_complete"]=False
            try:
                # The policy is an independent source: establish its current
                # version even when a separate material root is inaccessible.
                if config.moderation.enabled and selected_requirements is not None:
                    if not selected_requirements.is_file():
                        raise FileNotFoundError(f"Methodology requirements file does not exist: {selected_requirements}")
                    partial_policy_report=MethodologicalModerationAgent(config).extract_policy(
                        selected_requirements,force=force,deadline=deadline_mono)
                    repository.store_policy(partial_policy_report.policy,
                        policy_digest=moderation_policy_digest(partial_policy_report.policy),run_id=run_id)
                else:
                    repository.activate_policy(policy_digest=None,run_id=run_id)
            except Exception as exc:
                repository.invalidate_moderation(reason="active methodology policy could not be established during partial inventory",
                    run_id=run_id)
                errors.append({"stage":"policy","error":f"{type(exc).__name__}: {exc}"})
            summary["unverifiable_materials"]=repository.invalidate_observed_source_drift(
                files,scan_errors,run_id=run_id)
            _write_material_outputs(base,materials,extraction,files,scan_errors,previous_path)
            summary["errors"]=errors
            summary["elapsed_seconds"]=time.monotonic()-(deadline_mono-run_budget)
            summary["status"]="partial"
            repository.finish_run(run_id,"partial",summary,errors)
            report_path=base/"sync_runs"/f"{run_id}.json"
            _atomic_json(report_path,summary|{"status":"partial","report_path":str(report_path)})
            return summary|{"status":"partial","report_path":str(report_path)}
        scan_complete=not bool(scan_errors)
        source_identities=repository.resolve_source_identities(files,complete_scan=scan_complete)
        materials=repository.resolve_material_identities(materials,source_identities,complete_scan=scan_complete)
        # A partial scan must never turn inaccessible inputs into deletions.
        summary["deletion_detection_complete"]=not bool(scan_errors)
        removed=repository.set_active_materials([item.material_id for item in materials]) if not scan_errors else 0
        summary["removed_materials"]=removed
        _write_material_outputs(base,materials,extraction,files,scan_errors,previous_path)
        envelopes=build_envelopes(base/"materials.json",base/"extraction.json",previous_path)
        envelope_by_id={item.material_id:item for item in envelopes}
        policy=None;policy_agent=None;policy_report=None;policy_digest=None
        if config.moderation.enabled and selected_requirements is not None:
            try:
                if not selected_requirements.is_file():
                    raise FileNotFoundError(f"Methodology requirements file does not exist: {selected_requirements}")
                policy_agent=MethodologicalModerationAgent(config)
                policy_report=policy_agent.extract_policy(selected_requirements,force=force,
                    deadline=deadline_mono)
                policy=policy_report.policy
                policy_digest=moderation_policy_digest(policy)
            except Exception:
                # The new active policy is unknown. Old approvals cannot be
                # represented as current while policy extraction has failed.
                repository.invalidate_moderation(reason="active methodology policy could not be established",run_id=run_id)
                raise

        enriched_dir=base/"enriched_materials";analysis_dir=config.analysis.output_dir
        enriched_dir.mkdir(parents=True,exist_ok=True);analysis_dir.mkdir(parents=True,exist_ok=True)
        enrichment=MultimodalEnrichmentEngine(config)
        analyst=MaterialAnalysisAgent(config) if config.analysis.enabled else None
        if policy is not None:
            repository.store_policy(policy,policy_digest=policy_digest,run_id=run_id)
        else:
            repository.activate_policy(policy_digest=None,run_id=run_id)

        model_digests:dict[str,str|None]={}
        active_artifact_types={artifact.artifact_type for envelope in envelopes for artifact in envelope.artifacts}
        unverified_model=False
        if analyst is not None:
            try:model_digests["analysis"]=analyst._model_digest()
            except Exception:model_digests["analysis"]=None
            unverified_model |= not bool(model_digests["analysis"])
        else:
            model_digests["analysis"]="not-used"
        if policy_agent is not None:
            try:model_digests["moderation"]=policy_agent._model_digest()
            except Exception:model_digests["moderation"]=None
            unverified_model |= not bool(model_digests["moderation"])
        else:
            model_digests["moderation"]="not-used"
        if active_artifact_types & {"image","embedded_image","image_page","page_render","normalized_image","video_frame"}:
            try:
                provider=enrichment._provider()
                visual_model=(config.multimodal.vision.model or config.ai.model_roles.get("image_analysis")
                    or config.ai.models.get("vision") or config.ai.models.get("default"))
                model_digests["vision"]=provider.model_digest(visual_model)
            except Exception:model_digests["vision"]=None
            unverified_model |= not bool(model_digests["vision"])
        else:
            model_digests["vision"]="not-used"
        if config.multimodal.ocr.enabled and active_artifact_types & {
                "image","embedded_image","image_page","page_render","normalized_image","video_frame"}:
            try:
                probe=enrichment.ocr.probe()
                exe=probe.get("executable")
                language_hashes=enrichment.ocr._language_data_fingerprints(exe) if probe.get("available") and exe else None
                model_digests["ocr"]=_digest({"version":probe.get("version"),"languages":language_hashes}) if language_hashes else None
            except Exception:model_digests["ocr"]=None
            unverified_model |= not bool(model_digests["ocr"])
        else:
            model_digests["ocr"]="not-used"
        if config.multimodal.asr.enabled and active_artifact_types & {"audio","audio_segment"}:
            try:
                from ..asr import _model_fingerprint
                model_digests["asr"]=_model_fingerprint(config.multimodal.asr.model_path,
                    deadline_mono) if config.multimodal.asr.model_path else None
            except Exception:model_digests["asr"]=None
            unverified_model |= not bool(model_digests["asr"])
        else:
            model_digests["asr"]="not-used"
        stage_fingerprints=_processing_fingerprints(config,model_digests=model_digests,
            unverified_nonce=run_id if unverified_model else None)
        pipeline_digest=stage_fingerprints["pipeline"]

        # Invalidate every discovered stale result before starting any expensive
        # enrichment or inference. A deadline/interruption midway through the
        # processing loop must not leave later stale approvals selectable.
        plan_rows=[]
        for material in materials:
            source_rows=[by_source[sid] for sid in material.source_file_ids]
            content_digest=_content_digest(material,by_source,source_identities)
            plan_rows.append({"material_id":material.material_id,"content_digest":content_digest,
                "pipeline_digest":pipeline_digest,"policy_digest":policy_digest,
                "stage_fingerprints":stage_fingerprints})
        # A single transaction ensures a failure cannot leave only part of the
        # already-discovered stale set eligible for approved selection.
        states=repository.prepare_materials(plan_rows,run_id=run_id)
        plans={}
        for material,plan in zip(materials,plan_rows):
            state=states[material.material_id]
            source_rows=[by_source[sid] for sid in material.source_file_ids]
            content_digest=plan["content_digest"]
            plans[material.material_id]=(source_rows,content_digest,state)
            if state=="new":summary["new_materials"]+=1
            elif state=="changed":summary["changed_materials"]+=1
            elif state=="unchanged":summary["unchanged_materials"]+=1
            elif state in {"moderation_changed","policy_changed"}:summary["policy_changed_materials"]+=1

        for material in materials:
            if time.monotonic()>=deadline_mono:
                summary["budget_exhausted"]=True
                repository.add_stage(run_id=run_id,material_id=material.material_id,stage="pipeline",
                    input_digest="0"*64,status="pending",details={"reason":"overall deadline reached"})
                continue
            source_rows,content_digest,_current_state=plans[material.material_id]
            snapshot_error=_source_snapshot_error(source_rows)
            if snapshot_error:
                repository.mark_material_stale(material.material_id,run_id=run_id,reason=snapshot_error)
                errors.append({"stage":"source_snapshot","material_id":material.material_id,
                    "error":snapshot_error})
                summary["failed"]+=1
                continue
            if not force and _current_state in {"moderation_changed","policy_changed"}:
                # Reuse the already validated analysis and multimodal artifacts;
                # a moderation-only prompt/model/policy change must not invoke
                # OCR, ASR, Vision, extraction, or material analysis again.
                if policy_agent is None or policy is None:
                    repository.attach_sources(material.material_id,source_rows,source_identities)
                    summary["skipped_materials"]+=1
                    summary["decisions"]["needs_review"]+=1
                    continue
                try:
                    analysis_path=analysis_dir/f"{material.material_id}.json"
                    enriched_path=enrichment._record_path(enriched_dir,material.material_id)
                    if not analysis_path.is_file() or not enriched_path.is_file():
                        raise FileNotFoundError("cached analysis or enrichment result is missing")
                    analysis=MaterialAnalysisResult.model_validate_json(analysis_path.read_text(encoding="utf-8"))
                    enriched=EnrichedMaterial.model_validate_json(enriched_path.read_text(encoding="utf-8"))
                    if analysis.record.id!=material.material_id or enriched.material_id!=material.material_id:
                        raise ValueError("cached material identity mismatch")
                    repository.add_stage(run_id=run_id,material_id=material.material_id,stage="moderation",
                        input_digest=_digest({"content":content_digest,"policy":policy_digest,
                            "fingerprint":stage_fingerprints["moderation"]}),status="pending")
                    _,moderation=policy_agent.moderate(analysis,enriched,policy,force=force,deadline=deadline_mono)
                    snapshot_error=_source_snapshot_error(source_rows)
                    if snapshot_error:
                        repository.mark_material_stale(material.material_id,run_id=run_id,reason=snapshot_error)
                        errors.append({"stage":"source_snapshot","material_id":material.material_id,
                            "error":snapshot_error})
                        summary["failed"]+=1
                        continue
                    repository.store_moderation(moderation,content_digest=content_digest,
                        policy_digest=moderation.policy_digest,policy=policy)
                    repository.add_stage(run_id=run_id,material_id=material.material_id,stage="moderation",
                        input_digest=_digest({"content":content_digest,"policy":policy_digest,
                            "fingerprint":stage_fingerprints["moderation"]}),status=moderation.status,
                        output_digest=_digest(moderation.model_dump(mode="json")),
                        details={"decision":moderation.decision,"cache_status":moderation.cache_status,
                            "model_calls_current":moderation.usage.get("model_calls_current",0)})
                    repository.attach_sources(material.material_id,source_rows,source_identities)
                    summary["moderation_model_calls"]+=int(moderation.usage.get("model_calls_current",0))
                    summary["decisions"][moderation.decision]+=1
                    summary["processed_materials"]+=1
                    summary[analysis.metadata.status]+=1
                    continue
                except Exception as exc:
                    # Missing/corrupt resumable output must be visible and then
                    # fall through to full reconstruction; it is never a cache hit.
                    errors.append({"stage":"moderation_resume","material_id":material.material_id,
                        "error":f"{type(exc).__name__}: {exc}"})
            if not force and repository.has_current(material.material_id,content_digest=content_digest,
                    pipeline_digest=pipeline_digest,policy_digest=policy_digest,
                    stage_fingerprints=stage_fingerprints):
                # On a valid cache hit the analytical row exists; refresh source
                # aliases without holding a transaction during inference.
                repository.attach_sources(material.material_id,source_rows,source_identities)
                summary["skipped_materials"]+=1
                summary["decisions"][repository.current_record(material.material_id)["moderation_status"]]+=1
                continue
            try:
                envelope=envelope_by_id[material.material_id]
                remaining=max(1,int(deadline_mono-time.monotonic()))
                repository.add_stage(run_id=run_id,material_id=material.material_id,stage="enrich",
                    input_digest=content_digest,status="pending")
                enriched=enrichment.enrich(envelope,output_dir=enriched_dir,force=force,budget_seconds=remaining)
                _atomic_json(enriched_dir/f"{material.material_id}.json",enriched.model_dump(mode="json"))
                repository.add_stage(run_id=run_id,material_id=material.material_id,stage="enrich",
                    input_digest=content_digest,status=enriched.processing_status,
                    output_digest=_digest(enriched.model_dump(mode="json")),
                    details={"coverage":enriched.artifact_coverage,
                        "cache_hits":enriched.artifact_coverage.get("cache_hits",0),
                        "cache_misses":enriched.artifact_coverage.get("cache_misses",0)})
                if analyst is None:
                    errors.append({"stage":"analysis","material_id":material.material_id,
                        "error":"analysis is disabled"})
                    continue
                repository.add_stage(run_id=run_id,material_id=material.material_id,stage="analysis",
                    input_digest=content_digest,status="pending")
                analysis=analyst.load_resumable(enriched,analysis_dir) if not force else None
                if analysis is None:
                    analysis=analyst.analyze(enriched,force=force,deadline=deadline_mono)
                write_result(analysis,analysis_dir)
                repository.add_stage(run_id=run_id,material_id=material.material_id,stage="analysis",
                    input_digest=content_digest,status=analysis.metadata.status,
                    output_digest=_digest(analysis.record.model_dump(mode="json")),
                    details={"input_digest":analysis.metadata.input_digest,
                        "model_calls_current":analysis.metadata.metrics.get("model_calls_current",0),
                        "coverage":analysis.metadata.completeness})
                summary["analysis_model_calls"]+=int(analysis.metadata.metrics.get("model_calls_current",0))
                stage_states={"inventory":"success","extract":"success",
                    "enrich":enriched.processing_status,"analysis":analysis.metadata.status,
                    "moderation":"pending" if policy is not None else "skipped"}
                fingerprints=[{"source_id":source.source_id,"source_identity_id":source_identities[source.source_id],
                    "uri":source.uri,"sha256":source.sha256,"size_bytes":source.size_bytes}
                    for source in source_rows]
                snapshot_error=_source_snapshot_error(source_rows)
                if snapshot_error:
                    repository.mark_material_stale(material.material_id,run_id=run_id,reason=snapshot_error)
                    errors.append({"stage":"source_snapshot","material_id":material.material_id,
                        "error":snapshot_error})
                    summary["failed"]+=1
                    continue
                repository.store_analysis(analysis,content_digest=content_digest,pipeline_digest=pipeline_digest,
                    source_fingerprints=fingerprints,run_id=run_id,stage_states=stage_states,
                    coverage=analysis.metadata.completeness,
                    provenance={"content_provenance":[item.model_dump(mode="json")
                        for item in analysis.metadata.content_provenance],"source_fingerprints":fingerprints},
                    policy_digest=policy_digest,stage_fingerprints=stage_fingerprints)
                repository.attach_sources(material.material_id,source_rows,source_identities)
                if policy_agent is not None and policy is not None:
                    if time.monotonic()>=deadline_mono:
                        summary["budget_exhausted"]=True
                        errors.append({"stage":"moderation","material_id":material.material_id,
                            "error":"overall deadline exhausted; moderation remains pending"})
                    else:
                        snapshot_error=_source_snapshot_error(source_rows)
                        if snapshot_error:
                            repository.mark_material_stale(material.material_id,run_id=run_id,reason=snapshot_error)
                            errors.append({"stage":"source_snapshot","material_id":material.material_id,
                                "error":snapshot_error})
                            summary["failed"]+=1
                            continue
                        repository.add_stage(run_id=run_id,material_id=material.material_id,stage="moderation",
                            input_digest=_digest({"content":content_digest,"policy":policy_digest}),status="pending")
                        _,moderation=policy_agent.moderate(analysis,enriched,policy,force=force,deadline=deadline_mono)
                        repository.store_moderation(moderation,content_digest=content_digest,
                            policy_digest=moderation.policy_digest,policy=policy)
                        repository.add_stage(run_id=run_id,material_id=material.material_id,stage="moderation",
                            input_digest=_digest({"content":content_digest,"policy":policy_digest}),
                            status=moderation.status,output_digest=_digest(moderation.model_dump(mode="json")),
                            details={"decision":moderation.decision,"score":moderation.score,
                                "model_calls_current":moderation.usage.get("model_calls_current",0),
                                "cache_status":moderation.cache_status})
                        stage_states["moderation"]=moderation.status
                        summary["moderation_model_calls"]+=int(moderation.usage.get("model_calls_current",0))
                        summary["decisions"][moderation.decision]+=1
                else:
                    summary["decisions"][analysis.record.moderation_status]+=1
                summary["processed_materials"]+=1
                summary[analysis.metadata.status]+=1
            except Exception as exc:
                safe_error=safe_database_error(exc,dsn)
                errors.append({"stage":"material","material_id":material.material_id,
                    "error":safe_error})
                summary["failed"]+=1
                try:
                    repository.add_stage(run_id=run_id,material_id=material.material_id,stage="pipeline",
                        input_digest=content_digest,status="failed",
                        details={"error_type":type(exc).__name__,"error":safe_error})
                except Exception:pass

        summary["elapsed_seconds"]=time.monotonic()-(deadline_mono-run_budget)
        summary["errors"]=errors
        partial=bool(errors or summary["budget_exhausted"] or summary["partial"] or summary["failed"])
        status="partial" if partial else "success"
        repository.finish_run(run_id,status,summary,errors)
        report_path=base/"sync_runs"/f"{run_id}.json"
        _atomic_json(report_path,summary|{"status":status,"report_path":str(report_path)})
        return summary|{"status":status,"report_path":str(report_path)}
    except KeyboardInterrupt:
        summary["elapsed_seconds"]=time.monotonic()-(deadline_mono-run_budget)
        summary["errors"].append({"stage":"run","error":"interrupted; completed material checkpoints are retained"})
        repository.finish_run(run_id,"cancelled",summary,summary["errors"])
        raise
    except Exception as exc:
        safe_error=safe_database_error(exc,dsn)
        errors.append({"stage":"run","error":safe_error})
        summary["errors"]=errors;summary["elapsed_seconds"]=time.monotonic()-(deadline_mono-run_budget)
        repository.finish_run(run_id,"failed",summary,errors)
        raise
    finally:
        try:sync_lock.release()
        finally:repository.close()
