from __future__ import annotations
import importlib.util, shutil, sys
import os
import json
import time
from pathlib import Path
import typer
from rich.console import Console
from rich.table import Table
from eduagent.config import load_config
from eduagent.inventory import inventory_paths, load_previous_manifest, write_manifest
from eduagent.extractors.service import ExtractionService
from eduagent.grouping import group_files
from eduagent.ai_envelope import build_envelopes
from eduagent.ai_engine import make_provider
from eduagent.enrichment import MultimodalEnrichmentEngine
from eduagent.ai_models import MaterialEnvelope
from eduagent.ocr import TesseractOCR
from eduagent.asr import FasterWhisperASR
from eduagent.analysis import MaterialAnalysisAgent, MaterialAnalysisResult, export_results, write_result
from eduagent.moderation import (MethodologicalModerationAgent, ModerationResult,
    ModerationPolicy, save_moderation_result)
from eduagent.multimodal_models import EnrichedMaterial

app = typer.Typer(help="EduAgent — инструменты подготовки учебных материалов", no_args_is_help=True)
config_app = typer.Typer(help="Работа с конфигурацией")
app.add_typer(config_app, name="config")
db_app=typer.Typer(help="Диагностика и управление хранилищем PostgreSQL");app.add_typer(db_app,name="db")
ai_app=typer.Typer(help='Проверки AI Engine');app.add_typer(ai_app,name='ai')
moderation_app=typer.Typer(help='Извлечение методической политики');app.add_typer(moderation_app,name='moderation')
education_app=typer.Typer(help="Аналитика связей, пробелов и генерация по выбору пользователя")
app.add_typer(education_app,name="education")
console = Console()


def _db_repository(config: Path):
    cfg=load_config(config)
    from eduagent.storage.postgres import PostgresRepository
    return cfg,PostgresRepository.from_env(cfg.storage)


def _safe_db_error(exc: Exception, repository) -> str:
    """Keep connection credentials out of CLI diagnostics, including nested error text."""
    message=f"{type(exc).__name__}: {exc}"
    try:
        from eduagent.storage.postgres import safe_database_error
        return safe_database_error(exc,repository.engine.url.render_as_string(hide_password=False))
    except Exception:
        pass
    return message


