"""Local AI operations, strict response contracts, and validated content-addressed cache."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from .ai_models import AIOperationResult
from .config import AIConfig, secret_from_env
from .providers.base import ProviderError, UnsupportedCapability

IMAGE_PREPROCESS_VERSION = "pillow-exif-rgb-jpeg-v3"


def _provider_name(provider) -> str:
    return getattr(provider, "provider_name", type(provider).__name__)


def _failure_status(exc: BaseException) -> str:
    message = f"{type(exc).__name__}: {exc}".lower()
    if any(token in message for token in (
        "connecterror", "connecttimeout", "readtimeout", "overall time budget exhausted",
        "permissionerror", "filenotfounderror",
    )):
        return "unavailable"
    return "failed"


def _set_deadline(provider, deadline: float | None) -> None:
    setter = getattr(provider, "set_shared_deadline", None)
    if callable(setter):
        setter(deadline)


def _ensure_budget(provider) -> None:
    check = getattr(provider, "ensure_budget", None)
    if callable(check):
        check()


def _read_model_digest(provider, model: str) -> tuple[str | None, str | None]:
    method = getattr(provider, "model_digest", None)
    if not callable(method):
        return None, "model_digest_unavailable"
    try:
        digest = method(model)
        if not digest:
            return None, "model_digest_unavailable"
        return str(digest), None
    except Exception as exc:  # digest lookup may be unavailable; it must never be invented
        return None, f"model_digest_lookup_failed:{type(exc).__name__}"


def _model_capabilities(provider, model: str) -> tuple[list[str] | None, str | None]:
    method = getattr(provider, "model_capabilities", None)
    if not callable(method):
        return None, "model_capabilities_unavailable"
    attempts=min(3,max(1,int(getattr(provider,"max_retries",0))+1))
    for attempt in range(attempts):
        try:
            value=method(model)
            return (value,None) if value is not None else (None,"model_capabilities_not_reported")
        except Exception as exc:
            if attempt+1>=attempts:
                return None, f"model_capabilities_lookup_failed:{type(exc).__name__}"
            try:_ensure_budget(provider)
            except Exception:return None, "model_capabilities_lookup_failed:budget_exhausted"
            time.sleep(min(0.15*(attempt+1),max(0.0,getattr(provider,"deadline",time.monotonic())-time.monotonic())))


def _require_model_capability(provider, model: str, capability: str) -> None:
    """For Ollama, require server-reported model capability; provider support alone is insufficient."""
    if _provider_name(provider) != "ollama":
        return
    capabilities, diagnostic = _model_capabilities(provider, model)
    if capabilities is None:
        if diagnostic and "lookup_failed" in diagnostic:
            raise ProviderError(f"Ollama capability lookup temporarily unavailable ({diagnostic})")
        raise UnsupportedCapability(f"Ollama did not report model capabilities ({diagnostic})")
    if capability not in capabilities:
        raise UnsupportedCapability(f"Ollama model {model!r} does not declare {capability!r} capability")


def make_provider(cfg: AIConfig, provider: str | None = None):
    name = provider or cfg.provider
    if cfg.mode == "offline":
        raise ProviderError("AI offline mode forbids network calls")
    if name == "mock":
        raise ProviderError("MockProvider is test-only and cannot be selected in working mode")
    if name == "ollama":
        if cfg.mode != "local":
            raise ProviderError("Ollama requires ai.mode=local")
        from .providers.ollama import OllamaProvider
        return OllamaProvider(
            cfg.base_url or "http://127.0.0.1:11434",
            timeout=cfg.timeout_seconds,
            think=cfg.think,
            num_ctx=cfg.num_ctx,
            num_predict=min(cfg.num_predict, cfg.max_output_tokens),
            temperature=cfg.temperature,
            keep_alive=cfg.keep_alive,
            max_retries=cfg.max_retries,
            max_input_chars=cfg.max_input_chars,
            max_concurrency=cfg.max_concurrency,
            overall_budget_seconds=cfg.overall_budget_seconds,
        )
    if cfg.mode != "cloud":
        raise ProviderError("Remote providers require explicit ai.mode=cloud")
    key = secret_from_env(cfg.api_key_env)
    if not key:
        raise ProviderError(f"Missing API key environment variable: {cfg.api_key_env}")
    if name == "gemini":
        from .providers.gemini import GeminiProvider
        return GeminiProvider(key)
    if name in {"openai", "openrouter"}:
        from .providers.openai_compat import OpenAIProvider, OpenRouterProvider
        cls = OpenRouterProvider if name == "openrouter" else OpenAIProvider
        return cls(key, base_url=cfg.base_url) if cfg.base_url else cls(key)
    raise ProviderError(f"Unknown provider {name}")


def parse_structured(raw: str, schema: type[BaseModel]):
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("Provider returned no JSON object")
    return schema.model_validate(json.loads(text[start:end + 1]))


def _operation_id(key: str | None, raw: str, operation_type: str) -> str:
    return hashlib.sha256(f"{key or ''}:{operation_type}:{raw}".encode("utf-8", errors="replace")).hexdigest()[:20]


def _ollama_metrics(response: dict[str, Any]) -> dict[str, Any]:
    """Preserve Ollama counters; expose generation rate only when it is meaningful."""
    usage: dict[str, Any] = {
        key: response[key]
        for key in ("prompt_eval_count", "eval_count", "done_reason")
        if key in response
    }
    for source, target in (
        ("total_duration", "total_duration_seconds"),
        ("load_duration", "load_duration_seconds"),
        ("prompt_eval_duration", "prompt_eval_duration_seconds"),
        ("eval_duration", "eval_duration_seconds"),
    ):
        if source in response:
            usage[target] = response[source] / 1_000_000_000
    eval_duration = response.get("eval_duration")
    eval_count = response.get("eval_count")
    if (
        isinstance(eval_duration, (int, float)) and eval_duration >= 20_000_000
        and isinstance(eval_count, int) and eval_count >= 2
        and response.get("done_reason") not in {"length", "max_tokens"}
    ):
        usage["tokens_per_second"] = eval_count / (eval_duration / 1_000_000_000)
        usage["tokens_per_second_applicable"] = True
    elif eval_count is not None or eval_duration is not None:
        usage["tokens_per_second_applicable"] = False
        usage["tokens_per_second_note"] = "insufficient generation duration/tokens or partial output"
    return usage


class AIOperationCache:
    """Atomic cache of structurally validated model responses, never accepted semantic records."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.last_miss_reason: str | None = None

    @staticmethod
    def key(payload: dict[str, Any]) -> str:
        packed = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(packed).hexdigest()

    def get(
        self,
        key: str,
        *,
        schema: type[BaseModel] | None = None,
        provider: str | None = None,
        model: str | None = None,
        model_digest: str | None = None,
        prompt_version: str | None = None,
        schema_version: str | None = None,
    ) -> dict[str, Any] | None:
        path = self.path / f"{key}.json"
        self.last_miss_reason = "cache_not_found"
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                self.last_miss_reason = "deserialization_error"
                return None
            if raw.get("cache_key") != key:
                self.last_miss_reason = "key_mismatch"
                return None
            record = dict(raw)
            record.pop("cache_key", None)
            result = AIOperationResult.model_validate(record)
            if result.status != "success":
                self.last_miss_reason = "invalid_result_status"
                return None
            if result.quality_status == "failed":
                self.last_miss_reason = "quality_validation_failed"
                return None
            if provider is not None and result.provider != provider:
                self.last_miss_reason = "provider_mismatch"
                return None
            if model is not None and result.model != model:
                self.last_miss_reason = "model_mismatch"
                return None
            if model_digest is not None and result.model_digest != model_digest:
                self.last_miss_reason = "model_digest_mismatch"
                return None
            if prompt_version is not None and result.prompt_version != prompt_version:
                self.last_miss_reason = "prompt_version_mismatch"
                return None
            if schema_version is not None and result.schema_version != schema_version:
                self.last_miss_reason = "schema_mismatch"
                return None
            if schema is not None:
                if result.structured_result is None:
                    self.last_miss_reason = "schema_mismatch"
                    return None
                schema.model_validate(result.structured_result)
            self.last_miss_reason = None
            return result.model_dump(mode="json")
        except ValidationError:
            self.last_miss_reason = "deserialization_error"
            return None
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.last_miss_reason = "cache_read_error"
            return None

    def put(self, key: str, result: AIOperationResult) -> None:
        if result.status != "success" or result.quality_status == "failed":
            return
        self.path.mkdir(parents=True, exist_ok=True)
        destination = self.path / f"{key}.json"
        temporary = self.path / f"{key}.{uuid.uuid4().hex}.tmp"
        payload = result.model_dump(mode="json")
        payload["cache_key"] = key
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _cache_key(
    *, operation: str, provider: str, model: str, model_digest: str | None,
    prompt: str, system: str, prompt_version: str, schema_version: str,
    schema_json: dict[str, Any] | None, generation: dict[str, Any], context: dict[str, Any],
) -> str:
    return AIOperationCache.key({
        "operation": operation,
        "provider": provider,
        "model": model,
        "model_digest": model_digest,
        "input_text": prompt,
        "system": system,
        "prompt_version": prompt_version,
        "schema_version": schema_version,
        "schema": schema_json,
        "generation": generation,
        "context": context,
    })


