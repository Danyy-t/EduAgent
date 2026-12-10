"""Provider adapters. Each adapter requires credentials or an explicit local endpoint."""
from .base import AIProvider, ProviderError
from .openai_compat import OpenAIProvider, OpenRouterProvider
from .gemini import GeminiProvider
from .ollama import OllamaProvider
__all__ = ["AIProvider", "ProviderError", "OpenAIProvider", "OpenRouterProvider", "GeminiProvider", "OllamaProvider"]
