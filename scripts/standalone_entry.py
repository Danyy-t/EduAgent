"""PyInstaller entry point; the executable filename selects an existing command."""
from __future__ import annotations

import sys
from pathlib import Path

from eduagent.entrypoints import _run

name = Path(sys.argv[0]).stem.casefold()
if name.startswith("eduagent-"):
    name = name[len("eduagent-"):]
_run(name.replace("-", "_"))