def _cache_allowed(provider, digest: str | None) -> bool:
    # A local model whose digest cannot be established may have changed behind the same tag.
    return _provider_name(provider) != "ollama" or digest is not None


def _cached_result(
    cache: AIOperationCache, key: str, *, schema: type[BaseModel] | None,
    provider: str, model: str, digest: str | None, prompt_version: str, schema_version: str,
    started: float, material_id: str | None, source_ids: list[str], artifact_ids: list[str],
    provenance: dict[str, Any],
) -> AIOperationResult | None:
    read_started = time.perf_counter()
    hit = cache.get(key, schema=schema, provider=provider, model=model, model_digest=digest,
                    prompt_version=prompt_version, schema_version=schema_version)
    if hit is None:
        return None
    result = AIOperationResult.model_validate(hit)
    read_duration = time.perf_counter() - read_started
    return result.model_copy(update={
        "material_id": material_id,
        "source_ids": source_ids,
        "artifact_ids": artifact_ids,
        "provenance": provenance,
        "cache_status": "hit",
        "cache_key": key,
        "duration_seconds": time.perf_counter() - started,
        "cache_read_duration_seconds": read_duration,
        "model_call_count": 0,
        "usage_is_historical": True,
    })


def _failure_result(
    *, operation_type: str, provider: str, model: str, prompt_version: str, schema_version: str,
    exc: BaseException, started: float, material_id: str | None = None,
    source_ids: list[str] | None = None, artifact_ids: list[str] | None = None,
    provenance: dict[str, Any] | None = None, model_digest: str | None = None,
    raw_response: str | None = None, usage: dict[str, Any] | None = None,
    diagnostics: list[dict[str, Any]] | None = None, warnings: list[str] | None = None,
    operation_id: str | None = None,
) -> AIOperationResult:
    return AIOperationResult(
        operation_id=operation_id or _operation_id(None, raw_response or str(exc), operation_type),
        operation_type=operation_type,
        material_id=material_id,
        source_ids=source_ids or [],
        artifact_ids=artifact_ids or [],
        provider=provider,
        model=model,
        model_digest=model_digest,
        prompt_version=prompt_version,
        schema_version=schema_version,
        status=_failure_status(exc),
        raw_response=raw_response,
        duration_seconds=time.perf_counter() - started,
        model_duration_seconds=time.perf_counter() - started if diagnostics else None,
        model_call_count=len(diagnostics or []),
        usage=usage,
        attempt_diagnostics=diagnostics or [],
        warnings=warnings or [],
        errors=[f"{type(exc).__name__}: {exc}"],
        provenance=provenance or {},
    )


