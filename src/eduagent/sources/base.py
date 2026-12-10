from abc import ABC, abstractmethod
from pathlib import Path
from collections.abc import Iterator
from eduagent.models import SourceFile

class SourceAdapter(ABC):
    """Adapter contract for local, HTTP, and future cloud sources."""
    @abstractmethod
    def discover(self) -> Iterator[SourceFile]: ...

    @abstractmethod
    def fetch(self, item: SourceFile, destination: Path) -> Path: ...
