"""Local-only Ollama HTTP adapter. It never follows redirects or uses env proxies."""
from __future__ import annotations

import base64
import io
import threading
import time
import ipaddress
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .base import AIProvider, Capabilities, ProviderError


def _validate_loopback(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ProviderError("Ollama URL must use http and have a hostname")
    try:
        loopback = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        loopback = parsed.hostname.lower() == "localhost"
    if not loopback:
        raise ProviderError("Ollama provider only permits loopback URLs")
    if parsed.username or parsed.password:
        raise ProviderError("Credentials are not allowed in local Ollama URL")
    return url.rstrip("/")


class OllamaProvider(AIProvider):
    provider_name = "ollama"
    capabilities = Capabilities(generate_text=True, generate_structured=True, analyze_images=True)

    def __init__(self, base_url: str = "http://127.0.0.1:11434", timeout: float = 120,
                 *, think: bool = False, num_ctx: int = 4096, num_predict: int = 512,
                 temperature: float = 0, keep_alive: str = "10m", max_retries: int = 1,
                 max_input_chars: int = 12000, max_concurrency: int = 1,
                 overall_budget_seconds: int = 6600, deadline: float | None = None, transport=None):
        self.base_url = _validate_loopback(base_url)
        self.timeout = timeout
        self.think, self.num_ctx, self.num_predict = think, num_ctx, num_predict
        self.temperature, self.keep_alive, self.max_retries = temperature, keep_alive, max_retries
        self.max_input_chars=max_input_chars
        self.overall_deadline=min(deadline, time.monotonic()+overall_budget_seconds) if deadline is not None else time.monotonic()+overall_budget_seconds
        self.deadline=self.overall_deadline
        self._semaphore=threading.BoundedSemaphore(max_concurrency)
        self.request_counts = {}
        self.client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False, transport=transport)

    def _request(self, method: str, endpoint: str, **kwargs):
        counter=f"{method} {endpoint}"
        self.request_counts[counter]=self.request_counts.get(counter,0)+1
        acquired=False
        try:
            remaining=self.deadline-time.monotonic()
            if remaining<=0:raise ProviderError("Local AI overall time budget exhausted")
            acquired=self._semaphore.acquire(timeout=remaining)
            if not acquired:raise ProviderError("Local AI overall time budget exhausted while waiting for concurrency slot")
            # Semaphore wait is part of the shared operation budget.
            remaining=self.deadline-time.monotonic()
            if remaining<=0:raise ProviderError("Local AI overall time budget exhausted while waiting for concurrency slot")
            response = self.client.request(method, self.base_url + endpoint, timeout=min(self.timeout,remaining), **kwargs)
            if 300 <= response.status_code < 400:
                raise ProviderError(f"Ollama refused HTTP redirect ({response.status_code})")
            response.raise_for_status()
            return response.json()
        except ProviderError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"Local Ollama {endpoint} request failed: {type(exc).__name__}: {exc}") from exc
        finally:
            if acquired:self._semaphore.release()

    def set_shared_deadline(self, deadline: float | None) -> None:
        # A per-operation/material deadline must not permanently shrink the shared
        # provider budget for later materials. Each synchronous operation replaces
        # this active limit while remaining bounded by the overall run deadline.
        self.deadline=self.overall_deadline if deadline is None else min(self.overall_deadline,deadline)

    def ensure_budget(self) -> None:
        if time.monotonic()>=self.deadline:raise ProviderError("Local AI overall time budget exhausted")

    def version(self) -> dict:
        return self._request("GET", "/api/version")

    def tags(self) -> dict:
        return self._request("GET", "/api/tags")

    def models(self) -> list[str]:
        return [item.get("name", "") for item in self.tags().get("models", []) if item.get("name")]

    def has_model(self, model: str) -> bool:
        return model in self.models()

    @staticmethod
    def is_cloud_model(model: str) -> bool:
        return model.lower().endswith(":cloud") or "-cloud" in model.lower()

    def show(self, model: str) -> dict:
        if not self.has_model(model):
            raise ProviderError(f"Ollama model is not installed: {model}")
        return self._request("POST", "/api/show", json={"model": model})

    def model_capabilities(self, model: str, details: dict | None = None) -> list[str] | None:
        data = details if details is not None else self.show(model)
        value=data.get("capabilities")
        return list(value) if isinstance(value,list) else None

    def model_digest(self, model: str) -> str | None:
        return next((item.get("digest") for item in self.tags().get("models", [])
                     if item.get("name") == model and item.get("digest")), None)

    def _chat(self, prompt: str, *, model: str, system: str | None = None,
              schema: dict | str | None = None, images: list[str] | None = None,
              options: dict | None = None) -> dict:
        if self.is_cloud_model(model):
            raise ProviderError("Cloud Ollama models are forbidden in local-only mode")
        if len(prompt)>self.max_input_chars or len(system or "")>self.max_input_chars:
            raise ProviderError(f"Prompt exceeds local configured character limit ({self.max_input_chars})")
        messages = ([{"role": "system", "content": system}] if system else [])
        message = {"role": "user", "content": prompt}
        if images:
            message["images"] = images
        messages.append(message)
        payload = {"model": model, "messages": messages, "stream": False,
                   "think": self.think, "keep_alive": self.keep_alive,
                   "options": {"num_ctx": self.num_ctx, "num_predict": self.num_predict,
                               "temperature": self.temperature} | (options or {})}
        if schema is not None:
            payload["format"] = schema
        result = self._request("POST", "/api/chat", json=payload)
        if not isinstance(result.get("message"), dict) or not isinstance(result["message"].get("content"), str):
            raise ProviderError("Ollama returned no message content")
        return result

    def generate(self, prompt: str, *, model: str, system: str | None = None) -> str:
        result = self._chat(prompt, model=model, system=system)
        if result.get("done") is not True:
            raise ProviderError("Ollama text response is incomplete")
        return result["message"]["content"]

    def generate_structured(self, prompt: str, *, model: str, schema: dict,
                            system: str | None = None, options: dict | None = None) -> dict:
        return self._chat(prompt, model=model, system=system, schema=schema, options=options)

    def analyze_images(self, prompt: str, *, model: str, images: list[Path | str | bytes],
                       system: str | None = None, schema: dict | None = None) -> dict:
        encoded = []
        for item in images:
            if isinstance(item, bytes): raw=item
            else:
                path = Path(item)
                if not path.is_file():
                    raise ProviderError(f"Image artifact does not exist: {path}")
                raw=path.read_bytes()
            encoded.append(base64.b64encode(raw).decode("ascii"))
        return self._chat(prompt, model=model, system=system, schema=schema, images=encoded)
