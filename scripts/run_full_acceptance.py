"""Resumable, evidence-first host acceptance runner for EduAgent.

Each stage writes its own log/result under a unique run directory. The runner
never installs software, creates database schemas, prints DSNs, or calls cloud
providers. Database work requires explicit flags and the existing target guards.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PY = Path(sys.executable)
GROUPS = ("preflight", "fixtures", "extraction", "multimodal", "analysis", "moderation", "postgres", "regression")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    temporary.replace(path)


def redact(text: str, env: dict[str, str]) -> str:
    for key in ("EDUAGENT_TEST_POSTGRES_DSN", "EDUAGENT_INCREMENTAL_TEST_DSN", "EDUAGENT_STORAGE_DSN"):
        value = env.get(key)
        if value:
            text = text.replace(value, "<redacted-test-dsn>")
    return text


def run_command(name: str, args: list[str], run_dir: Path, env: dict[str, str], timeout: int = 7200) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        proc = subprocess.run(args, cwd=ROOT, env=env, text=True, capture_output=True,
                              timeout=timeout, check=False)
        stdout, stderr = redact(proc.stdout or "", env), redact(proc.stderr or "", env)
        (run_dir / f"{name}.stdout.log").write_text(stdout, encoding="utf-8", errors="replace")
        (run_dir / f"{name}.stderr.log").write_text(stderr, encoding="utf-8", errors="replace")
        return {"status": "PASS" if proc.returncode == 0 else "FAIL", "return_code": proc.returncode,
                "elapsed_seconds": round(time.perf_counter() - started, 3), "command": args,
                "stdout_log": f"{name}.stdout.log", "stderr_log": f"{name}.stderr.log",
                "stderr_tail": stderr[-2000:] if proc.returncode else ""}
    except subprocess.TimeoutExpired as exc:
        return {"status": "FAIL", "reason": f"timeout after {timeout}s", "elapsed_seconds": round(time.perf_counter()-started,3)}
    except OSError as exc:
        return {"status": "BLOCKED", "reason": f"{type(exc).__name__}: {exc}", "elapsed_seconds": round(time.perf_counter()-started,3)}


def base_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("EDUAGENT_STORAGE_DSN", None)  # never inherit production storage into acceptance child processes
    for key in ("EDUAGENT_TEST_POSTGRES_DSN", "EDUAGENT_TEST_POSTGRES_SCHEMA",
                "EDUAGENT_INCREMENTAL_TEST_DSN", "EDUAGENT_INCREMENTAL_TEST_SCHEMA",
                "EDUAGENT_INCREMENTAL_DEST_SCHEMA", "EDUAGENT_ALLOW_INCREMENTAL_PG",
                "EDUAGENT_INCREMENTAL_ACCEPTANCE"):
        env.pop(key, None)  # PostgreSQL tests are opt-in only in the dedicated group
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["OLLAMA_NO_CLOUD"] = "1"
    env["UV_CACHE_DIR"] = str(ROOT / ".uv-cache-check")
    return env


def preflight(run_dir: Path, env: dict[str, str]) -> dict[str, Any]:
    checks: dict[str, Any] = {"python": {"path": str(PY), "version": sys.version.split()[0]},
                              "uv": shutil.which("uv"), "venv": (ROOT / ".venv").is_dir(),
                              "disk_free_bytes": shutil.disk_usage(ROOT).free,
                              "write_access": os.access(run_dir, os.W_OK)}
    for module in ("pydantic", "yaml", "fitz", "docx", "pptx", "openpyxl", "PIL", "faster_whisper", "av", "sqlalchemy", "psycopg"):
        checks.setdefault("python_modules", {})[module] = importlib.util.find_spec(module) is not None
    for key, fallback in (("EDUAGENT_FFMPEG", "ffmpeg"), ("EDUAGENT_FFPROBE", "ffprobe"),
                          ("EDUAGENT_TESSERACT", "tesseract"), ("OLLAMA_EXE", "ollama"), ("PSQL_EXE", "psql")):
        candidate = env.get(key) or shutil.which(fallback)
        if candidate and Path(candidate).is_file():
            version_flag = "-version" if fallback in {"ffmpeg", "ffprobe"} else "--version"
            probe_args = [candidate, version_flag]
            result = subprocess.run(probe_args, capture_output=True, text=True, timeout=15, check=False)
            checks[fallback] = {"path": candidate, "status": "available" if result.returncode == 0 else "failed",
                                "return_code": result.returncode, "version_line": (result.stdout or result.stderr).splitlines()[:1]}
        else:
            checks[fallback] = {"status": "unavailable", "path": None}
    tesseract = checks.get("tesseract", {})
    if tesseract.get("path"):
        languages = subprocess.run([tesseract["path"], "--list-langs"], capture_output=True,
                                    text=True, timeout=20, check=False)
        available_languages = sorted(set(re.findall(r"(?m)^(?:eng|rus|osd)$", languages.stdout or "")))
        tesseract["languages"] = available_languages
        tesseract["required_languages_present"] = {name: name in available_languages for name in ("eng", "rus")}
        tesseract["status"] = "available" if languages.returncode == 0 and all(tesseract["required_languages_present"].values()) else "partial"
    model_path = env.get("EDUAGENT_ASR_MODEL_PATH")
    if model_path is None:
        candidates = [ROOT / "models/faster-whisper-base", ROOT / "offline_payload/models/faster-whisper-base"]
        model_path = str(next((path for path in candidates if path.is_dir()), candidates[0]))
    checks["asr_model"] = {"path": model_path, "status": "available" if Path(model_path).is_dir() else "unavailable",
                           "required_files": {name: (Path(model_path) / name).is_file() for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")}}
    checks["ollama"] = {"path": shutil.which("ollama"), "status": "not_probed_without_connect_opt_in"}
    checks["postgres"] = {"driver": importlib.util.find_spec("psycopg") is not None,
                           "status": "not_probed_without_postgres_opt_in"}
    atomic_json(run_dir / "environment.json", checks)
    return checks


def material_expectations(run_dir: Path) -> Path:
    manifest = json.loads((run_dir / "dataset_manifest.json").read_text(encoding="utf-8"))
    materials = json.loads((run_dir / "pipeline/materials.json").read_text(encoding="utf-8"))
    by_title = {item["title"]: item["material_id"] for item in materials}
    records = {}
    for item in manifest["records"]:
        material_id = by_title.get(item["relative_folder"])
        if material_id:
            records[material_id] = {"subject_any": [item["subject"]],
                                    "topic_terms": item["topic"].casefold().split()}
    path = run_dir / "analysis_expectations.json"
    atomic_json(path, {"cases": records, "source": "independent expected_results transformed after grouping; not model input"})
    return path


def build_extraction_benchmark(run_dir: Path) -> dict[str, Any]:
    raw = json.loads((run_dir / "extraction_first.json").read_text(encoding="utf-8"))
    repeated = json.loads((run_dir / "extraction_repeat.json").read_text(encoding="utf-8"))
    items = raw.get("results", [])
    repeat_by_id = {item.get("source_id"): item for item in repeated.get("results", [])}
    successful_cached = all(repeat_by_id.get(item.get("source_id"), {}).get("cache_status") == "hit"
                            for item in items if item.get("status") == "success")
    failed_not_cached = all(repeat_by_id.get(item.get("source_id"), {}).get("cache_status") != "hit"
                            for item in items if item.get("status") == "failed")
    statuses = {status: sum(item.get("status") == status for item in items)
                for status in ("success", "partial", "failed")}
    nodes: list[dict[str, Any]] = []
    def visit(node: dict[str, Any]) -> None:
        nodes.append(node)
        for child in node.get("children") or []:
            if isinstance(child, dict): visit(child)
    for item in items: visit(item)
    text_chars = sum(len(item.get("text") or "") for item in nodes)
    media = [artifact for item in nodes for artifact in (item.get("media_files") or [])]
    attachment_count = sum(len(item.get("attachments") or []) for item in nodes)
    table_count = sum(len(item.get("tables") or []) for item in nodes)
    paths = []
    for artifact in media:
        if isinstance(artifact, dict):
            value = artifact.get("path") or artifact.get("artifact_path")
            if value: paths.append(Path(value))
    checked = [{"path": str(path), "exists": path.is_file(), "bytes": path.stat().st_size if path.is_file() else None}
               for path in paths]
    failures = [{"source_id": item.get("source_id"), "status": item.get("status"),
                 "errors": item.get("errors") or [], "warnings": item.get("warnings") or []}
                for item in items if item.get("status") != "success"]
    expected_failures = [item for item in failures if any(
        "corrupt.pdf" in str(error) or "unknown format" in str(error).lower()
        for error in item["errors"])]
    report = {"dataset_files_seen": raw.get("files_seen"), "root_results": len(items),
              "recursive_nodes": len(nodes), "status_counts": statuses,
              "text_characters_extracted": text_chars, "table_count": table_count,
              "attachment_count": attachment_count, "media_file_count": len(media),
              "referenced_media_artifacts": checked, "missing_media_artifacts": sum(not x["exists"] for x in checked),
              "isolated_non_success_results": failures,
              "corrupt_or_unknown_format_failures": len(expected_failures),
              "cache_first": {key: sum(item.get("cache_status") == key for item in items) for key in ("hit", "miss")},
              "cache_repeat": {key: sum(item.get("cache_status") == key for item in repeated.get("results", [])) for key in ("hit", "miss")},
              "repeat_total_results": len(repeated.get("results", [])),
              "successful_first_results_all_cached_on_repeat": successful_cached,
              "failed_first_results_not_reused_as_full_cache_hits": failed_not_cached,
              "errors": raw.get("errors", [])}
    atomic_json(run_dir / "extraction_benchmark.json", report)
    return report


def summarize_junit(path: Path, stdout: str, stderr: str) -> dict[str, Any]:
    if not path.is_file():
        return {"status": "unavailable", "reason": "JUnit XML was not created"}
    root = ET.parse(path).getroot()
    suites = ([root] if root.tag == "testsuite" else
              [node for node in root.iter("testsuite")
               if not any(child.tag in {"testsuite", "testsuites"} for child in list(node))])
    counts = {key: 0 for key in ("tests", "failures", "errors", "skipped")}
    skipped = []
    failed = []
    for suite in suites:
        for key in counts:
            counts[key] += int(suite.attrib.get(key, "0"))
        for case in suite.findall("testcase"):
            name = f"{case.attrib.get('classname','')}::{case.attrib.get('name','')}"
            skip = case.find("skipped")
            if skip is not None:
                skipped.append({"test": name, "reason": skip.attrib.get("message") or (skip.text or "").strip()})
            for tag in ("failure", "error"):
                error = case.find(tag)
                if error is not None:
                    failed.append({"test": name, "kind": tag, "message": error.attrib.get("message", "")})
    counts["passed"] = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
    summary = {"status": "available", **counts, "skips": skipped, "failures_detail": failed,
               "warnings": int((re.search(r"(\d+) warnings? in", stdout + "\n" + stderr) or [None, "0"])[1])}
    return summary


def execute_group(group: str, run_dir: Path, env: dict[str, str], args: argparse.Namespace) -> dict[str, Any]:
    cfg = run_dir / "acceptance_config.yaml"
    common = [str(PY), "-m", "eduagent.cli"]
    if group == "preflight":
        facts = preflight(run_dir, env)
        cmds = []
        for name, command in (("uv_lock", ["uv", "lock", "--check", "--offline"]),
                              ("uv_pip_check", ["uv", "pip", "check", "--python", str(PY)]),
                              ("compileall", [str(PY), "-m", "compileall", "-q", "src", "scripts", "tests"])):
            cmds.append({"name": name, **run_command(name, command, run_dir, env, timeout=900)})
        config = run_command("config_validate", common + ["config", "validate", "--config", "configs/local.yaml"], run_dir, env)
        ai_doctor = None
        if args.confirm_real_ai:
            ai_doctor = run_command("ai_doctor_live", common + ["ai", "doctor", "--config", "configs/local.yaml",
                "--connect", "--test-request"], run_dir, env, timeout=180)
            facts["ollama_live_check"] = ai_doctor["status"]
        return {"status": "PASS" if all(c["status"] == "PASS" for c in cmds) and config["status"] == "PASS" else "FAIL",
                "checks": facts, "commands": cmds, "config_validation": config,
                "ollama_live_check": ai_doctor}
    if group == "fixtures":
        cmd = [str(PY), "scripts/generate_host_acceptance_dataset.py", "--output-dir", str(run_dir)]
        if env.get("EDUAGENT_ASR_MODEL_PATH"): cmd += ["--whisper-model", env["EDUAGENT_ASR_MODEL_PATH"]]
        for key, arg in (("EDUAGENT_FFMPEG", "--ffmpeg"), ("EDUAGENT_FFPROBE", "--ffprobe"),
                         ("EDUAGENT_TESSERACT", "--tesseract")):
            if env.get(key): cmd += [arg, env[key]]
        result = run_command("fixtures_generate", cmd, run_dir, env, timeout=600)
        return result
    if group == "extraction":
        commands = []
        for name, cli in (("inventory", ["inventory", "--config", str(cfg)]),
                          ("extract", ["extract", "--config", str(cfg)]),
                          ("group", ["group", "--config", str(cfg)]),
                          ("prepare", ["prepare", "--config", str(cfg)])):
            result = run_command(name, common + cli, run_dir, env, timeout=1800)
            commands.append({"stage": name, **result})
            if result["status"] != "PASS": break
        if len(commands) == 4 and all(x["status"] == "PASS" for x in commands):
            extraction_path = run_dir / "pipeline/extraction.json"
            shutil.copyfile(extraction_path, run_dir / "extraction_first.json")
            repeated = run_command("extract_repeat", common + ["extract", "--config", str(cfg)], run_dir, env, timeout=1800)
            commands.append({"stage": "extract_repeat", **repeated})
            if repeated["status"] != "PASS":
                return {"status": repeated["status"], "commands": commands}
            shutil.copyfile(extraction_path, run_dir / "extraction_repeat.json")
            benchmark = build_extraction_benchmark(run_dir)
            if (benchmark["repeat_total_results"] != benchmark["root_results"] or
                    not benchmark["successful_first_results_all_cached_on_repeat"] or
                    not benchmark["failed_first_results_not_reused_as_full_cache_hits"]):
                return {"status": "FAIL", "commands": commands, "benchmark": benchmark,
                        "reason": "repeat extraction did not produce a full root-level cache hit"}
            return {"status": "PASS", "commands": commands, "benchmark": benchmark}
        return {"status": commands[-1]["status"], "commands": commands}
    if group == "multimodal":
        if not args.confirm_real_ai:
            return {"status": "BLOCKED", "reason": "real local Ollama inference requires --confirm-real-ai"}
        enriched = run_command("enrich", common + ["enrich", "--config", str(cfg), "--force"], run_dir, env, timeout=14400)
        ground = run_dir / "multimodal_ground_truth.json"
        manifest = json.loads((run_dir / "dataset_manifest.json").read_text(encoding="utf-8"))
        speech = Path(manifest["audio_reference"]["file"])
        expected = json.loads((run_dir / "expected_results.json").read_text(encoding="utf-8"))
        atomic_json(ground, {"known_russian_phrase": expected["known_audio"]["reference_text"],
                             "audio_file": str(speech), "audio_sha256": manifest["audio_reference"]["sha256"]})
        bench = run_command("multimodal_benchmark", [str(PY), "scripts/benchmark_multimodal.py",
            "--config", str(cfg), "--envelopes-dir", str(run_dir / "pipeline/material_envelopes"),
            "--output", str(run_dir / "multimodal_benchmark.json"), "--force", "--require-audio",
            "--ground-truth", str(ground)], run_dir, env, timeout=14400)
        ollama = run_command("ollama_quality_benchmark", [str(PY), "scripts/benchmark_ollama.py",
            "--config", str(cfg), "--output", str(run_dir / "ollama_benchmark.json"),
            "--max-seconds", "1800", "--force"], run_dir, env, timeout=2400)
        status = "PASS" if enriched["status"] == bench["status"] == ollama["status"] == "PASS" else "FAIL"
        return {"status": status, "enrich": enriched, "multimodal_benchmark": bench,
                "ollama_json_vision_cache_benchmark": ollama}
    if group == "analysis":
        expectation = material_expectations(run_dir)
        actual = run_command("analysis", common + ["analyze", "--config", str(cfg), "--force", "--budget-seconds", "7200"], run_dir, env, timeout=14400)
        if actual["status"] != "PASS": return actual
        benchmark = run_command("analysis_benchmark", [str(PY), "scripts/benchmark_material_analysis.py",
            "--config", str(cfg), "--enriched-dir", str(run_dir / "pipeline/enriched_materials"),
            "--expectations", str(expectation), "--output", str(run_dir / "analysis_benchmark.json"),
            "--budget-seconds", "7200"], run_dir, env, timeout=14400)
        return {"status": "PASS" if benchmark["status"] == "PASS" else benchmark["status"],
                "actual_pipeline_analysis": actual, "quality_benchmark": benchmark}
    if group == "moderation":
        if not args.confirm_real_ai:
            return {"status": "BLOCKED", "reason": "real local Ollama inference requires --confirm-real-ai"}
        actual = run_command("moderation", common + ["moderate", "--config", str(cfg),
            "--analysis-dir", str(run_dir / "analysis"), "--enriched-dir", str(run_dir / "pipeline/enriched_materials"),
            "--requirements-path", str(run_dir / "methodology.md"), "--force", "--budget-seconds", "7200"],
            run_dir, env, timeout=14400)
        reference = run_command("moderation_v4_benchmark", [str(PY), "scripts/benchmark_moderation.py",
            "--config", str(cfg), "--requirements", str(ROOT / "tests/fixtures/moderation_acceptance/demo_requirements.md"),
            "--materials", str(ROOT / "tests/fixtures/moderation_acceptance/materials"),
            "--output", str(run_dir / "moderation_benchmark.json"), "--force", "--limit", "0", "--budget-seconds", "7200"],
            run_dir, env, timeout=14400)
        return {"status": "PASS" if actual["status"] == reference["status"] == "PASS" else "FAIL",
                "independent_dataset_moderation": actual, "v4_acceptance_cases": reference}
    if group == "postgres":
        if not args.confirm_postgres:
            return {"status": "BLOCKED", "reason": "explicit --confirm-postgres and PowerShell -ConfirmPostgres required"}
        required_env = ("EDUAGENT_TEST_POSTGRES_DSN", "EDUAGENT_TEST_POSTGRES_SCHEMA",
                        "EDUAGENT_INCREMENTAL_TEST_DSN", "EDUAGENT_INCREMENTAL_TEST_SCHEMA",
                        "EDUAGENT_INCREMENTAL_DEST_SCHEMA")
        dsn = os.environ.get("EDUAGENT_INCREMENTAL_TEST_DSN") or os.environ.get("EDUAGENT_TEST_POSTGRES_DSN")
        if not dsn:
            return {"status": "BLOCKED", "reason": "test DSN is missing; production EDUAGENT_STORAGE_DSN is deliberately excluded"}
        missing_env = [key for key in required_env if not os.environ.get(key)]
        if missing_env:
            return {"status": "BLOCKED", "reason": "required isolated PostgreSQL target variables missing: " + ", ".join(missing_env)}
        schema_names = [os.environ.get("EDUAGENT_TEST_POSTGRES_SCHEMA", ""),
                        os.environ.get("EDUAGENT_INCREMENTAL_TEST_SCHEMA", ""),
                        os.environ.get("EDUAGENT_INCREMENTAL_DEST_SCHEMA", "")]
        if any(not value for value in schema_names) or len(set(schema_names)) != len(schema_names):
            return {"status": "BLOCKED", "reason": "three distinct pre-provisioned acceptance schemas are required for host, incremental source, and snapshot destination"}
        if not args.confirm_real_ai and env.get("EDUAGENT_TEST_POSTGRES_DSN"):
            # PG-only tests can run without AI; exact DB/schema/login validation occurs in pytest guards.
            pass
        env2 = env.copy()
        for key in required_env:
            env2[key] = os.environ[key]
        env2["EDUAGENT_ALLOW_INCREMENTAL_PG"] = "YES"
        env2["EDUAGENT_INCREMENTAL_ACCEPTANCE"] = "1"
        host = run_command("postgres_host_pytest", [str(PY), "-m", "pytest", "-v", "--basetemp", str(ROOT / ".pytest-tmp-host-acceptance"),
            "--junitxml", str(run_dir / "postgres.junit.xml"), "tests/integration/test_postgres_host.py"], run_dir, env2, timeout=3600)
        inc = run_command("incremental_runner", [str(PY), "scripts/run_incremental_acceptance.py"], run_dir, env2, timeout=7200)
        return {"status": "PASS" if host["status"] == inc["status"] == "PASS" else "FAIL", "host_tests": host, "incremental_s01_s15": inc}
    if group == "regression":
        env2 = env.copy()
        result = run_command("pytest", [str(PY), "-m", "pytest", "-v", "--basetemp", str(ROOT / ".pytest-tmp-host-acceptance"),
            "--junitxml", str(run_dir / "pytest.junit.xml")], run_dir, env2, timeout=7200)
        stdout_path, stderr_path = run_dir / "pytest.stdout.log", run_dir / "pytest.stderr.log"
        (run_dir / "pytest.log").write_text(
            "=== STDOUT ===\n" + (stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.exists() else "")
            + "\n=== STDERR ===\n" + (stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.exists() else ""),
            encoding="utf-8")
        summary = summarize_junit(run_dir / "pytest.junit.xml",
            stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.exists() else "",
            stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.exists() else "")
        atomic_json(run_dir / "pytest_summary.json", summary)
        result["test_summary"] = summary
        return result
    raise ValueError(f"Unsupported group: {group}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=(*GROUPS, "all"), default="all")
    parser.add_argument("--run-id")
    parser.add_argument("--resume")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--confirm-postgres", action="store_true")
    parser.add_argument("--confirm-real-ai", action="store_true", help="explicitly permit real local Ollama inference")
    args = parser.parse_args()
    run_id = args.resume or args.run_id or datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
    run_dir = ROOT / "results/host_acceptance" / run_id
    if args.resume and not (run_dir / "state.json").is_file():
        print(f"No resumable state for run_id={run_id}", file=sys.stderr); return 2
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"Run ID: {run_id}; results: {run_dir}")
    state_path = run_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {
        "run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(), "groups": {}}
    selected = list(GROUPS) if args.group == "all" else [args.group]
    if args.group == "all":
        selected = ["preflight", "fixtures", "extraction", "multimodal", "analysis", "moderation", "postgres", "regression"]
    env = base_env()
    prerequisites = {"fixtures": ("preflight",), "extraction": ("fixtures",),
                     "multimodal": ("extraction",), "analysis": ("multimodal",),
                     "moderation": ("analysis",)}
    for group in selected:
        previous = state["groups"].get(group, {})
        if previous.get("status") == "PASS":
            continue
        if args.resume and previous.get("status") in {"FAIL", "BLOCKED"} and not args.retry_failed:
            continue
        started = time.perf_counter()
        state["groups"][group] = {"status": "RUNNING", "started_at": datetime.now(timezone.utc).isoformat()}
        atomic_json(state_path, state)
        failed_dependencies = [name for name in prerequisites.get(group, ())
                               if state["groups"].get(name, {}).get("status") != "PASS"]
        if failed_dependencies:
            result = {"status": "BLOCKED", "reason": "prerequisite group(s) not passed: " + ", ".join(failed_dependencies)}
        else:
            try:
                result = execute_group(group, run_dir, env, args)
            except Exception as exc:
                result = {"status": "FAIL", "error": f"{type(exc).__name__}: {exc}"}
        result["elapsed_seconds"] = round(time.perf_counter()-started, 3)
        result["finished_at"] = datetime.now(timezone.utc).isoformat()
        state["groups"][group] = result
        atomic_json(state_path, state)
        print(f"{group}: {result['status']} ({result['elapsed_seconds']}s)")
    write_report(run_dir, state)
    statuses = [state["groups"].get(name, {}).get("status", "NOT_RUN") for name in selected]
    return 0 if all(value == "PASS" for value in statuses) else 1


def write_report(run_dir: Path, state: dict[str, Any]) -> None:
    lines = [f"# Host acceptance {state['run_id']}", "", f"Run directory: `{run_dir.relative_to(ROOT)}`", "",
             "Statuses report only executed checks. No unrun benchmark is represented by an empty success artifact.", "",
             "| Group | Status | Duration | Detail |", "|---|---|---:|---|"]
    for name in GROUPS:
        item = state["groups"].get(name)
        if not item: continue
        detail = item.get("reason") or item.get("error") or ""
        lines.append(f"| {name} | {item.get('status')} | {item.get('elapsed_seconds', 0)} s | {str(detail).replace('|', '/')} |")
    gaps = [
        "NOT_IMPLEMENTED: Full integrated PostgreSQL → AI sync → features/graph/gaps → selected generation → moderation/export scenario is not automated by this runner yet.",
        "REVIEW_REQUIRED: Quality scoring for all D8–D30 criteria, expected edge precision/recall, numeric feature benchmark, and independent gap-detection benchmark have no independent verified acceptance oracle.",
        "BLOCKED until opted in: PostgreSQL host acceptance requires dedicated pre-provisioned schemas and explicit confirmation; it is not equivalent to the local regression suite.",
    ]
    state["coverage_gaps"] = gaps
    lines.extend(["", "## Not yet covered by an automated live acceptance stage", "", *[f"- {item}" for item in gaps]])
    report = "\n".join(lines) + "\n"
    (run_dir / "ACCEPTANCE_REPORT.md").write_text(report, encoding="utf-8")
    import html
    rows = "".join(f"<tr><td>{html.escape(name)}</td><td>{html.escape(item.get('status',''))}</td>"
                   f"<td>{item.get('elapsed_seconds',0)} s</td><td>{html.escape(str(item.get('reason') or item.get('error') or ''))}</td></tr>"
                   for name, item in state["groups"].items())
    (run_dir / "ACCEPTANCE_REPORT.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>EduAgent host acceptance</title>"
        "<h1>EduAgent host acceptance</h1><p>Only executed checks are reported.</p>"
        "<table><thead><tr><th>Group</th><th>Status</th><th>Seconds</th><th>Detail</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>", encoding="utf-8")
    atomic_json(run_dir / "acceptance_summary.json", state)


if __name__ == "__main__":
    raise SystemExit(main())
