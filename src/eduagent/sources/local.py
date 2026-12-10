from pathlib import Path
from collections.abc import Iterator
from eduagent.inventory import inventory_paths
from eduagent.models import SourceFile
from .base import SourceAdapter

class LocalSourceAdapter(SourceAdapter):
    def __init__(self, roots: list[str | Path], previous: dict | None = None):
        self.roots = [Path(p) for p in roots]
        self.previous = previous or {}

    def discover(self) -> Iterator[SourceFile]:
        yield from inventory_paths(self.roots, self.previous)[0]

    def fetch(self, item: SourceFile, destination: Path) -> Path:
        if item.local_path is None or not item.local_path.is_file():
            raise FileNotFoundError(item.uri)
        return item.local_path
