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
from ..inventory import inventory_paths, load_previous_manifest, write_manifest
from ..moderation import MethodologicalModerationAgent, moderation_policy_digest, save_moderation_result
from ..multimodal_models import EnrichedMaterial
from ..models import LearningMaterial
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


def _pipeline_digest(config: EduAgentConfig) -> str:
    """Identity for processing settings; source bytes remain a separate content digest."""
    return _digest({
        "grouping_mode":config.source.grouping_mode,
        "grouping_depth":config.extraction.grouping_depth,
        "filename_pattern":config.extraction.filename_pattern,
        "extraction":config.extraction.model_dump(mode="json"),
        "multimodal":config.multimodal.model_dump(mode="json"),
        "analysis":{"enabled":config.analysis.enabled,"model":config.analysis.model,
            "max_chunks":config.analysis.max_chunks,"chunk_chars":config.analysis.chunk_chars,
            "max_aggregate_chars":config.analysis.max_aggregate_chars,
            "reserve_context_tokens":config.analysis.reserve_context_tokens,
            "minimum_content_chars":config.analysis.minimum_content_chars,"num_predict":config.analysis.num_predict,
            "lesson_types":config.analysis.lesson_types},
        "ai":{"provider":config.ai.provider,"mode":config.ai.mode,"models":config.ai.models,
            "model_roles":config.ai.model_roles,"num_ctx":config.ai.num_ctx,"num_predict":config.ai.num_predict,
            "temperature":config.ai.temperature,"think":config.ai.think,
            "max_input_chars":config.ai.max_input_chars},
        "moderation":{"enabled":config.moderation.enabled,"model":config.moderation.model,
            "max_chunks":config.moderation.max_chunks,"chunk_chars":config.moderation.chunk_chars,
            "reserve_context_tokens":config.moderation.reserve_context_tokens,
            "max_policy_chunk_chars":config.moderation.max_policy_chunk_chars,
            "score_method":config.moderation.score_method,
            "unknown_criteria_policy":config.moderation.unknown_criteria_policy},
    })


def _content_digest(material: LearningMaterial, sources_by_id: dict[str, Any], stable_sources: dict[str,str]) -> str:
    fingerprints=sorted((stable_sources[item],sources_by_id[item].sha256) for item in material.source_file_ids)
    return _digest({"grouping_mode":material.grouping_mode,"sources":fingerprints})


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
            if not selected_requirements.is_file():
                raise FileNotFoundError(f"Methodology requirements file does not exist: {selected_requirements}")
            policy_agent=MethodologicalModerationAgent(config)
            policy_report=policy_agent.extract_policy(selected_requirements,force=force,
                deadline=deadline_mono)
            policy=policy_report.policy
            policy_digest=moderation_policy_digest(policy)

        pipeline_digest=_pipeline_digest(config)
        enriched_dir=base/"enriched_materials";analysis_dir=config.analysis.output_dir
        enriched_dir.mkdir(parents=True,exist_ok=True);analysis_dir.mkdir(parents=True,exist_ok=True)
        enrichment=MultimodalEnrichmentEngine(config)
        analyst=MaterialAnalysisAgent(config) if config.analysis.enabled else None
        if policy is not None:repository.store_policy(policy,policy_digest=policy_digest)

        for material in materials:
            if time.monotonic()>=deadline_mono:
                summary["budget_exhausted"]=True
                repository.add_stage(run_id=run_id,material_id=material.material_id,stage="pipeline",
                    input_digest="0"*64,status="pending",details={"reason":"overall deadline reached"})
                continue
            source_rows=[by_source[sid] for sid in material.source_file_ids]
            content_digest=_content_digest(material,by_source,source_identities)
            current_state=repository.prepare_material(material.material_id,content_digest=content_digest,
                pipeline_digest=pipeline_digest,policy_digest=policy_digest,run_id=run_id)
            if current_state=="new":summary["new_materials"]+=1
            elif current_state=="changed":summary["changed_materials"]+=1
            elif current_state=="unchanged":summary["unchanged_materials"]+=1
            elif current_state=="policy_changed":summary["policy_changed_materials"]+=1
            if not force and repository.has_current(material.material_id,content_digest=content_digest,
                    pipeline_digest=pipeline_digest,policy_digest=policy_digest):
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
                repository.store_analysis(analysis,content_digest=content_digest,pipeline_digest=pipeline_digest,
                    source_fingerprints=fingerprints,run_id=run_id,stage_states=stage_states,
                    coverage=analysis.metadata.completeness,
                    provenance={"content_provenance":[item.model_dump(mode="json")
                        for item in analysis.metadata.content_provenance],"source_fingerprints":fingerprints})
                repository.attach_sources(material.material_id,source_rows,source_identities)
                if policy_agent is not None and policy is not None:
                    if time.monotonic()>=deadline_mono:
                        summary["budget_exhausted"]=True
                        errors.append({"stage":"moderation","material_id":material.material_id,
                            "error":"overall deadline exhausted; moderation remains pending"})
                    else:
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