@db_app.command("doctor")
def db_doctor(config: Path=typer.Option(...,"--config","-c",exists=True,readable=True)):
    """Read-only connection, permissions, and schema compatibility check."""
    repository=None
    try:
        cfg=load_config(config)
        missing=[name for name in ("sqlalchemy","psycopg") if importlib.util.find_spec(name) is None]
        if missing:
            console.print("PostgreSQL Python dependencies are missing: "+", ".join(missing)+"; install the postgres extra.")
            raise typer.Exit(2)
        from eduagent.storage.postgres import PostgresRepository
        repository=PostgresRepository.from_env(cfg.storage)
        report=repository.diagnose()
        if not report.get("connected"):
            console.print_json(json.dumps(report,ensure_ascii=False,default=str));raise typer.Exit(1)
        console.print_json(json.dumps(report,ensure_ascii=False,default=str))
        if not report.get("ready"):raise typer.Exit(1)
    except typer.Exit:raise
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]DB doctor failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@db_app.command("init")
def db_init(config: Path=typer.Option(...,"--config","-c",exists=True,readable=True),
            create_schema: bool=typer.Option(False,"--create-schema")):
    """Explicitly initialize an empty compatible target schema."""
    repository=None
    try:
        cfg,repository=_db_repository(config)
        if create_schema and not cfg.storage.allow_schema_create:
            raise ValueError("--create-schema requires storage.allow_schema_create=true in config")
        lock=repository.acquire_sync_lock()
        try:report=repository.initialize(create_missing_schema=create_schema)
        finally:lock.release()
        console.print_json(json.dumps(report,ensure_ascii=False,default=str))
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]DB init failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@db_app.command("status")
def db_status(config: Path=typer.Option(...,"--config","-c",exists=True,readable=True)):
    """Show compatible schema version and key table counts (read-only)."""
    repository=None
    try:
        _,repository=_db_repository(config)
        state=repository.schema_state()
        report={"schema_state":state,"counts":repository.table_counts() if state.get("state")=="compatible" else {}}
        console.print_json(json.dumps(report,ensure_ascii=False,default=str))
        if state.get("state")!="compatible":raise typer.Exit(1)
    except typer.Exit:raise
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]DB status failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@db_app.command("export")
def db_export(config: Path=typer.Option(...,"--config","-c",exists=True,readable=True),
              output: Path=typer.Option(...,"--output","-o")):
    """Write a versioned full storage snapshot, including technical provenance."""
    repository=None
    try:
        _,repository=_db_repository(config);snapshot=repository.export_snapshot()
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(snapshot,ensure_ascii=False,indent=2),encoding="utf-8")
        console.print(f"Snapshot exported: {output}")
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]DB export failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@db_app.command("export-approved")
def db_export_approved(config: Path=typer.Option(...,"--config","-c",exists=True,readable=True),
                       output: Path=typer.Option(...,"--output","-o"),
                       expected_schema: str=typer.Option(...,"--expected-schema"),
                       expected_run_ids: str=typer.Option(...,"--expected-run-ids",
                           help="Comma-separated run IDs to confirm are present before read-only export")):
    """Export only current approved records after checking source/stage/moderation lineage."""
    repository=None
    try:
        cfg=load_config(config)
        if cfg.storage.schema_name != expected_schema:
            raise ValueError("Configured PostgreSQL schema does not match --expected-schema")
        requested={value.strip() for value in expected_run_ids.split(",") if value.strip()}
        if not requested:
            raise ValueError("At least one --expected-run-ids value is required")
        from eduagent.storage.exporting import export_approved_analysis
        from eduagent.storage.postgres import PostgresRepository
        repository=PostgresRepository.from_env(cfg.storage)
        snapshot=repository.export_snapshot()
        tables=snapshot.get("tables",{})
        present={item.get("run_id") for item in tables.get("processing_runs",[])}
        missing=sorted(requested-present)
        if missing:
            raise ValueError(f"Expected processing run IDs are absent from this schema: {missing}")
        result=export_approved_analysis(repository,analysis_dir=cfg.analysis.output_dir,output_dir=output)
        console.print_json(json.dumps({"schema":expected_schema,"verified_run_ids":sorted(requested),
            "export":result},ensure_ascii=False))
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]Approved export failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@education_app.command("features")
def education_features(config:Path=typer.Option(...,"--config","-c",exists=True,readable=True),
                       output:Path=typer.Option(...,"--output","-o")):
    """Estimate descriptive influence of dataset attributes on pairwise similarity."""
    repository=None
    try:
        from eduagent.education import analyze_feature_importance
        _,repository=_db_repository(config)
        report=analyze_feature_importance(repository.current_records())
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        console.print_json(json.dumps(report,ensure_ascii=False))
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]Feature analysis failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@education_app.command("graph")
def education_graph(config:Path=typer.Option(...,"--config","-c",exists=True,readable=True),
                    output:Path=typer.Option(...,"--output","-o"),
                    minimum_similarity:float=typer.Option(0.8,min=0.0,max=1.0),
                    scope:str=typer.Option("recommended","--scope",help="research or recommended"),
                    persist:bool=typer.Option(False,"--persist/--no-persist")):
    """Export a research graph or approved-use recommendation graph."""
    repository=None;run_id=None
    try:
        import hashlib
        from eduagent.education import build_education_graph
        cfg,repository=_db_repository(config)
        if scope not in {"research","recommended"}:raise ValueError("--scope must be research or recommended")
        records=repository.current_records() if scope=="research" else repository.approved_records()
        graph=build_education_graph(records,minimum_similarity=minimum_similarity,graph_scope=scope)
        semantic_input=[{key:value for key,value in row.items() if key not in {"previous_ids","next_ids"}}
            for row in records]
        def digest(value):
            return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
                separators=(",",":"),default=str).encode("utf-8")).hexdigest()
        input_digest=digest(semantic_input);output_digest=digest(graph)
        graph["input_digest"]=input_digest;graph["output_digest"]=output_digest
        if persist:
            run_id=repository.start_run()
            try:
                count=repository.persist_educational_graph(graph=graph,
                    material_ids=[row["id"] for row in records],run_id=run_id,
                    input_digest=input_digest,output_digest=output_digest)
                repository.finish_run(run_id,"success",{"stage":"education_graph",
                    "nodes":count,"edges":len(graph["edges"])})
                graph["persistence"]={"status":"success","run_id":run_id,"materialized_nodes":count}
            except Exception:
                repository.finish_run(run_id,"failed",{"stage":"education_graph"},
                    [{"type":"graph_persistence_failed"}])
                raise
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(graph,ensure_ascii=False,indent=2),encoding="utf-8")
        console.print_json(json.dumps(graph,ensure_ascii=False))
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]Education graph failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@education_app.command("gaps")
def education_gaps(config:Path=typer.Option(...,"--config","-c",exists=True,readable=True),
                   output:Path=typer.Option(...,"--output","-o"),
                   minimum_topic_count:int=typer.Option(2,min=1)):
    """Suggest evidenced prerequisite and topic-coverage gaps for user selection."""
    repository=None
    try:
        from eduagent.gap_analysis import propose_topic_gaps
        _,repository=_db_repository(config)
        report=propose_topic_gaps(repository.approved_records(),minimum_topic_count=minimum_topic_count)
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        console.print_json(json.dumps(report,ensure_ascii=False))
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]Gap analysis failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@education_app.command("generate")
def education_generate(config:Path=typer.Option(...,"--config","-c",exists=True,readable=True),
                       topic:str|None=typer.Option(None,"--topic"),
                       subject:str|None=typer.Option(None,"--subject"),
                       proposal_file:Path|None=typer.Option(None,"--proposal-file",exists=True,readable=True),
                       proposal_id:str|None=typer.Option(None,"--proposal-id"),
                       request_id:str|None=typer.Option(None,"--request-id"),
                       force:bool=typer.Option(False,"--force")):
    """Generate a selected topic, analyze it, moderate it, and retain every decision in PostgreSQL."""
    repository=None
    try:
        from eduagent.generation import generate_and_moderate
        cfg=load_config(config)
        proposal=None
        if proposal_file:
            payload=json.loads(proposal_file.read_text(encoding="utf-8"))
            items=payload.get("proposals",[]) if isinstance(payload,dict) else []
            proposal=next((item for item in items if item.get("proposal_id")==proposal_id),None)
            if proposal is None:raise ValueError("Selected --proposal-id was not found in proposal file")
            topic=topic or proposal.get("suggested_topic")
            subject=subject or proposal.get("subject")
        if not topic:raise ValueError("Select --topic or provide --proposal-file and --proposal-id")
        from eduagent.ai_engine import make_provider
        from eduagent.storage.postgres import PostgresRepository
        repository=PostgresRepository.from_env(cfg.storage)
        provider=make_provider(cfg.ai)
        policy_agent=MethodologicalModerationAgent(cfg,provider=provider)
        policy=policy_agent.extract_policy()
        result=generate_and_moderate(config=cfg,repository=repository,policy=policy,
            topic=topic,subject=subject,proposal=proposal,request_id=request_id,force=force,
            output_dir=cfg.app.results_dir/"generation",provider=provider)
        console.print_json(json.dumps(result,ensure_ascii=False))
        if not result.get("persisted"):raise typer.Exit(1)
    except typer.Exit:raise
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]Generation workflow failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()


