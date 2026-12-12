"""Independent command entry points for the agents already implemented in EduAgent."""
from __future__ import annotations

import sys
from pathlib import Path

from typer.main import get_command

from .cli import app


_COMMANDS = {
    "inventory": ("inventory",),
    "doctor": ("doctor",),
    "extract": ("extract",),
    "group": ("group",),
    "prepare": ("prepare",),
    "enrich": ("enrich",),
    "analyze": ("analyze",),
    "moderate": ("moderate",),
    "policy": ("moderation", "policy"),
    "sync": ("sync",),
    "config_validate": ("config", "validate"),
    "db_doctor": ("db", "doctor"),
    "db_init": ("db", "init"),
    "db_status": ("db", "status"),
    "db_export": ("db", "export"),
    "db_export_approved": ("db", "export-approved"),
    "db_import": ("db", "import"),
    "ai_doctor": ("ai", "doctor"),
    "education_features": ("education", "features"),
    "education_graph": ("education", "graph"),
    "education_gaps": ("education", "gaps"),
    "education_generate": ("education", "generate"),
}


def _run(name: str) -> None:
    try:
        command = _COMMANDS[name]
    except KeyError as exc:
        raise SystemExit(f"Unknown EduAgent entry point: {name}") from exc
    target = get_command(app)
    for part in command[:-1]:
        target = target.commands[part]
    target = target.commands[command[-1]]
    target.main(args=sys.argv[1:], prog_name=f"eduagent-{name.replace('_', '-')}")


def inventory(): _run("inventory")
def doctor(): _run("doctor")
def extract(): _run("extract")
def group(): _run("group")
def prepare(): _run("prepare")
def enrich(): _run("enrich")
def analyze(): _run("analyze")
def moderate(): _run("moderate")
def policy(): _run("policy")
def sync(): _run("sync")
def config_validate(): _run("config_validate")
def db_doctor(): _run("db_doctor")
def db_init(): _run("db_init")
def db_status(): _run("db_status")
def db_export(): _run("db_export")
def db_export_approved(): _run("db_export_approved")
def db_import(): _run("db_import")
def ai_doctor(): _run("ai_doctor")
def education_features(): _run("education_features")
def education_graph(): _run("education_graph")
def education_gaps(): _run("education_gaps")
def education_generate(): _run("education_generate")


if __name__ == "__main__":
    executable = Path(sys.argv[0]).stem.casefold()
    name = executable.removeprefix("eduagent-").replace("-", "_")
    if name not in _COMMANDS and len(sys.argv) > 1:
        name = sys.argv.pop(1).replace("-", "_")
    _run(name)
