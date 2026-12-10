from abc import ABC, abstractmethod
from pathlib import Path
from eduagent.models import ExtractedContent, SourceFile

class Extractor(ABC):
    name = "base"
    version = "1"
    @abstractmethod
    def extract(self, source: SourceFile, path: Path, output_dir: Path, options: dict) -> ExtractedContent: ...
