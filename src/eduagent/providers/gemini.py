import httpx
from .base import AIProvider, ProviderError
class GeminiProvider(AIProvider):
    def __init__(self, api_key: str, timeout: float = 60): self.api_key,self.timeout=api_key,timeout
    def generate(self, prompt: str, *, model: str, system: str | None = None) -> str:
        if not self.api_key: raise ProviderError("API key is required")
        contents=([{"role":"user","parts":[{"text":system}]}] if system else []) + [{"role":"user","parts":[{"text":prompt}]}]
        url=f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            r=httpx.post(url,headers={"x-goog-api-key":self.api_key},json={"contents":contents},timeout=self.timeout); r.raise_for_status()
            return r.json()["candidates"][0]["content"]["parts"][0]["text"]
        except (httpx.HTTPError,KeyError,IndexError,ValueError) as exc: raise ProviderError(f"Gemini request failed: {exc}") from exc
