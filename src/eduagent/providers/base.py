from abc import ABC, abstractmethod
from dataclasses import dataclass
class ProviderError(RuntimeError): pass
class UnsupportedCapability(ProviderError): pass
@dataclass(frozen=True)
class Capabilities:
    generate_text: bool=True
    generate_structured: bool=False
    analyze_images: bool=False
    transcribe_audio: bool=False
    embeddings: bool=False
class AIProvider(ABC):
    capabilities=Capabilities()
    @abstractmethod
    def generate(self, prompt: str, *, model: str, system: str | None = None) -> str: ...
    def generate_text(self,prompt:str,*,model:str,system:str|None=None)->str:return self.generate(prompt,model=model,system=system)
    def require(self,capability:str,model:str):
        if not getattr(self.capabilities,capability,False):raise UnsupportedCapability(f'{type(self).__name__} does not declare capability {capability!r} for {model!r}')