@db_app.command("import")
def db_import(config: Path=typer.Option(...,"--config","-c",exists=True,readable=True),
              input_path: Path=typer.Option(...,"--input",exists=True,readable=True)):
    """Merge only a full versioned EduAgent storage snapshot; never run inference."""
    repository=None
    try:
        _,repository=_db_repository(config)
        snapshot=json.loads(input_path.read_text(encoding="utf-8"))
        lock=repository.acquire_sync_lock()
        try:counts=repository.import_snapshot(snapshot)
        finally:lock.release()
        console.print_json(json.dumps({"imported_rows":counts},ensure_ascii=False))
    except Exception as exc:
        message=_safe_db_error(exc,repository) if repository is not None else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]DB import failed:[/red] {message}");raise typer.Exit(1)
    finally:
        if repository is not None:repository.close()

def config_or_default(config: Path | None):
    return load_config(config) if config else None

@config_app.command("validate")
def validate_config(config: Path = typer.Option(..., "--config", "-c", exists=True, readable=True)):
    """Проверить YAML-конфигурацию и типы значений."""
    try:
        cfg = load_config(config)
        console.print(f"[green]Конфигурация корректна[/green]: {config}")
        console.print(f"Провайдер: {cfg.ai.provider}; группировка: {cfg.source.grouping_mode}")
    except Exception as exc:
        console.print(f"[red]Ошибка конфигурации:[/red] {exc}"); raise typer.Exit(2)

@app.command()
def inventory(config: Path = typer.Option(..., "--config", "-c", exists=True, readable=True),
              output: Path | None = typer.Option(None, "--output", "-o")):
    """Рекурсивно инвентаризировать настроенные локальные источники."""
    try: cfg=load_config(config)
    except Exception as exc: console.print(f"[red]Ошибка конфигурации:[/red] {exc}"); raise typer.Exit(2)
    roots=[]
    for location in cfg.source.locations:
        p=Path(location); roots.append(p if p.is_absolute() else (config.resolve().parent/p).resolve())
    manifest_path=output or (cfg.app.results_dir / cfg.source.manifest_name)
    excluded=[cfg.moderation.requirements_path] if cfg.moderation.requirements_path else []
    files,errors=inventory_paths(roots,load_previous_manifest(manifest_path),exclude_paths=excluded)
    write_manifest(files,errors,manifest_path)
    console.print(f"Файлов: {len(files)}; ошибок: {len(errors)}; манифест: {manifest_path}")
    if errors: raise typer.Exit(1)