def _vision_error(
    *, provider, model: str, artifact_id: str, source_id: str, path: Path,
    exc: BaseException, started: float, digest: str | None = None,
    model_digest: str | None = None, provenance: dict[str, Any] | None = None,
    raw_response: str | None = None, usage: dict[str, Any] | None = None,
    diagnostics: list[dict[str, Any]] | None = None, failure_stage: str = "preparation",
    structural_validation_status: str = "not_evaluated",
    prompt_version: str = "v1", schema_version: str = "1",
) -> AIOperationResult:
    result=_failure_result(
        operation_type="image_analysis", provider=_provider_name(provider), model=model,
        prompt_version=prompt_version, schema_version=schema_version, exc=exc, started=started,
        source_ids=[source_id], artifact_ids=[artifact_id], model_digest=model_digest,
        provenance=provenance or {"artifact_id": artifact_id, "source_id": source_id,
                                  "sha256": digest, "original_path": str(path)},
        raw_response=raw_response, usage=usage, diagnostics=diagnostics,
    )
    return result.model_copy(update={
        "failure_stage":failure_stage,
        "model_duration_seconds":(usage or {}).get("total_duration_seconds"),
        "model_call_count":len(diagnostics or []),
        "structural_validation_status":structural_validation_status,
    })


def analyze_image_operation(
    provider, image_path: Path, *, model: str, schema: type[BaseModel], prompt: str,
    artifact_id: str, source_id: str, system: str,
    cache: AIOperationCache | None = None, max_edge: int = 1600,
    max_bytes: int = 12_000_000, max_pixels: int = 40_000_000,
    expected_sha256: str | None = None, force: bool = False,
    prompt_version: str = "v1", schema_version: str = "1",
    deadline: float | None = None,
) -> AIOperationResult:
    started = time.perf_counter()
    path = Path(image_path)
    digest = None
    model_digest = None
    raw_response = None
    usage: dict[str, Any] | None = None
    diagnostics: list[dict[str, Any]] = []
    failure_stage = "image_preparation"
    structural_validation_status="not_evaluated"
    provenance: dict[str, Any] = {"artifact_id": artifact_id, "source_id": source_id,
                                  "original_path": str(path)}
    warnings: list[str] = []
    _set_deadline(provider, deadline)
    try:
        file_size = path.stat().st_size
        if file_size > max_bytes:
            raise ValueError(f"Image exceeds byte limit ({file_size} > {max_bytes})")
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError(f"Image exceeds byte limit ({len(raw)} > {max_bytes})")
        digest = hashlib.sha256(raw).hexdigest()
        if expected_sha256 and digest != expected_sha256:
            raise ValueError("Image artifact SHA-256 mismatch")

        from PIL import Image,ImageOps
        with Image.open(io.BytesIO(raw)) as original:
            if original.format not in {"PNG", "JPEG", "WEBP", "BMP", "TIFF", "GIF"}:
                raise ValueError(f"Unsupported image format: {original.format}")
            if original.width * original.height > max_pixels:
                raise ValueError(f"Image exceeds pixel limit ({original.width * original.height} > {max_pixels})")
            original.load()
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((max_edge, max_edge))
            prepared_stream = io.BytesIO()
            image.save(prepared_stream, format="JPEG", quality=90, optimize=True)
            prepared = prepared_stream.getvalue()
        failure_stage="capability_check"
        provider.require("analyze_images", model)
        _require_model_capability(provider, model, "vision")
        model_digest, digest_warning = _read_model_digest(provider, model)
        if digest_warning:
            warnings.append(digest_warning)
        provenance = {"artifact_id": artifact_id, "source_id": source_id,
                      "sha256": digest, "original_path": str(path),
                      "preprocess_version": IMAGE_PREPROCESS_VERSION}
        generation = {key: getattr(provider, key, None) for key in
                      ("think", "num_ctx", "num_predict", "temperature", "keep_alive")}
        context = {
            "artifact_sha256": digest,
            "preprocess_version": IMAGE_PREPROCESS_VERSION,
            "max_edge": max_edge,
            "max_bytes": max_bytes,
            "max_pixels": max_pixels,
            "jpeg_quality": 90,
            "jpeg_optimize": True,
        }
        key = _cache_key(
            operation="image_analysis", provider=_provider_name(provider), model=model,
            model_digest=model_digest, prompt=prompt, system=system,
            prompt_version=prompt_version, schema_version=schema_version,
            schema_json=schema.model_json_schema(), generation=generation, context=context,
        )
        cache_enabled = cache is not None and _cache_allowed(provider, model_digest)
        if cache is not None and not cache_enabled:
            warnings.append("ai_cache_bypassed:model_digest_unavailable")
        if cache_enabled and not force:
            hit = _cached_result(
                cache, key, schema=schema, provider=_provider_name(provider), model=model,
                digest=model_digest, prompt_version=prompt_version, schema_version=schema_version,
                started=started, material_id=None, source_ids=[source_id],
                artifact_ids=[artifact_id], provenance=provenance,
            )
            if hit is not None:
                return hit
            if cache.last_miss_reason:
                warnings.append(f"ai_cache_miss:{cache.last_miss_reason}")

        failure_stage="model_request"
        _ensure_budget(provider)
        response = provider.analyze_images(
            prompt, model=model, images=[prepared], system=system,
            schema=schema.model_json_schema(),
        )
        raw_response = response.get("message", {}).get("content", "")
        usage = _ollama_metrics(response)
        diagnostics.append({"attempt":1,"done":response.get("done"),
                            "done_reason":response.get("done_reason"),"model_request_returned":True})
        failure_stage="response_validation"
        if response.get("done") is not True:
            raise ValueError(f"Incomplete vision response (done={response.get('done')}, done_reason={response.get('done_reason')})")
        if response.get("done_reason") in {"length", "max_tokens"}:
            raise ValueError(f"Vision response truncated (done_reason={response.get('done_reason')})")
        structural_validation_status="failed"
        parsed = parse_structured(raw_response, schema)
        structural_validation_status="passed"
        model_digest = response.get("model_digest") or model_digest
        model_duration = usage.get("total_duration_seconds")
        result = AIOperationResult(
            operation_id=_operation_id(key, raw_response, "image_analysis"),
            operation_type="image_analysis", source_ids=[source_id], artifact_ids=[artifact_id],
            provider=_provider_name(provider), model=model, model_digest=model_digest,
            prompt_version=prompt_version, schema_version=schema_version, status="success",
            structured_result=parsed.model_dump(mode="json"), raw_response=raw_response,
            duration_seconds=time.perf_counter() - started,
            model_duration_seconds=model_duration, model_call_count=1, usage=usage,
            attempt_diagnostics=diagnostics,structural_validation_status="passed",
            warnings=warnings, provenance=provenance, cache_key=key if cache_enabled else None,
        )
        if cache_enabled:
            cache.put(key, result)
            result = result.model_copy(update={"cache_status": "miss"})
        return result
    except Exception as exc:
        return _vision_error(
            provider=provider, model=model, artifact_id=artifact_id, source_id=source_id,
            path=path, exc=exc, started=started, digest=digest,
            model_digest=model_digest, provenance=provenance,
            raw_response=raw_response,usage=usage,diagnostics=diagnostics,
            failure_stage=failure_stage,
            structural_validation_status=structural_validation_status,
            prompt_version=prompt_version, schema_version=schema_version,
        )


