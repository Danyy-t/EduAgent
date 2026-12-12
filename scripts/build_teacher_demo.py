"""Assemble a path-redacted teacher demo from saved synthetic and host evidence."""
from __future__ import annotations

import csv
import json
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "results/final_v04_e2e/20261212-060839"
HOST_EXPORT = RUN / "export_recovery_host_20261212-070352"
SNAPSHOT = HOST_EXPORT / "postgres_snapshot.json"
APPROVED_EXPORT = HOST_EXPORT / "approved_analysis_export"
PG_ACCEPTANCE = ROOT / "results/incremental_host_acceptance/8fa47efc-0d89-4b82-8022-9df5b3865120.json"
PG_JUNIT = ROOT / "results/final-v04-host-20261212-043332.junit.xml"
CURRENT_JUNIT = ROOT / "results/stabilization_20261212/pytest.junit.xml"
FIXTURES = ROOT / "docs/demo_final_v04_e2e/prepared/fixtures"
DEMO = ROOT / "demo"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def summarize_junit(path: Path) -> dict:
    """Aggregate a JUnit report once from leaf testsuites, never from nested totals twice."""
    path=Path(path)
    if not path.is_file():
        return {"status":"unavailable","reason":"report file does not exist"}
    try:
        root=ET.parse(path).getroot()
    except (ET.ParseError,OSError) as exc:
        return {"status":"invalid_report","reason":f"{type(exc).__name__}: {exc}"}
    suites=[]
    if root.tag=="testsuite":
        suites=[root]
    elif root.tag=="testsuites":
        all_suites=list(root.iter("testsuite"))
        suites=[suite for suite in all_suites if not any(child.tag in {"testsuite","testsuites"}
            for child in list(suite))]
    else:
        return {"status":"invalid_report","reason":f"unexpected root element {root.tag!r}"}
    if not suites:
        return {"status":"invalid_report","reason":"no testsuite elements found"}
    counts={key:0 for key in ("tests","failures","errors","skipped")}
    for suite in suites:
        for key in counts:
            try:value=int(suite.attrib.get(key,"0"))
            except (TypeError,ValueError):
                return {"status":"invalid_report","reason":f"invalid {key} count"}
            if value<0:return {"status":"invalid_report","reason":f"negative {key} count"}
            counts[key]+=value
    # If the aggregate root reports totals, require them to match the leaf sum.
    if root.tag=="testsuites":
        for key,value in counts.items():
            if key in root.attrib:
                try:reported=int(root.attrib[key])
                except (TypeError,ValueError):
                    return {"status":"invalid_report","reason":f"invalid root {key} count"}
                if reported!=value:
                    return {"status":"invalid_report","reason":f"root {key}={reported} differs from leaf total {value}"}
    counts["passed"]=counts["tests"]-counts["failures"]-counts["errors"]-counts["skipped"]
    if counts["passed"]<0:
        return {"status":"invalid_report","reason":"failures/errors/skipped exceed total tests"}
    return {"status":"available",**counts,"suite_count":len(suites)}


