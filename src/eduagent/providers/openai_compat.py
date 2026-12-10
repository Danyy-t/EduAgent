import httpx
from .base import AIProvider, ProviderError

class OpenAIProvider(AIProvider):
    def __init__(self, api_key: str, base_url: str = "https://api.openai.com/v1", timeout: float = 60):
        self.api_key, self.base_url, self.timeout = api_key, base_url.rstrip("/"), timeout
    def generate(self, prompt: str, *, model: str, system: str | None = None) -> str:
        if not self.api_key: raise ProviderError("API key is required")
        messages = ([{"role":"system","content":system}] if system else []) + [{"role":"user","content":prompt}]
        try:
            r=httpx.post(self.base_url+"/chat/completions",headers={"Authorization":f"Bearer {self.api_key}"},json={"model":model,"messages":messages},timeout=self.timeout)
            r.raise_for_status(); return r.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc: raise ProviderError(f"Chat completion failed: {exc}") from exc

class OpenRouterProvider(OpenAIProvider):
    def __init__(self, api_key: str, base_url: str = "https://openrouter.ai/api/v1", timeout: float = 60):
        super().__init__(api_key, base_url, timeout)
