"""Build the curated, path-redacted EduAgent review archive."""
from __future__ import annotations

import argparse
import hashlib
import re
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "EduAgent_Review.zip"
TEXT_SUFFIXES = {
    ".cmd", ".csv", ".html", ".json", ".md", ".ps1", ".py", ".requirements",
    ".sql", ".text", ".toml", ".txt", ".xml", ".yaml", ".yml",
}
DOCS = [
    "Конспект.txt",
    "AI_ENGINE_CONTRACT.md",
    "ARCHITECTURE.md",
    "COMPONENT_INVENTORY.md",
    "DEVELOPMENT_STATUS.md",
    "FINAL_V04_RELEASE_AUDIT.md",
    "INCREMENTAL_HOST_ACCEPTANCE.md",
    "NATIVE_RUNTIME_MANIFEST.md",
    "POSTGRES_HOST_ACCEPTANCE.md",
    "POSTGRES_SCHEMA.md",
    "REQUIREMENTS.md",
    "RISKS.md",
    "SCORING_MATRIX.md",
    "TECH_STACK.md",
    "TEST_PLAN.md",
    "THIRD_PARTY_NOTICES.md",
    "championship_13_187_39_8e8259e6ce50a898fe727ee9ae3e336f.xlsx",
    "championship_13_187_39_99cd62156eaf6d0e6bd2aa2774ec78a0.docx",
    "championship_13_187_39_fcbc6dff71985e4a3cc3ec00e2b09bd2.xlsx",
]
ROOT_FILES = [
    ".gitignore", "Check_Environment.cmd", "README.md", "START_HERE.html",
    "Setup_Offline.cmd", "Start_Demo.cmd", "Start_EduAgent.cmd", "pyproject.toml", "uv.lock",
]
CONFIGS = ["configs/example.yaml", "configs/local.yaml", "configs/teacher_demo.yaml"]
SCRIPTS = [
    "build_offline_payload.ps1", "build_review_archive.py", "build_scoring_matrix.py",
    "build_standalone.ps1", "build_teacher_demo.py", "check_environment.ps1",
    "setup.ps1", "setup_offline.ps1", "standalone_entry.py", "start_eduagent.ps1",
]
TESTS = ["tests/test_material_analysis.py", "tests/test_multimodal.py"]
SECRETISH = re.compile(
    r"(?i)(?:postgresql(?:\+psycopg)?://[^\s/'\"]+:(?!\$)[^\s@/'\"]+@|"
    r"(?:api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]\s*['\"]?[^\s'\"]{12,})"
)
PRIVATE_PATH = re.compile(r"(?i)(?:file:///)?[A-Z]:[\\/]+Users[\\/]+[^\s\"'<>]+")


def included_files() -> list[Path]:
    files: set[Path] = set()
    for relative in ROOT_FILES + CONFIGS + [f"docs/{item}" for item in DOCS] + [f"scripts/{item}" for item in SCRIPTS] + TESTS:
        path = ROOT / relative
        if not path.is_file():
            raise FileNotFoundError(f"Required review file is missing: {relative}")
        files.add(path)
    for subtree in (ROOT / "src", ROOT / "prompts", ROOT / "demo"):
        if not subtree.is_dir():
            raise FileNotFoundError(f"Required review directory is missing: {subtree.relative_to(ROOT)}")
        for path in subtree.rglob("*"):
            if not path.is_file() or any(part in {"__pycache__", ".pytest_cache"} for part in path.parts):
                continue
            files.add(path)
    runtime_requirements = ROOT / "requirements/runtime-windows-py312-x64.txt"
    if not runtime_requirements.is_file():
        raise FileNotFoundError("The lock-derived Windows runtime export is missing.")
    files.add(runtime_requirements)
    return sorted(files, key=lambda path: path.relative_to(ROOT).as_posix().casefold())


def archive_bytes(path: Path) -> bytes:
    data = path.read_bytes()
    if path.suffix.casefold() not in TEXT_SUFFIXES:
        return data
    text = data.decode("utf-8")
    root_windows = str(ROOT)
    root_posix = root_windows.replace("\\", "/")
    text = text.replace("file:///" + root_posix, "file:///<project-root>")
    text = text.replace(root_windows, "<project-root>").replace(root_posix, "<project-root>")
    text = PRIVATE_PATH.sub("[local user path redacted]", text)
    if PRIVATE_PATH.search(text):
        raise ValueError(f"A private absolute path remains in {path.relative_to(ROOT)}")
    if SECRETISH.search(text):
        raise ValueError(f"A credential-shaped value remains in {path.relative_to(ROOT)}")
    return text.encode("utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    output = args.output if args.output.is_absolute() else ROOT / args.output
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite an existing archive: {output}")
    try:
        output.relative_to(ROOT)
    except ValueError as exc:
        raise ValueError("The review archive must be written inside the project directory.") from exc

    files = included_files()
    payloads: list[tuple[str, bytes]] = []
    for path in files:
        payloads.append((path.relative_to(ROOT).as_posix(), archive_bytes(path)))
    manifest_lines = [
        "EduAgent Review archive contents. Each entry is SHA-256 of the file bytes.",
        "Generated paths are relative to the extracted project root; local user paths are redacted.",
        "This archive excludes .env files, private run logs, .venv, caches, downloaded models, and offline_payload.",
        "",
    ]
    for name, data in payloads:
        manifest_lines.append(f"{hashlib.sha256(data).hexdigest()}  {len(data):>10} bytes  {name}")
    manifest = "\n".join(manifest_lines) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, data in payloads:
            archive.writestr(name, data)
        archive.writestr("ARCHIVE_CONTENTS.txt", manifest.encode("utf-8"))
    size = output.stat().st_size
    print(f"Created {output.name}: {len(payloads) + 1} entries, {size} bytes ({size / 1024 / 1024:.2f} MiB).")


if __name__ == "__main__":
    main()