def text_operation(
    provider, prompt: str, *, model: str, system: str, operation_type: str = "text_generation",
    cache: AIOperationCache | None = None, cache_context: dict[str, Any] | None = None,
    material_id: str | None = None, source_ids: list[str] | None = None,
    artifact_ids: list[str] | None = None, provenance: dict[str, Any] | None = None,
    force: bool = False, num_predict_override: int | None = None,
    prompt_version: str = "v1", schema_version: str = "1",
    deadline: float | None = None,
) -> AIOperationResult:
    started = time.perf_counter()
    source_ids, artifact_ids, provenance = source_ids or [], artifact_ids or [], provenance or {}
    warnings: list[str] = []
    _set_deadline(provider, deadline)
    model_digest, digest_warning = _read_model_digest(provider, model)
    if digest_warning:
        warnings.append(digest_warning)
    effective_options = {"num_predict": num_predict_override or getattr(provider, "num_predict", None)}
    generation = {key: getattr(provider, key, None) for key in
                  ("think", "num_ctx", "num_predict", "temperature", "keep_alive")}
    generation["effective_options"] = effective_options
    key = _cache_key(
        operation=operation_type, provider=_provider_name(provider), model=model,
        model_digest=model_digest, prompt=prompt, system=system,
        prompt_version=prompt_version, schema_version=schema_version,
        schema_json=None, generation=generation, context=cache_context or {},
    )
    cache_enabled = cache is not None and _cache_allowed(provider, model_digest)
    if cache is not None and not cache_enabled:
        warnings.append("ai_cache_bypassed:model_digest_unavailable")
    class TextPayload(BaseModel):
        text: str
    if cache_enabled and not force:
        hit = _cached_result(
            cache, key, schema=TextPayload, provider=_provider_name(provider), model=model,
            digest=model_digest, prompt_version=prompt_version, schema_version=schema_version,
            started=started, material_id=material_id, source_ids=source_ids,
            artifact_ids=artifact_ids, provenance=provenance,
        )
        if hit is not None:
            return hit
        if cache.last_miss_reason:
            warnings.append(f"ai_cache_miss:{cache.last_miss_reason}")
    raw_response = ""
    diagnostics: list[dict[str, Any]] = []
    usage: dict[str, Any] | None = None
    try:
        provider.require("generate_text", model)
        _ensure_budget(provider)
        if callable(getattr(provider, "_chat", None)):
            response = provider._chat(
                prompt, model=model, system=system,
                options=(effective_options if num_predict_override else None),
            )
            raw_response = response.get("message", {}).get("content", "")
            usage = _ollama_metrics(response)
            done = response.get("done") is True
            truncated = response.get("done_reason") in {"length", "max_tokens"}
            status = "failed" if not done else ("partial" if truncated else "success")
            diagnostics.append({"attempt": 1, "status": status, "done": done,
                                "done_reason": response.get("done_reason")})
        else:
            raw_response = provider.generate_text(prompt, model=model, system=system)
            status = "success"
            diagnostics.append({"attempt": 1, "status": status})
        errors = []
        if status == "partial":
            errors.append(f"Output truncated; done_reason={response.get('done_reason')}")
        elif status == "failed":
            errors.append(f"Incomplete response; done_reason={response.get('done_reason')}")
        result = AIOperationResult(
            operation_id=_operation_id(key, raw_response, operation_type),
            operation_type=operation_type, material_id=material_id, source_ids=source_ids,
            artifact_ids=artifact_ids, provider=_provider_name(provider), model=model,
            model_digest=response.get("model_digest") or model_digest if callable(getattr(provider, "_chat", None)) else model_digest,
            prompt_version=prompt_version, schema_version=schema_version, status=status,
            structured_result={"text": raw_response}, raw_response=raw_response,
            duration_seconds=time.perf_counter() - started,
            model_duration_seconds=(usage or {}).get("total_duration_seconds"),
            model_call_count=1, usage=usage, attempt_diagnostics=diagnostics,
            warnings=warnings, errors=errors, provenance=provenance,
            partial=status == "partial", cache_key=key if cache_enabled else None,
        )
        if cache_enabled and result.status == "success":
            cache.put(key, result)
            result = result.model_copy(update={"cache_status": "miss"})
        return result
    except Exception as exc:
        return _failure_result(
            operation_type=operation_type, provider=_provider_name(provider), model=model,
            prompt_version=prompt_version, schema_version=schema_version, exc=exc,
            started=started, material_id=material_id, source_ids=source_ids,
            artifact_ids=artifact_ids, provenance=provenance, model_digest=model_digest,
            raw_response=raw_response or None, usage=usage, diagnostics=diagnostics,
            warnings=warnings, operation_id=_operation_id(key, raw_response, operation_type),
        )