@app.command()
def doctor(config: Path | None = typer.Option(None, "--config", "-c")):
    """Проверить окружение и доступность каталогов/инструментов."""
    rows=[]
    rows.append(("Python", sys.version.split()[0], "OK" if sys.version_info >= (3,11) else "ОШИБКА: нужен 3.11+"))
    checks=[("python",shutil.which("python")),("ffmpeg (опционально)",shutil.which("ffmpeg")),("ffprobe (опционально)",shutil.which("ffprobe")),
        ("tesseract OCR (опционально)",shutil.which("tesseract")),("LibreOffice (опционально)",shutil.which("soffice")),("psql (опционально)",shutil.which("psql"))]
    for name,value in checks: rows.append((name,value or "не найден", "OK" if value or "опционально" in name else "нет"))
    if config:
        try:
            cfg=load_config(config)
            ocr=TesseractOCR(cfg.multimodal.ocr).probe()
            rows.append(("Tesseract OCR",ocr.get("executable") or "не найден",
                "OK" if ocr.get("available") else ("необязательный: "+str(ocr.get("error") or ocr.get("status")))))
            asr=FasterWhisperASR(cfg.multimodal.asr).probe()
            rows.append(("Faster Whisper ASR",asr.get("model_path") or "не настроен",
                "OK" if asr.get("available") else ("необязательный: "+str(asr.get("error") or asr.get("status")))))
        except Exception as exc:rows.append(("Multimodal config","unavailable",f"ОШИБКА: {exc}"))
    for module in ("pydantic","yaml","httpx","typer"):
        present=importlib.util.find_spec(module) is not None; rows.append((f"Python: {module}","установлен" if present else "не установлен","OK" if present else "нет"))
    if config:
        try:
            cfg=load_config(config)
            for name,path in (("Каталог результатов",cfg.app.results_dir),("Кэш",cfg.app.cache_dir),("Загрузки",cfg.source.download_dir)):
                try:
                    path.mkdir(parents=True,exist_ok=True)
                    free=shutil.disk_usage(path).free
                    rows.append((name,str(path),f"OK; свободно {free//(1024**3)} GiB"))
                except OSError as exc: rows.append((name,str(path),f"ОШИБКА: {exc}"))
        except Exception as exc: rows.append(("Конфигурация",str(config),f"ОШИБКА: {exc}"))
    else:
        drive=Path.cwd().anchor or "."
        try: free=shutil.disk_usage(drive).free; rows.append(("Текущий диск",drive,f"свободно {free//(1024**3)} GiB"))
        except OSError as exc: rows.append(("Текущий диск",drive,str(exc)))
    table=Table("Проверка","Значение","Статус")
    for row in rows: table.add_row(*row)
    console.print(table)

