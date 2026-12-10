"""Input source adapters."""
from .base import SourceAdapter
from .local import LocalSourceAdapter
from .http import HttpSourceAdapter
__all__ = ["SourceAdapter", "LocalSourceAdapter", "HttpSourceAdapter"]
