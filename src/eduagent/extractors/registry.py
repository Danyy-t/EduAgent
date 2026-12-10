from pathlib import Path
from .base import Extractor
from .text import TextExtractor
from .office import OfficeExtractor
from .pdf import PDFExtractor
from .media import MediaExtractor

class ExtractorRegistry:
    def __init__(self):
        self.handlers: list[Extractor] = [TextExtractor(), OfficeExtractor(), PDFExtractor(), MediaExtractor()]
    def select(self, path: Path, mime: str = ""):
        ext=path.suffix.lower()
        for h in self.handlers:
            if h.supports(ext,mime): return h
        return None
