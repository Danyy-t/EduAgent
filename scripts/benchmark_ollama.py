"""Bounded local Ollama integration benchmark. It records only live responses."""
from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from eduagent.ai_engine import AIOperationCache, analyze_image_operation, make_provider, structured_operation, text_operation
from eduagent.config import load_config


class Lesson(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str
    topic: str
    annotation: str
    key_concepts: list[str]
    difficulty: Literal["basic", "intermediate", "advanced"]


class Vision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    red_circle: bool
    blue_rectangle: bool


PROMPT_VERSION = "v2/benchmark_lesson_card"
SCHEMA_VERSION = "lesson-card-v1"


def _read_cases(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def _operation_metrics(operation) -> dict:
    return {
        "status": operation.status,
        "model": operation.model,
        "duration_seconds": operation.duration_seconds,
        "model_duration_seconds": operation.model_duration_seconds,
        "cache_read_duration_seconds": operation.cache_read_duration_seconds,
        "model_call_count": operation.model_call_count,
        "usage": operation.usage,
        "usage_is_historical": operation.usage_is_historical,
        "cache_status": operation.cache_status,
        "structured_result": operation.structured_result,
        "raw_response": operation.raw_response,
        "quality_status": operation.quality_status,
        "quality_checks": operation.quality_checks,
        "structural_validation_status": operation.structural_validation_status,
        "errors": operation.errors,
        "warnings": operation.warnings,
        "attempt_diagnostics": operation.attempt_diagnostics,
        "provenance": operation.provenance,
    }


def run(config: Path, output: Path, *, max_seconds: int = 900, force: bool = False) -> dict:
    cfg = load_config(config)
    provider = make_provider(cfg.ai)
    model = cfg.ai.model_roles.get("text_analysis") or cfg.ai.models["default"]
    started = time.monotonic()
    deadline = started + max_seconds
    result = {
        "benchmark_version": 2,
        "provider": "ollama",
        "model": model,
        "run_id": uuid.uuid4().hex,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "force_fresh_calls": force,
        "scenarios": {},
        "errors": [],
    }
    try:
        version = provider.version()
        tags = provider.tags()
        installed = next((item for item in tags.get("models", []) if item.get("name") == model), None)
        if not installed:
            raise RuntimeError(f"Model is not installed: {model}; benchmark never downloads models")
        details = provider.show(model)
        result.update(server_version=version.get("version"), model_digest=installed.get("digest"),
                      declared_capabilities=details.get("capabilities", []), preflight_status="success")
    except Exception as exc:
        result["preflight_status"] = "unavailable"
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["elapsed_seconds"] = time.monotonic() - started
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result

    cache = AIOperationCache(cfg.ai.cache_dir)

    def bounded(name, call):
        if time.monotonic() >= deadline:
            result["scenarios"][name] = {"status": "not_run", "reason": "overall benchmark deadline exhausted"}
            return None
        t0 = time.perf_counter()
        try:
            value = call()
            elapsed = time.perf_counter() - t0
            if hasattr(value, "model_dump"):
                data = _operation_metrics(value)
                state = value.status if value.status != "success" else (
                    "failed" if value.quality_status == "failed" else "success")
            else:
                data = value
                state = data.get("status", "success") if isinstance(data, dict) else "success"
            result["scenarios"][name] = {"status": state, "wall_duration_seconds": elapsed, "result": data}
            return value
        except Exception as exc:
            result["scenarios"][name] = {"status": "failed", "wall_duration_seconds": time.perf_counter() - t0,
                                         "error": f"{type(exc).__name__}: {exc}"}
            return None

    warm = bounded("short_russian", lambda: text_operation(
        provider, "Назови одну цель обучения машинному обучению.", model=model,
        system="Ответь одной короткой фразой на русском языке.", operation_type="benchmark_short_ru",
        cache=cache, force=force, prompt_version="v1/short-ru", deadline=deadline))
    if warm and warm.status == "success":
        repeat = bounded("text_cache_repeat", lambda: text_operation(
            provider, "Назови одну цель обучения машинному обучению.", model=model,
            system="Ответь одной короткой фразой на русском языке.", operation_type="benchmark_short_ru",
            cache=cache, prompt_version="v1/short-ru", deadline=deadline))
        result["text_cache_check"] = {
            "first_status": warm.cache_status, "repeat_status": repeat.cache_status if repeat else None,
            "model_calls_first": warm.model_call_count,
            "model_calls_repeat": repeat.model_call_count if repeat else None,
            "no_repeat_model_call": bool(repeat and repeat.cache_status == "hit" and repeat.model_call_count == 0),
            "repeat_elapsed_seconds": repeat.duration_seconds if repeat else None,
            "historical_usage_on_hit": repeat.usage_is_historical if repeat else None,
        }

    prompt_template_path = Path(__file__).resolve().parents[1] / "prompts" / "v2" / "benchmark_lesson_card.txt"
    prompt_template = prompt_template_path.read_text(encoding="utf-8")
    cases_path = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "ai_quality_cases.json"
    cases = _read_cases(cases_path)
    result["structured_quality_cases"] = []
    for case in cases:
        def analyze_case(case=case):
            prompt = prompt_template + "\n\n" + case["text"]
            def quality(card: Lesson):
                topic_match = any(token.casefold() in card.topic.casefold() for token in case["expected_topic_tokens"])
                subject_match = any(token.casefold() in card.subject.casefold() for token in case["expected_subject_tokens"])
                return {"subject_matches_reference": subject_match, "topic_matches_reference": topic_match,
                        "annotation_nonempty": bool(card.annotation.strip()), "key_concepts_nonempty": bool(card.key_concepts)}
            return structured_operation(
                provider, prompt, model=model, schema=Lesson,
                system="Соблюдай инструкции запроса; не добавляй сведения, которых нет в учебном фрагменте.",
                operation_type="benchmark_lesson_card", cache=cache,
                cache_context={"case_id": case["id"]}, material_id=f"benchmark-{case['id']}",
                source_ids=[f"fixture-{case['id']}"],
                provenance={"fixture": str(cases_path), "case_id": case["id"]},
                prompt_version=PROMPT_VERSION, schema_version=SCHEMA_VERSION,
                deadline=deadline, quality_validator=quality, quality_version="subject-topic-reference-v1",
                force=force,
            )
        op = bounded(f"structured_{case['id']}", analyze_case)
        if op is not None:
            result["structured_quality_cases"].append({"case_id": case["id"],
                                                       "structural_status": op.structural_validation_status,
                                                       "operation_status": op.status,
                                                       "semantic_quality_status": op.quality_status,
                                                       "checks": op.quality_checks,
                                                       "raw_response": op.raw_response,
                                                       "model_call_count": op.model_call_count,
                                                       "cache_status": op.cache_status})

    image = Path(__file__).resolve().parents[1] / "docs" / "demo_local_ai" / "vision_shapes.png"
    if image.is_file():
        def vision():
            return analyze_image_operation(
                provider, image, model=cfg.ai.model_roles.get("image_analysis", model), schema=Vision,
                prompt="Укажи, виден ли красный круг и синий прямоугольник. Описывай только изображение.",
                artifact_id="vision_shapes_fixture", source_id="local_fixture",
                system="Верни только JSON по схеме.", cache=cache, force=force,
                prompt_version="v2/vision-shapes", schema_version="vision-shapes-v1",
                deadline=deadline)
        op = bounded("vision_shapes", vision)
        if op:
            values = op.structured_result or {}
            checks = {"red_circle": values.get("red_circle") is True,
                      "blue_rectangle": values.get("blue_rectangle") is True}
            result["scenarios"]["vision_shapes"]["result"]["visual_checks"] = checks
            result["scenarios"]["vision_shapes"]["status"] = (
                "success" if op.status == "success" and all(checks.values()) else "failed")

    low = bounded("output_limit", lambda: text_operation(
        provider, "Напиши развёрнутое объяснение линейной регрессии с примерами.", model=model,
        system="Отвечай по-русски.", operation_type="benchmark_output_limit", cache=None,
        force=True, num_predict_override=1, prompt_version="v1/output-limit", deadline=deadline))
    if low and low.usage and low.usage.get("done_reason") in {"length", "max_tokens"}:
        result["scenarios"]["output_limit"]["status"] = "partial"
        result["scenarios"]["output_limit"]["result"]["limit_hit"] = True
    elif low:
        result["scenarios"]["output_limit"]["result"]["limit_hit"] = False
        result["scenarios"]["output_limit"]["result"]["limit_note"] = "model did not report a length stop"

    result["ollama_request_counts"] = provider.request_counts
    result["elapsed_seconds"] = time.monotonic() - started
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("configs/local.yaml"))
    parser.add_argument("--output", type=Path, default=Path("docs/demo_local_ai/benchmark_latest.json"))
    parser.add_argument("--max-seconds", type=int, default=900)
    parser.add_argument("--force", action="store_true", help="force fresh model calls; cache is still written")
    args = parser.parse_args()
    run(args.config, args.output, max_seconds=args.max_seconds, force=args.force)
