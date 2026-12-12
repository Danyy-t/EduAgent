"""Write a per-file hash manifest for native files in the active Python environment."""
from __future__ import annotations

import hashlib
import platform
import sys
import sysconfig
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SITE = Path(sysconfig.get_paths()["purelib"]).resolve()
TARGET = ROOT / "docs/NATIVE_RUNTIME_MANIFEST.md"


def build() -> str:
    paths = sorted(
        (path for path in SITE.rglob("*") if path.is_file() and path.suffix.casefold() in {".dll", ".pyd"}),
        key=lambda item: item.as_posix().casefold(),
    )
    rows = []
    total_bytes = 0
    for path in paths:
        size = path.stat().st_size
        total_bytes += size
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rows.append(f"| `{path.relative_to(SITE).as_posix()}` | {size:,} | `{digest}` |")
    return "\n".join([
        "# Native runtime file manifest",
        "",
        f"Captured from the active Python environment: CPython {platform.python_version()}, {platform.architecture()[0]}, {platform.system()} {platform.machine()}. The files below are installed wheel contents, not a standalone distribution. The manifest contains {len(paths)} DLL/PYD files ({total_bytes:,} bytes) with SHA-256 values.",
        "",
        "This is an inventory for packaging checks, not a license grant or a statement that redistribution has been approved. External executables (Ollama, FFmpeg/FFprobe and Tesseract), language data, ASR model files and the Ollama model are not stored under `site-packages` and are not listed here.",
        "",
        "| Relative path in site-packages | Bytes | SHA-256 |",
        "|---|---:|---|",
        *rows,
        "",
    ])


if __name__ == "__main__":
    TARGET.write_text(build(), encoding="utf-8")
    print(f"Wrote {TARGET.relative_to(ROOT)}")
