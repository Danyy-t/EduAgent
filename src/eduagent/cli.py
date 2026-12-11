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
ai_app=typer.Typer(help='Проверки AI Engine');app.add_typer(ai_app,name='ai')
moderation_app=typer.Typer(help='Извлечение методической политики');app.add_typer(moderation_app,name='moderation')
console = Console()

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
    grouped=group_files(files,selected,depth=cfg.extraction.grouping_depth,pattern=cfg.extraction.filename_pattern);dest=cfg.app.results_dir/'materials.json';dest.parent.mkdir(parents=True,exist_ok=True)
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