@app.command()
def extract(config: Path = typer.Option(...,"--config","-c",exists=True), force: bool=typer.Option(False,"--force")):
    """Извлечь текст и медиа, сохранив JSON результаты и кэш."""
    cfg=load_config(config); roots=[Path(x) if Path(x).is_absolute() else (config.resolve().parent/x).resolve() for x in cfg.source.locations]
    svc=ExtractionService(cfg.app.cache_dir,cfg.app.results_dir/'extracted',cache_enabled=cfg.app.cache_enabled,parallelism=cfg.app.parallelism,options=cfg.extraction.model_dump()|{'timeout_seconds':cfg.app.timeout_seconds,'recursive_extraction':True})
    excluded=[cfg.moderation.requirements_path] if cfg.moderation.requirements_path else []
    result=svc.run(roots,force=force,exclude_paths=excluded);dest=cfg.app.results_dir/'extraction.json';dest.parent.mkdir(parents=True,exist_ok=True);dest.write_text(__import__('json').dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    console.print(f"Извлечено: {len(result['results'])}; ошибок: {len(result['errors'])}; {dest}")
    if result['errors']: raise typer.Exit(1)

@app.command()
def group(config: Path=typer.Option(...,"--config","-c",exists=True), mode: str|None=typer.Option(None,"--mode")):
    """Сформировать группы учебных материалов по выбранному режиму."""
    cfg=load_config(config);roots=[Path(x) if Path(x).is_absolute() else (config.resolve().parent/x).resolve() for x in cfg.source.locations]
    excluded=[cfg.moderation.requirements_path] if cfg.moderation.requirements_path else []
    files,_=inventory_paths(roots,exclude_paths=excluded);selected=mode or cfg.source.grouping_mode
    grouped=group_files(files,selected,depth=cfg.extraction.grouping_depth,pattern=cfg.extraction.filename_pattern,
        manifest=cfg.source.grouping_manifest_path);dest=cfg.app.results_dir/'materials.json';dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(__import__('json').dumps([m.model_dump(mode='json') for m in grouped],ensure_ascii=False,indent=2),encoding='utf-8')
    console.print(f"Материалов: {len(grouped)}; {dest}")

@app.command()
def prepare(config:Path=typer.Option(...,'--config','-c',exists=True)):
    """Объединить grouping/extraction outputs в MaterialEnvelope JSON."""
    cfg=load_config(config);base=cfg.app.results_dir
    envelopes=build_envelopes(base/'materials.json',base/'extraction.json',base/cfg.source.manifest_name)
    dest=base/'material_envelopes';dest.mkdir(parents=True,exist_ok=True)
    for env in envelopes:(dest/f'{env.material_id}.json').write_text(env.model_dump_json(indent=2),encoding='utf-8')
    console.print(f"MaterialEnvelope: {len(envelopes)}; директория: {dest}")

@app.command()
def enrich(config:Path=typer.Option(...,"--config","-c",exists=True),
           material_id:str|None=typer.Option(None,"--material-id"),
           envelopes_dir:Path|None=typer.Option(None,"--envelopes-dir",exists=True,file_okay=False),
           output:Path|None=typer.Option(None,"--output","-o"),
           force:bool=typer.Option(False,"--force"),
           budget_seconds:int|None=typer.Option(None,"--budget-seconds",min=1,max=7200)):
    """Выполнить доступные локальные OCR/ASR/Vision операции над MaterialEnvelope."""
    cfg=load_config(config);base=cfg.app.results_dir
    envelopes_dir=envelopes_dir or (base/"material_envelopes");destination=output or (base/"enriched_materials")
    envelopes=[];invalid=[]
    for path in sorted(envelopes_dir.glob("*.json")):
        try:
            envelope=MaterialEnvelope.model_validate_json(path.read_text(encoding="utf-8"))
            if material_id is None or envelope.material_id==material_id:envelopes.append(envelope)
        except Exception as exc:invalid.append((path.name,str(exc)))
    if material_id and not envelopes:
        console.print(f"[red]MaterialEnvelope не найден:[/red] {material_id} в {envelopes_dir}")
        raise typer.Exit(2)
    if not envelopes:
        console.print(f"Нет MaterialEnvelope для обработки: {envelopes_dir}; повреждённых: {len(invalid)}")
        raise typer.Exit(1 if invalid else 0)
    engine=MultimodalEnrichmentEngine(cfg)
    counts={};failed=[]
    for envelope in envelopes:
        try:
            result=engine.enrich(envelope,output_dir=destination,force=force,budget_seconds=budget_seconds)
            counts[result.processing_status]=counts.get(result.processing_status,0)+1
            console.print(f"{envelope.material_id}: {result.processing_status}; OCR={len(result.ocr_results)}; ASR={len(result.asr_results)}; Vision={len(result.vision_results)}")
        except Exception as exc:
            failed.append((envelope.material_id,f"{type(exc).__name__}: {exc}"))
            console.print(f"[red]{envelope.material_id}: {failed[-1][1]}[/red]")
            if not cfg.multimodal.continue_on_error:break
    console.print(f"Обогащено: {len(envelopes)-len(failed)}; статусы: {counts}; ошибок: {len(failed)+len(invalid)}; результаты: {destination}")
    if failed or invalid:raise typer.Exit(1)

@app.command()
def analyze(config:Path=typer.Option(...,"--config","-c",exists=True),
            enriched_dir:Path|None=typer.Option(None,"--enriched-dir",exists=True,file_okay=False),
            material_id:str|None=typer.Option(None,"--material-id"),
            limit:int|None=typer.Option(None,"--limit",min=1),
            force:bool=typer.Option(False,"--force"),
            resume:bool=typer.Option(True,"--resume/--no-resume"),
            budget_seconds:int|None=typer.Option(None,"--budget-seconds",min=1,max=7200),
            output:Path|None=typer.Option(None,"--output","-o")):
    """Создать аналитические записи из готовых EnrichedMaterial."""
    cfg=load_config(config)
    if not cfg.analysis.enabled:
        console.print("[red]Material Analysis отключён в конфигурации[/red]");raise typer.Exit(2)
    input_dir=enriched_dir or (cfg.app.results_dir/"enriched_materials")
    destination=output or cfg.analysis.output_dir
    envelopes=[];invalid=[]
    for path in sorted(input_dir.glob("*.json")):
        try:
            enriched=EnrichedMaterial.model_validate_json(path.read_text(encoding="utf-8"))
            if material_id is None or enriched.material_id==material_id:envelopes.append(enriched)
        except Exception as exc:invalid.append({"path":str(path),"error":f"{type(exc).__name__}: {exc}"})
    if material_id and not envelopes:
        console.print(f"[red]EnrichedMaterial не найден:[/red] {material_id} в {input_dir}");raise typer.Exit(2)
    if not envelopes:
        console.print(f"Нет EnrichedMaterial: {input_dir}; повреждённых: {len(invalid)}")
        raise typer.Exit(1 if invalid else 0)
    if limit is not None:envelopes=envelopes[:limit]
    started=time.perf_counter();deadline=time.monotonic()+(budget_seconds or cfg.analysis.overall_budget_seconds)
    destination.mkdir(parents=True,exist_ok=True)
    agent=MaterialAnalysisAgent(cfg)
    results=[];counts={};errors=[];resumed=0
    for enriched in envelopes:
        if resume and not force:
            cached=agent.load_resumable(enriched,destination)
            if cached:
                results.append(cached);resumed+=1
                counts[cached.metadata.status]=counts.get(cached.metadata.status,0)+1
                continue
        try:
            result=agent.analyze(enriched,force=force,deadline=deadline)
            path=write_result(result,destination);results.append(result)
            counts[result.metadata.status]=counts.get(result.metadata.status,0)+1
            console.print(f"{result.record.id}: {result.metadata.status}; {result.record.subject} / {result.record.topic}; calls={result.metadata.metrics['model_calls_current']}; cache={result.metadata.metrics['cache_hits']}/{result.metadata.metrics['cache_misses']}; {path}")
        except Exception as exc:
            errors.append({"material_id":enriched.material_id,"error":f"{type(exc).__name__}: {exc}"})
            console.print(f"[red]{enriched.material_id}: {errors[-1]['error']}[/red]")
        summary={"materials_seen":len(envelopes),"records_written":len(results),"resumed":resumed,
            "statuses":counts,"errors":errors,"invalid_inputs":invalid,
            "elapsed_seconds":time.perf_counter()-started,
            "cache_hits":sum(item.metadata.metrics["cache_hits"] for item in results),
            "cache_misses":sum(item.metadata.metrics["cache_misses"] for item in results),
            "model_calls_current":sum(item.metadata.metrics["model_calls_current"] for item in results),
            "chunks_processed":sum(item.metadata.chunking["chunks_processed"] for item in results),
            "chunks_skipped":sum(item.metadata.chunking["chunks_skipped"] for item in results),
            "budget_exhausted":time.monotonic()>=deadline}
        # Per-material exports are checkpoints: a later interruption keeps completed work usable.
        export_results(results,destination,run_summary=summary)
        if time.monotonic()>=deadline:
            console.print("[yellow]Общий бюджет исчерпан; сохранены уже обработанные материалы[/yellow]")
            break
    summary={"materials_seen":len(envelopes),"records_written":len(results),"resumed":resumed,
        "statuses":counts,"errors":errors,"invalid_inputs":invalid,
        "elapsed_seconds":time.perf_counter()-started,
        "cache_hits":sum(item.metadata.metrics["cache_hits"] for item in results),
        "cache_misses":sum(item.metadata.metrics["cache_misses"] for item in results),
        "model_calls_current":sum(item.metadata.metrics["model_calls_current"] for item in results),
        "chunks_processed":sum(item.metadata.chunking["chunks_processed"] for item in results),
        "chunks_skipped":sum(item.metadata.chunking["chunks_skipped"] for item in results),
        "budget_exhausted":time.monotonic()>=deadline}
    paths=export_results(results,destination,run_summary=summary)
    console.print(f"Анализ завершён: {summary['records_written']} записей; статусы={counts}; resumed={resumed}; model calls={summary['model_calls_current']}; cache hits/misses={summary['cache_hits']}/{summary['cache_misses']}; JSON/JSONL/CSV: {paths['json']}, {paths['jsonl']}, {paths['csv']}")
    if errors or invalid or counts.get("failed",0):raise typer.Exit(1)


@moderation_app.command("policy")
def moderation_policy(config:Path=typer.Option(...,"--config","-c",exists=True),
    requirements_path:Path|None=typer.Option(None,"--requirements-path",exists=True,file_okay=True,dir_okay=False),
    force:bool=typer.Option(False,"--force")):
    """Извлечь или повторно использовать структурированную методическую политику."""
    cfg=load_config(config)
    agent=MethodologicalModerationAgent(cfg)
    report=agent.extract_policy(requirements_path,force=force)
    destination=cfg.moderation.output_dir/"policy.json"
    destination.parent.mkdir(parents=True,exist_ok=True)
    destination.write_text(report.policy.model_dump_json(indent=2),encoding="utf-8")
    console.print(f"Политика: {report.policy.extraction_status}; критериев: {len(report.policy.criteria)}; "
        f"complete={report.policy.complete}; cache_hit={report.cache_hit}; время={report.duration_seconds:.2f}s; {destination}")
    for warning in report.policy.extraction_warnings:console.print(f"[yellow]Предупреждение:[/yellow] {warning}")
    if report.policy.extraction_status!="success":raise typer.Exit(1)


@app.command("moderate")
def moderate(config:Path=typer.Option(...,"--config","-c",exists=True),
    analysis_dir:Path|None=typer.Option(None,"--analysis-dir",exists=True,file_okay=False),
    enriched_dir:Path|None=typer.Option(None,"--enriched-dir",exists=True,file_okay=False),
    requirements_path:Path|None=typer.Option(None,"--requirements-path",exists=True,file_okay=True,dir_okay=False),
    material_id:str|None=typer.Option(None,"--material-id"),
    limit:int|None=typer.Option(None,"--limit",min=1),
    force:bool=typer.Option(False,"--force"),
    resume:bool=typer.Option(True,"--resume/--no-resume"),
    budget_seconds:int|None=typer.Option(None,"--budget-seconds",min=1,max=7200),
    output:Path|None=typer.Option(None,"--output","-o")):
    """Проверить аналитические записи по извлечённой методической политике."""
    cfg=load_config(config)
    if not cfg.moderation.enabled:
        console.print("[red]Methodological Moderation отключён в конфигурации[/red]");raise typer.Exit(2)
    input_dir=analysis_dir or cfg.analysis.output_dir
    media_dir=enriched_dir or (cfg.app.results_dir/"enriched_materials")
    destination=output or cfg.moderation.output_dir
    agent=MethodologicalModerationAgent(cfg)
    started=time.perf_counter();deadline=time.monotonic()+(budget_seconds or cfg.moderation.overall_budget_seconds)
    policy_report=agent.extract_policy(requirements_path,force=force,deadline=deadline)
    policy_path=destination/"policy.json";policy_path.parent.mkdir(parents=True,exist_ok=True)
    policy_path.write_text(policy_report.policy.model_dump_json(indent=2),encoding="utf-8")
    try:
        analysis_results=[];load_errors=[]
        aggregate=input_dir/"analysis.json"
        if aggregate.is_file():
            data=json.loads(aggregate.read_text(encoding="utf-8"))
            for item in data.get("results",[]):analysis_results.append(MaterialAnalysisResult.model_validate(item))
        else:
            for path in sorted(input_dir.glob("*.json")):
                try:analysis_results.append(MaterialAnalysisResult.model_validate_json(path.read_text(encoding="utf-8")))
                except Exception as exc:load_errors.append({"path":str(path),"error":f"{type(exc).__name__}: {exc}"})
        if material_id:analysis_results=[item for item in analysis_results if item.record.id==material_id]
        if limit is not None:analysis_results=analysis_results[:limit]
        if not analysis_results:
            console.print(f"Нет аналитических записей для модерации: {input_dir}");raise typer.Exit(1)
        enriched_by_id={}
        for path in sorted(media_dir.glob("*.json")):
            try:
                item=EnrichedMaterial.model_validate_json(path.read_text(encoding="utf-8"))
                enriched_by_id[item.material_id]=item
            except Exception as exc:load_errors.append({"path":str(path),"error":f"{type(exc).__name__}: {exc}"})
        outputs=[];updated=[];counts={};errors=list(load_errors)
        for analysis in analysis_results:
            if time.monotonic()>=deadline:
                errors.append({"material_id":analysis.record.id,"error":"moderation overall budget exhausted"})
                break
            enriched=enriched_by_id.get(analysis.record.id)
            if enriched is None:
                ids=analysis.metadata.source_ids
                enriched=EnrichedMaterial(material_id=analysis.record.id,title=analysis.record.id,source_ids=ids,
                    original_envelope={"material_id":analysis.record.id,"source_ids":ids,"source_files":[],
                        "blocks":[],"tables":[],"artifacts":[],"requires_analysis":[]},original_text="",
                    processing_status="failed",errors=["EnrichedMaterial is missing"])
            try:
                updated_analysis,result=agent.moderate(analysis,enriched,policy_report.policy,
                    force=(force or not resume),
                    deadline=min(deadline,time.monotonic()+cfg.moderation.per_material_seconds))
                updated.append(updated_analysis);outputs.append(result)
                counts[result.decision]=counts.get(result.decision,0)+1
                save_moderation_result(result,destination)
                record_path=destination/"updated_records"/f"{analysis.record.id}.json"
                record_path.parent.mkdir(parents=True,exist_ok=True)
                record_path.write_text(updated_analysis.model_dump_json(indent=2),encoding="utf-8")
                console.print(f"{analysis.record.id}: decision={result.decision}; status={result.status}; "
                    f"score={result.score}; calls={result.usage.get('model_calls_current',0)}; "
                    f"cache={result.usage.get('cache_hits',0)}/{result.usage.get('cache_misses',0)}")
            except Exception as exc:
                errors.append({"material_id":analysis.record.id,"error":f"{type(exc).__name__}: {exc}"})
                console.print(f"[red]{analysis.record.id}: {errors[-1]['error']}[/red]")
        summary={"materials_seen":len(analysis_results),"results_written":len(outputs),"decisions":counts,
            "errors":errors,"policy_status":policy_report.policy.extraction_status,
            "policy_cache_hit":policy_report.cache_hit,"elapsed_seconds":time.perf_counter()-started,
            "llm_calls":sum(item.usage.get("model_calls_current",0) for item in outputs),
            "cache_hits":sum(item.usage.get("cache_hits",0) for item in outputs),
            "cache_misses":sum(item.usage.get("cache_misses",0) for item in outputs)}
        (destination/"moderation.json").write_text(json.dumps({"summary":summary,
            "results":[item.model_dump(mode="json") for item in outputs]},ensure_ascii=False,indent=2),encoding="utf-8")
        (destination/"moderation.jsonl").write_text("".join(item.model_dump_json()+"\n" for item in outputs),encoding="utf-8")
        if updated:export_results(updated,destination/"updated_dataset",run_summary=summary)
        console.print(f"Модерация завершена: {summary['results_written']}/{summary['materials_seen']}; "
            f"решения={counts}; errors={len(errors)}; policy={policy_path}; outputs={destination}")
        if errors or policy_report.policy.extraction_status!="success":raise typer.Exit(1)
    except Exception:
        raise

@app.command()
def sync(config:Path=typer.Option(...,"--config","-c",exists=True,readable=True),
         requirements_path:Path|None=typer.Option(None,"--requirements-path",exists=True,file_okay=True,dir_okay=False),
         budget_seconds:int|None=typer.Option(None,"--budget-seconds",min=1,max=7200),
         force:bool=typer.Option(False,"--force")):
    """Recheck sources, incrementally process materials and checkpoint them in PostgreSQL."""
    try:
        cfg=load_config(config)
        from eduagent.storage.sync import sync_sources
        summary=sync_sources(cfg,config_path=config.resolve(),requirements_path=requirements_path,
            budget_seconds=budget_seconds,force=force)
    except Exception as exc:
        try:
            from eduagent.storage.postgres import safe_database_error
            dsn=os.environ.get(load_config(config).storage.dsn_env,"")
            error=safe_database_error(exc,dsn)
        except Exception:
            dsn=os.environ.get("EDUAGENT_STORAGE_DSN","")
            error=f"{type(exc).__name__}: {exc}".replace(dsn,"<redacted DSN>") if dsn else f"{type(exc).__name__}: {exc}"
        console.print(f"[red]Синхронизация не выполнена:[/red] {error}")
        raise typer.Exit(1)
    console.print_json(json.dumps(summary,ensure_ascii=False,default=str))
    if summary.get("status")!="success":raise typer.Exit(1)


@ai_app.command('doctor')
def ai_doctor(config:Path=typer.Option(...,'--config','-c',exists=True),connect:bool=typer.Option(False,'--connect'),
              test_request:bool=typer.Option(False,'--test-request')):
    """Проверить Ollama и локальную модель; запрос выполняется только по --test-request."""
    cfg=load_config(config)
    if cfg.ai.mode!='local' or cfg.ai.provider!='ollama':
        console.print(f"Provider={cfg.ai.provider}; mode={cfg.ai.mode}; cloud_enabled={cfg.ai.cloud_enabled}")
        if cfg.ai.mode=='offline':console.print('Offline: сетевые операции запрещены')
        return
    try:
        missing=[name for name in ('httpx','pydantic','PIL') if importlib.util.find_spec(name) is None]
        if missing:raise RuntimeError('Missing local AI dependencies: '+', '.join(missing))
        provider=make_provider(cfg.ai);model=cfg.ai.model_roles.get('text_analysis') or cfg.ai.models.get('default')
        if not model:raise ValueError('ai.models.default is required for connection check')
        no_cloud=os.environ.get('OLLAMA_NO_CLOUD','')
        console.print(f"Local mode: provider=ollama; base_url={cfg.ai.base_url}; cloud_enabled=false; API key required=no; model={model}; think={cfg.ai.think}; concurrency={cfg.ai.max_concurrency}; OLLAMA_NO_CLOUD={no_cloud or 'unset'}")
        if no_cloud!='1':console.print('[yellow]Set OLLAMA_NO_CLOUD=1 to disable Ollama cloud features.[/yellow]')
        version=provider.version();models=provider.models()
        console.print(f"Ollama version: {version.get('version','unknown')}")
        console.print(f"Installed models: {', '.join(models) if models else '(none)'}")
        if model not in models:raise ValueError(f"Selected model is not installed: {model}; no model download was attempted")
        details=provider.show(model)
        caps=provider.model_capabilities(model,details)
        console.print(f"Selected model: {model}; capabilities={caps if caps is not None else 'not reported by this Ollama server'}; think={cfg.ai.think}; num_ctx={cfg.ai.num_ctx}")
        ocr=TesseractOCR(cfg.multimodal.ocr).probe()
        console.print(f"OCR: {'ready' if ocr.get('available') else 'optional/unavailable'}; executable={ocr.get('executable') or cfg.multimodal.ocr.executable}; languages={ocr.get('languages',[])}; issue={ocr.get('error')}")
        asr=FasterWhisperASR(cfg.multimodal.asr).probe()
        console.print(f"ASR: {'ready' if asr.get('available') else 'optional/unavailable'}; model={asr.get('model_path')}; issue={asr.get('error')}")
        vision_model=cfg.multimodal.vision.model or cfg.ai.model_roles.get('image_analysis') or model
        try:
            vision_caps=provider.model_capabilities(vision_model)
            console.print(f"Vision: {'ready' if vision_caps and 'vision' in vision_caps else 'capability not confirmed'}; model={vision_model}; capabilities={vision_caps}")
        except Exception as exc:console.print(f"Vision: unavailable; model={vision_model}; {type(exc).__name__}: {exc}")
        if test_request or connect:
            answer=provider.generate_text('Ответь только словом ОК.',model=model,system='Короткая проверка соединения. Не анализируй данные пользователя.')
            console.print(f"Local test request succeeded; response length={len(answer)}")
        else:console.print('HTTP checks only; generation request was not sent')
    except Exception as exc:
        console.print(f"[red]AI doctor failed:[/red] {type(exc).__name__}: {exc}");raise typer.Exit(1)

if __name__ == "__main__": app()
