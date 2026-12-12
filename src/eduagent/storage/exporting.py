"""Export only current, active, successfully moderated PostgreSQL records."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ..analysis import AnalyticalRecord, MaterialAnalysisResult, export_results


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _validated_graph_projection(stage_runs: list[dict[str, Any]], approved_ids: set[str]) -> dict[str, dict[str, list[str]]] | None:
    """Return a current complete graph projection if stage evidence is internally consistent."""
    graph_rows = [item for item in stage_runs
        if item.get("stage") == "education_graph" and item.get("status") == "success"]
    if not graph_rows:
        return None
    # A graph persistence transaction writes one stage row per node under one run/digest.
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in graph_rows:
        details = row.get("details") or {}
        graph_id = details.get("graph_id")
        run_id = row.get("run_id")
        if graph_id and run_id and row.get("output_digest") == graph_id:
            input_digest = row.get("input_digest")
            if input_digest:
                grouped.setdefault((str(run_id), str(graph_id), str(input_digest)), []).append(row)
    candidates = [rows for rows in grouped.values()
        if {row.get("material_id") for row in rows} == approved_ids
        and len(rows) == len(approved_ids)]
    if not candidates:
        return None
    # Choose the latest complete persisted graph by its stage timestamp.
    rows = max(candidates, key=lambda group: max(str(row.get("created_at", "")) for row in group))
    previous = {item: set() for item in approved_ids}
    following = {item: set() for item in approved_ids}
    for row in rows:
        material_id = row["material_id"]
        details = row.get("details") or {}
        if details.get("schema_version") != "education-graph-v1":
            return None
        for edge in details.get("outgoing_edges", []):
            if not isinstance(edge, dict):
                return None
            source, target = edge.get("previous_id"), edge.get("next_id")
            if source != material_id or source not in approved_ids or target not in approved_ids or source == target:
                return None
            following[source].add(target)
            previous[target].add(source)
    return {item: {"previous_ids": sorted(previous[item]), "next_ids": sorted(following[item])}
        for item in approved_ids}


def export_approved_analysis(repository, *, analysis_dir: Path, output_dir: Path) -> dict[str, Any]:
    """Export the authoritative approved projection, joined to its analysis evidence.

    ``analysis_dir`` contains production ``MaterialAnalysisResult`` artifacts. The database
    remains authoritative for current analytical values and approval fields. A successful
    analysis stage links the artifact to the current source digest and its exact record digest;
    stale or missing artifacts fail closed instead of being replaced with synthetic metadata.
    """
    analysis_dir, output_dir = Path(analysis_dir), Path(output_dir)
    storage_snapshot = repository.export_snapshot()
    tables = storage_snapshot.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("PostgreSQL export snapshot has no table mapping")

    def rows(name: str) -> list[dict[str, Any]]:
        value = tables.get(name)
        if not isinstance(value, list):
            raise ValueError(f"PostgreSQL export snapshot is missing table {name}")
        return value

    db_records = {item["id"]: AnalyticalRecord.model_validate(item) for item in rows("materials")}
    processing = {item["material_id"]: item for item in rows("material_processing")}
    moderation = rows("moderation_results")
    stage_runs = rows("material_stage_runs")
    approved = [AnalyticalRecord.model_validate(item) for item in repository.approved_records()]
    approved_ids = {item.id for item in approved}
    if len(approved_ids) != len(approved):
        raise ValueError("Approved PostgreSQL selection contains duplicate material IDs")

    processing_rows = {item["material_id"]: item for item in processing.values()}
    selection_from_snapshot = set()
    for material_id, record in db_records.items():
        state = processing_rows.get(material_id)
        current = [item for item in moderation if item.get("material_id") == material_id
                   and item.get("current")]
        if (state and state.get("active") and state.get("processing_status") == "success"
                and record.moderation_status == "approved" and len(current) == 1
                and current[0].get("decision") == "approved"
                and current[0].get("operation_status") == "success"
                and current[0].get("content_digest") == state.get("current_content_digest")
                and current[0].get("policy_digest") == state.get("current_policy_digest")):
            selection_from_snapshot.add(material_id)
    if approved_ids != selection_from_snapshot:
        raise ValueError("Repository approved selection differs from the exported PostgreSQL snapshot")

    graph_projection = _validated_graph_projection(stage_runs, approved_ids)

    exported_results: list[MaterialAnalysisResult] = []
    for approved_record in approved:
        material_id = approved_record.id
        db_record = db_records.get(material_id)
        state = processing.get(material_id)
        if db_record is None or state is None:
            raise ValueError(f"Approved material {material_id} is missing its PostgreSQL record or processing row")
        if not state.get("active") or state.get("processing_status") != "success":
            raise ValueError(f"Approved material {material_id} is not active and successfully processed")
        if db_record.moderation_status != "approved":
            raise ValueError(f"Approved selection disagrees with database status for {material_id}")

        current_moderation = [item for item in moderation
                              if item.get("material_id") == material_id and item.get("current")]
        if len(current_moderation) != 1:
            raise ValueError(f"Approved material {material_id} must have exactly one current moderation result")
        decision = current_moderation[0]
        if (decision.get("decision") != "approved" or decision.get("operation_status") != "success"
                or decision.get("content_digest") != state.get("current_content_digest")
                or decision.get("policy_digest") != state.get("current_policy_digest")):
            raise ValueError(f"Approved material {material_id} has stale or inconsistent moderation")

        analysis_path = analysis_dir / f"{material_id}.json"
        if not analysis_path.is_file():
            raise ValueError(f"Current production analysis result is missing: {analysis_path}")
        try:
            result = MaterialAnalysisResult.model_validate_json(analysis_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"Production analysis result is invalid for {material_id}: {type(exc).__name__}") from exc
        if result.record.id != material_id or result.metadata.material_id != material_id:
            raise ValueError(f"Analysis result identity does not match approved material {material_id}")
        if result.metadata.status != "success":
            raise ValueError(f"Approved material {material_id} has non-success analysis artifact")

        matching_stages = [item for item in stage_runs
            if item.get("material_id") == material_id and item.get("stage") == "analysis"
            and item.get("status") == "success"
            and item.get("input_digest") == state.get("current_content_digest")]
        if not matching_stages:
            raise ValueError(f"No successful analysis stage matches the current version of {material_id}")
        latest_stage = max(matching_stages, key=lambda item: str(item.get("created_at", "")))
        stage_details = latest_stage.get("details") or {}
        if stage_details.get("input_digest") != result.metadata.input_digest:
            raise ValueError(f"Analysis input digest does not match its current stage for {material_id}")
        actual_record_digest = _digest(result.record.model_dump(mode="json"))
        if latest_stage.get("output_digest") != actual_record_digest:
            raise ValueError(f"Analysis output digest does not match the saved result for {material_id}")

        analyzed = result.record.model_dump(mode="json")
        authoritative = db_record.model_dump(mode="json")
        # Moderation updates these two fields after analysis. Every other analytical
        # attribute must still match the exact record digest in the successful stage.
        for field in AnalyticalRecord.model_fields:
            if field in {"moderation_status", "moderation_score"}:
                continue
            if analyzed[field] == authoritative[field]:
                continue
            if (field in {"previous_ids", "next_ids"} and graph_projection is not None
                    and graph_projection[material_id][field] == authoritative[field]):
                continue
            if analyzed[field] != authoritative[field]:
                raise ValueError(f"Current database field {field!r} differs from analysis for {material_id}")
        exported_results.append(result.model_copy(update={"record": db_record}))

    if {item.record.id for item in exported_results} != approved_ids:
        raise ValueError("Exported record IDs do not exactly match the current PostgreSQL approved selection")

    output_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = output_dir / "postgres_snapshot.json"
    snapshot_path.write_text(json.dumps(storage_snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    paths = export_results(exported_results, output_dir / "approved_analysis_export",
        run_summary={"approved_records": len(approved), "analysis_results_exported": len(exported_results),
                     "source": "current_postgresql_approved_selection"})
    payload = json.loads(paths["json"].read_text(encoding="utf-8"))
    exported_ids = {item.get("record", {}).get("id") for item in payload.get("results", [])}
    if exported_ids != approved_ids or len(exported_ids) != len(exported_results):
        raise ValueError("Approved JSON export does not exactly match the current PostgreSQL selection")
    csv_header = paths["csv"].read_text(encoding="utf-8-sig").splitlines()[0].split(",")
    if len(csv_header) != len(AnalyticalRecord.model_fields):
        raise ValueError("Approved CSV export does not contain all 16 analytical fields")
    return {"approved_records": len(approved), "analysis_results_exported": len(exported_results),
            "approved_ids": sorted(approved_ids), "files": {key: str(value) for key, value in paths.items()},
            "snapshot": str(snapshot_path), "integrity_check": "passed"}