def structured_operation(
    provider, prompt: str, *, model: str, schema: type[BaseModel], system: str,
    operation_type: str, cache: AIOperationCache | None = None,
    cache_context: dict[str, Any] | None = None, material_id: str | None = None,
    source_ids: list[str] | None = None, artifact_ids: list[str] | None = None,
    provenance: dict[str, Any] | None = None, force: bool = False,
    prompt_version: str = "v1", schema_version: str = "1",
    deadline: float | None = None, quality_validator=None,
    quality_version: str | None = None,
) -> AIOperationResult:
    started = time.perf_counter()
    source_ids, artifact_ids, provenance = source_ids or [], artifact_ids or [], provenance or {}
    warnings: list[str] = []
    raw_response = ""
    usage: dict[str, Any] | None = None
    diagnostics: list[dict[str, Any]] = []
    model_digest = None
    cache_key = None
    _set_deadline(provider, deadline)
    try:
        provider.require("generate_structured", model)
        _require_model_capability(provider, model, "completion")
        model_digest, digest_warning = _read_model_digest(provider, model)
        if digest_warning:
            warnings.append(digest_warning)
        generation = {key: getattr(provider, key, None) for key in
                      ("think", "num_ctx", "num_predict", "temperature", "keep_alive", "max_retries")}
        cache_key = _cache_key(
            operation=operation_type, provider=_provider_name(provider), model=model,
            model_digest=model_digest, prompt=prompt, system=system,
            prompt_version=prompt_version, schema_version=schema_version,
            schema_json=schema.model_json_schema(), generation=generation,
            context={**(cache_context or {}), "quality_version": quality_version},
        )
        quality_cache_safe = quality_validator is None or bool(quality_version)
        cache_enabled = cache is not None and _cache_allowed(provider, model_digest) and quality_cache_safe
        if cache is not None and not cache_enabled:
            reason = "quality_version_unavailable" if not quality_cache_safe else "model_digest_unavailable"
            warnings.append(f"ai_cache_bypassed:{reason}")
        if cache_enabled and not force:
            hit = _cached_result(
                cache, cache_key, schema=schema, provider=_provider_name(provider), model=model,
                digest=model_digest, prompt_version=prompt_version, schema_version=schema_version,
                started=started, material_id=material_id, source_ids=source_ids,
                artifact_ids=artifact_ids, provenance=provenance,
            )
            if hit is not None:
                return hit
            if cache.last_miss_reason:
                warnings.append(f"ai_cache_miss:{cache.last_miss_reason}")
        max_attempts = min(9, max(1, getattr(provider, "max_retries", 1) + 1))
        validation_errors: list[str] = []
        for attempt in range(max_attempts):
            _ensure_budget(provider)
            request_prompt = prompt
            if attempt:
                request_prompt += "\nПредыдущий ответ не прошёл проверку. Исправь только формат/поля по схеме и верни JSON."
            options: dict[str, Any] = {}
            if attempt and validation_errors and "done_reason=length" in validation_errors[-1]:
                base = int(getattr(provider, "num_predict", 0))
                context_limit = int(getattr(provider, "num_ctx", base * 2 or 4096))
                if base:
                    options["num_predict"] = min(base * 2, context_limit)
            attempt_started = time.perf_counter()
            try:
                response = provider.generate_structured(
                    request_prompt, model=model, schema=schema.model_json_schema(),
                    system=system, options=options,
                )
                raw_response = response.get("message", {}).get("content", "")
                usage = _ollama_metrics(response)
                response_digest = response.get("model_digest") or model_digest
                if response.get("done") is not True:
                    raise ValueError(f"Incomplete model response (done={response.get('done')}, done_reason={response.get('done_reason')})")
                if response.get("done_reason") in {"length", "max_tokens"}:
                    raise ValueError(f"Model response truncated at output limit (done_reason={response.get('done_reason')})")
                parsed = parse_structured(raw_response, schema)
                diagnostics.append({"attempt": attempt + 1, "status": "structurally_valid",
                                    "done_reason": response.get("done_reason"),
                                    "attempt_duration_seconds": time.perf_counter() - attempt_started})
                model_duration = (usage or {}).get("total_duration_seconds")
                result = AIOperationResult(
                    operation_id=_operation_id(cache_key, raw_response, operation_type),
                    operation_type=operation_type, material_id=material_id, source_ids=source_ids,
                    artifact_ids=artifact_ids, provider=_provider_name(provider), model=model,
                    model_digest=response_digest, prompt_version=prompt_version,
                    schema_version=schema_version, status="success",
                    structured_result=parsed.model_dump(mode="json"), raw_response=raw_response,
                    duration_seconds=time.perf_counter() - started,
                    model_duration_seconds=model_duration, model_call_count=attempt + 1,
                    usage=usage, warnings=warnings, attempt_diagnostics=diagnostics,
                    provenance=provenance, cache_key=cache_key if cache_enabled else None,
                    structural_validation_status="passed",
                )
                if quality_validator is not None:
                    checks = quality_validator(parsed)
                    passed = bool(checks) and all(value is True for value in checks.values())
                    result = result.model_copy(update={
                        "quality_status": "passed" if passed else "failed",
                        "quality_checks": checks,
                        "status": "success" if passed else "partial",
                        "partial": not passed,
                        "warnings": result.warnings + ([] if passed else ["semantic_quality_checks_failed"]),
                    })
                if cache_enabled:
                    if result.quality_status != "failed":
                        cache.put(cache_key, result)
                    result = result.model_copy(update={"cache_status": "miss"})
                return result
            except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                error = f"{type(exc).__name__}: {exc}"
                validation_errors.append(error)
                diagnostics.append({"attempt": attempt + 1, "status": "rejected",
                                    "error": error, "attempt_duration_seconds": time.perf_counter() - attempt_started})
        failure = ValueError("All structured-response attempts failed validation")
        return _failure_result(
            operation_type=operation_type, provider=_provider_name(provider), model=model,
            prompt_version=prompt_version, schema_version=schema_version, exc=failure,
            started=started, material_id=material_id, source_ids=source_ids,
            artifact_ids=artifact_ids, provenance=provenance, model_digest=model_digest,
            raw_response=raw_response or None, usage=usage, diagnostics=diagnostics,
            warnings=warnings,
            operation_id=_operation_id(cache_key, raw_response, operation_type),
        ).model_copy(update={
            "errors": validation_errors or ["All structured-response attempts failed validation"],
            "structural_validation_status": "failed" if validation_errors else "not_evaluated",
        })
    except Exception as exc:
        return _failure_result(
            operation_type=operation_type, provider=_provider_name(provider), model=model,
            prompt_version=prompt_version, schema_version=schema_version, exc=exc,
            started=started, material_id=material_id, source_ids=source_ids,
            artifact_ids=artifact_ids, provenance=provenance, model_digest=model_digest,
            raw_response=raw_response or None, usage=usage, diagnostics=diagnostics,
            warnings=warnings, operation_id=_operation_id(cache_key, raw_response, operation_type),
        )
