"""Access prompt templates from the source checkout or packaged runtime."""
from __future__ import annotations

from pathlib import Path


def prompt_path(*parts: str) -> Path:
    packaged = Path(__file__).resolve().parent.joinpath(*parts)
    if packaged.is_file():
        return packaged
    checkout = Path(__file__).resolve().parents[3] / "prompts" / Path(*parts)
    if checkout.is_file():
        return checkout
    return packaged