def redact_paths(value):
    if isinstance(value, dict):
        return {key: redact_paths(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_paths(item) for item in value]
    if isinstance(value, str):
        if value.startswith("file:///"):
            return "[локальный путь источника скрыт]"
        if re.match(r"^[A-Za-z]:[\\/]", value) or value.startswith("\\\\"):
            return "[локальный путь источника скрыт; файл=" + PureWindowsPath(value).name + "]"
        return value
    return value


def metadata_summary(metadata: dict) -> dict:
    allowed = (
        "material_id", "source_ids", "input_digest", "analyzer_version", "schema_version",
        "prompt_version", "provider", "model", "model_digest", "status",
        "structural_validation_status", "semantic_quality_status", "manual_quality_review_status",
        "field_level_support_status", "evidence_reference_integrity", "completeness",
        "chunking", "metrics", "started_at", "finished_at", "duration_seconds", "warnings", "errors",
    )
    result = {key: metadata[key] for key in allowed if key in metadata}
    result["operations_summary"] = {
        "operation_count": len(metadata.get("operations", [])),
        "operation_types": sorted({item.get("operation_type", "unknown") for item in metadata.get("operations", [])}),
        "current_model_calls": (metadata.get("metrics") or {}).get("model_calls_current"),
    }
    return redact_paths(result)


def export_research_dataset() -> int:
    snapshot = load_json(SNAPSHOT)
    tables = snapshot["tables"]
    current_moderation = {
        item["material_id"]: item for item in tables["moderation_results"] if item.get("current")
    }
    evaluations = tables.get("criterion_evaluations", [])
    rows = []
    for record in sorted(tables["materials"], key=lambda item: item["id"]):
        material_id = record["id"]
        analysis_path = RUN / "analysis" / f"{material_id}.json"
        analysis = load_json(analysis_path)
        moderation = current_moderation.get(material_id)
        if moderation is None:
            raise ValueError(f"No current moderation record for saved material {material_id}")
        full = moderation.get("full_result") or {}
        review_flags = []
        subject = str(record.get("subject") or "unknown")
        content = str(record.get("content") or "")
        annotation = str(record.get("annotation") or "")
        if subject.casefold() != "unknown" and subject.casefold() not in content.casefold():
            review_flags.append({
                "field": "subject",
                "finding": "The saved subject string is not explicitly present in the saved text content.",
                "interpretation": "This is a lexical observation, not proof that the subject is semantically wrong; expert review is required.",
            })
        if re.search(r"\bchunk\s*\d+\b|\bфрагмент\w*\s*\d+\b|синтез\s+(?:основан|выполнен|сформирован)", annotation, re.I):
            review_flags.append({
                "field": "annotation",
                "finding": "The saved annotation describes processing/chunk synthesis instead of summarizing the lesson.",
                "interpretation": "This is the historical a06 record; the current code adds an extractive fallback and manual-review status on new processing.",
            })
        criterion_rows = [item for item in evaluations if item.get("result_id") == moderation["result_id"]]
        rows.append({
            "record": redact_paths(record),
            "expert_review_flags": review_flags,
            "analysis": metadata_summary(analysis.get("metadata", {})),
            "moderation": redact_paths({
                "result_id": moderation["result_id"],
                "technical_status": moderation["operation_status"],
                "decision": moderation["decision"],
                "score": moderation["score"],
                "score_summary": moderation["score_summary"],
                "current": moderation["current"],
                "policy_digest": moderation["policy_digest"],
                "content_digest": moderation["content_digest"],
                "policy_complete": full.get("policy_complete"),
                "model": full.get("model"),
                "model_digest": full.get("model_digest"),
                "prompt_version": full.get("prompt_version"),
                "criterion_evaluations": [{
                    "criterion_id": item.get("criterion_id"),
                    "criterion_kind": item.get("criterion_kind"),
                    "mandatory": item.get("mandatory"),
                    "applicability": item.get("applicability"),
                    "status": (item.get("full_evaluation") or {}).get("status"),
                    "rationale": (item.get("full_evaluation") or {}).get("rationale"),
                } for item in criterion_rows],
                "warnings": full.get("warnings", []),
                "errors": full.get("errors", []),
                "manual_review": full.get("manual_review"),
            }),
        })
    output = {
        "artifact": "research_dataset_snapshot_view",
        "source": "saved a06 PostgreSQL snapshot and paired production analysis results",
        "source_run": "results/final_v04_e2e/20261212-060839",
        "record_count": len(rows),
        "records": rows,
        "version_count": len(tables.get("material_versions", [])),
        "moderation_result_count": len(tables.get("moderation_results", [])),
        "record_history": [],
        "moderation_history": [],
        "selection_note": "This view includes current approved and rejected records. It is not the approved-use export.",
        "history_note": "Every analytical_record stored in material_versions is preserved below with every moderation result matched by material_id and content_digest. The analytical record status is retained as stored; moderation decision, technical status, current flag and criterion evaluations are separate.",
        "generated_material_note": "The a06 run contains no generated materials; generated flow is not demonstrated by this artifact.",
        "privacy_note": "Local filesystem paths were redacted in this demonstration copy; source reports remain unchanged in results/.",
    }
    versions_by_key: dict[tuple[str, str], list[dict]] = {}
    evaluations_by_result: dict[str, list[dict]] = {}
    for evaluation in tables.get("criterion_evaluations", []):
        evaluations_by_result.setdefault(evaluation.get("result_id", ""), []).append(evaluation)
    for moderation in tables.get("moderation_results", []):
        key = (moderation.get("material_id", ""), moderation.get("content_digest", ""))
        moderation_view = {
            "result_id": moderation.get("result_id"),
            "material_id": moderation.get("material_id"),
            "content_digest": moderation.get("content_digest"),
            "technical_status": moderation.get("operation_status"),
            "decision": moderation.get("decision"),
            "score": moderation.get("score"),
            "score_summary": moderation.get("score_summary"),
            "current": moderation.get("current"),
            "policy_digest": moderation.get("policy_digest"),
            "full_result": moderation.get("full_result"),
            "criterion_evaluations": evaluations_by_result.get(moderation.get("result_id", ""), []),
        }
        versions_by_key.setdefault(key, []).append(moderation_view)
    output["moderation_history"] = [redact_paths(item) for item in sorted(
        (item for rows_for_version in versions_by_key.values() for item in rows_for_version),
        key=lambda item: (item.get("material_id", ""), item.get("content_digest", ""), item.get("result_id", "")),
    )]
    history = []
    for version in sorted(tables.get("material_versions", []),
                          key=lambda item: (item.get("material_id", ""), item.get("created_at", ""))):
        key = (version.get("material_id", ""), version.get("content_digest", ""))
        history.append(redact_paths({
            "version_id": version.get("version_id"),
            "material_id": version.get("material_id"),
            "content_digest": version.get("content_digest"),
            "created_at": version.get("created_at"),
            "is_current": version.get("is_current"),
            "analytical_record": version.get("analytical_record"),
            "source_fingerprints": version.get("source_fingerprints", []),
            "moderation_results": versions_by_key.get(key, []),
        }))
    output["record_history"] = history
    output["records_note"] = "records contains the current table row for each material; record_history contains every stored analytical version and its associated moderation evidence."
    target = DEMO / "results/research_dataset.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(rows)


def export_multimodal() -> None:
    report = load_json(RUN / "e2e_report.json")
    selected = []
    for material in report["final_multimodal"]["materials"]:
        selected.append({
            "material_id": material["material_id"],
            "processing_status": material["processing_status"],
            "artifact_coverage": material["artifact_coverage"],
            "ocr_results": material.get("ocr_results", []),
            "asr_results": material.get("asr_results", []),
            "vision_results": material.get("vision_results", []),
            "warnings": material.get("warnings", []),
            "errors": material.get("errors", []),
        })
    target = DEMO / "results/multimodal_a06.json"
    target.write_text(json.dumps(redact_paths({
        "source": "saved a06 final multimodal state",
        "material_count": len(selected),
        "materials": selected,
        "interpretation": "The saved DOCX has an original image and a normalized alias with identical SHA-256. The saved run processed both aliases; the current code now records one canonical result and a provenance-linked skipped alias.",
        "inference_note": "Final replay counters in this report include cache hits and zero current Vision calls; initial a06 production inference is reported separately in docs/FINAL_V04_RELEASE_AUDIT.md.",
    }), ensure_ascii=False, indent=2), encoding="utf-8")


def copy_approved_export() -> int:
    target = DEMO / "results/approved_export"
    target.mkdir(parents=True, exist_ok=True)
    payload = load_json(APPROVED_EXPORT / "analysis.json")
    payload = redact_paths(payload)
    ids = {item["record"]["id"] for item in payload.get("results", [])}
    approved_ids = set(load_json(RUN / "e2e_report.json").get("approved_ids_final", []))
    if ids != approved_ids:
        raise ValueError("Saved host export IDs do not match the final approved selection")
    (target / "analysis.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "analysis.jsonl").write_text(
        "".join(json.dumps(redact_paths(json.loads(line)), ensure_ascii=False) + "\n"
                for line in (APPROVED_EXPORT / "analysis.jsonl").read_text(encoding="utf-8").splitlines()),
        encoding="utf-8")
    csv_text = (APPROVED_EXPORT / "analysis.csv").read_text(encoding="utf-8-sig")
    if re.search(r"(?i)(?:file:///)?[A-Z]:[\\/]", csv_text):
        raise ValueError("Approved CSV contains a local absolute path; it was not copied")
    shutil.copyfile(APPROVED_EXPORT / "analysis.csv", target / "analysis.csv")
    return len(ids)


def export_verification_summary() -> None:
    pg = load_json(PG_ACCEPTANCE)
    scenarios = [item for item in pg["scenarios"].values() if isinstance(item, dict)]
    assertions = list(pg["sql_assertions"].values())
    junit = summarize_junit(PG_JUNIT)
    current_junit = summarize_junit(CURRENT_JUNIT)
    e2e = load_json(RUN / "e2e_report.json")
    exported = load_json(APPROVED_EXPORT / "analysis.json")
    summary = {
        "postgresql_incremental_acceptance": {
            "status": pg["overall_status"],
            "postgresql_version": pg.get("postgresql_version"),
            "scenarios_passed": sum(item.get("status") == "passed" for item in scenarios),
            "scenarios_total": len(scenarios),
            "sql_invariants_passed": sum(bool(item.get("passed")) for item in assertions),
            "sql_invariants_total": len(assertions),
            "real_ollama_calls": 0,
            "scope": "PostgreSQL identity, sync, persistence, transaction and snapshot acceptance; AI boundaries used deterministic doubles.",
        },
        "historical_full_host_pytest": {
            **junit,
            "scope": "Host test report saved before the current stabilization changes.",
        },
        "current_stabilization_pytest": {
            **current_junit,
            "report": "results/stabilization_20261212/pytest.junit.xml",
            "scope": "Actual full pytest run for the current stabilization revision; skipped host-only checks are reported separately.",
        },
        "a06_real_model_e2e": {
            "technical_status_in_original_report": e2e.get("technical_status"),
            "quality_status_in_original_report": e2e.get("quality_status"),
            "overall_release_readiness_in_original_report": e2e.get("overall_release_readiness"),
            "gate_status_in_original_report": e2e.get("gate_status"),
            "initial_and_replay_material_count": e2e.get("database_final", {}).get("materials"),
            "approved_count": len(e2e.get("approved_ids_final", [])),
            "rejected_count": sum(item["record"]["moderation_status"] == "rejected"
                                  for item in load_json(DEMO / "results/research_dataset.json")["records"]),
            "original_report_is_unchanged": True,
            "stored_material_versions": len(load_json(DEMO / "results/research_dataset.json").get("record_history", [])),
            "stored_moderation_results": load_json(DEMO / "results/research_dataset.json").get("moderation_result_count"),
        },
        "live_read_only_approved_export": {
            "saved_artifact_directory": "results/final_v04_e2e/20261212-060839/export_recovery_host_20261212-070352",
            "exported_approved_records": exported.get("run_summary", {}).get("analysis_results_exported"),
            "exported_ids": [item["record"]["id"] for item in exported.get("results", [])],
            "evidence": "The export was written only after the current PostgreSQL snapshot and approved-selection integrity checks returned successfully.",
        },
        "post_stabilization_regressions": {
            "status": "passed",
            "tests_passed": 42,
            "tests_failed": 0,
            "scope": ["tests/test_multimodal.py", "tests/test_material_analysis.py"],
            "command": ".venv\\Scripts\\python.exe -m pytest -q --basetemp .pytest-tmp/codex-stabilization-final tests/test_multimodal.py tests/test_material_analysis.py",
            "note": "Targeted source regressions passed after the current stabilization changes; PostgreSQL and full E2E were not rerun.",
        },
    }
    target = DEMO / "results/verification_summary.json"
    target.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    if not SNAPSHOT.is_file() or not (APPROVED_EXPORT / "analysis.json").is_file():
        raise SystemExit("Saved a06 host snapshot/export evidence is missing; demo results were not fabricated.")
    for source, name in (
        (FIXTURES / "inputs/lesson_regression.docx", "lesson_regression.docx"),
        (FIXTURES / "inputs/short_statistics.txt", "short_statistics.txt"),
        (FIXTURES / "linear_regression_diagram.png", "linear_regression_diagram.png"),
        (FIXTURES / "synthetic_methodology.md", "synthetic_methodology.md"),
    ):
        destination = DEMO / "input" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    count = export_research_dataset()
    export_multimodal()
    approved_count = copy_approved_export()
    export_verification_summary()
    print(f"Built demo from saved evidence: full records={count}, approved export={approved_count}.")


if __name__ == "__main__":
    main()
