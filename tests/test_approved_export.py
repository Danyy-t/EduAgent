from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from eduagent.storage.exporting import export_approved_analysis
from scripts.run_final_v04_e2e import _write_exports


FIXTURE = Path(__file__).parent / "fixtures" / "final_v04_export_a06"
APPROVED_ID = "f8e36d6e-ab1a-4e7a-a83f-f34c2003e80e"
REJECTED_ID = "e83f8e48-91a0-406e-b40e-60b80f9afb23"


class SavedA06Repository:
    """Offline adapter around an immutable export captured from host run a06."""

    def __init__(self, snapshot: dict | None = None):
        self._snapshot = snapshot or json.loads((FIXTURE / "postgres_snapshot.json").read_text(encoding="utf-8"))

    def export_snapshot(self):
        return copy.deepcopy(self._snapshot)

    def approved_records(self):
        tables = self._snapshot["tables"]
        processing = {row["material_id"]: row for row in tables["material_processing"]}
        current = [row for row in tables["moderation_results"] if row["current"]]
        return [row for row in tables["materials"]
            if row["moderation_status"] == "approved"
            and processing[row["id"]]["active"]
            and processing[row["id"]]["processing_status"] == "success"
            and any(result["material_id"] == row["id"] and result["decision"] == "approved"
                and result["operation_status"] == "success"
                and result["content_digest"] == processing[row["id"]]["current_content_digest"]
                and result["policy_digest"] == processing[row["id"]]["current_policy_digest"]
                for result in current)]


def test_export_uses_saved_a06_current_approved_analysis_and_exact_version(tmp_path):
    repo = SavedA06Repository()
    result = export_approved_analysis(repo,
        analysis_dir=FIXTURE / "analysis", output_dir=tmp_path)

    assert result["integrity_check"] == "passed"
    assert result["approved_ids"] == [APPROVED_ID]
    assert result["approved_records"] == result["analysis_results_exported"] == 1
    exported = json.loads(Path(result["files"]["json"]).read_text(encoding="utf-8"))
    assert len(exported["results"]) == 1
    exported_result = exported["results"][0]
    assert exported_result["record"]["id"] == APPROVED_ID
    assert exported_result["record"]["moderation_status"] == "approved"
    assert exported_result["record"]["moderation_score"] == 100.0
    assert len(exported_result["record"]) == 16
    assert not any(item["record"]["id"] == REJECTED_ID for item in exported["results"])

    # The source/version digest and analysis-input digest intentionally identify
    # different stages. Their lineage is joined by the saved successful stage row.
    tables = repo.export_snapshot()["tables"]
    current = next(row for row in tables["material_processing"] if row["material_id"] == APPROVED_ID)
    analysis = json.loads((FIXTURE / "analysis" / f"{APPROVED_ID}.json").read_text(encoding="utf-8"))
    stage = next(row for row in tables["material_stage_runs"] if row["material_id"] == APPROVED_ID
        and row["stage"] == "analysis" and row["status"] == "success"
        and row["input_digest"] == current["current_content_digest"]
        and row["output_digest"])
    assert stage["details"]["input_digest"] == analysis["metadata"]["input_digest"]
    assert analysis["metadata"]["input_digest"] != current["current_content_digest"]


def test_e2e_export_adapter_uses_actual_production_analysis_directory(tmp_path):
    result = _write_exports(SavedA06Repository(), {"approved_ids": [APPROVED_ID]}, tmp_path,
        analysis_dir=FIXTURE / "analysis")
    assert result["integrity_check"] == "passed"
    assert result["approved_ids"] == [APPROVED_ID]
    assert Path(result["snapshot"]).is_file()


def test_export_excludes_stale_approval_from_saved_a06_snapshot(tmp_path):
    snapshot = json.loads((FIXTURE / "postgres_snapshot.json").read_text(encoding="utf-8"))
    for row in snapshot["tables"]["moderation_results"]:
        if row["material_id"] == APPROVED_ID and row["current"]:
            row["content_digest"] = "0" * 64
    result = export_approved_analysis(SavedA06Repository(snapshot),
        analysis_dir=FIXTURE / "analysis", output_dir=tmp_path)
    assert result["integrity_check"] == "passed"
    assert result["approved_ids"] == []
    exported = json.loads(Path(result["files"]["json"]).read_text(encoding="utf-8"))
    assert exported["results"] == []


def test_export_rejects_analysis_artifact_from_wrong_version(tmp_path):
    snapshot = json.loads((FIXTURE / "postgres_snapshot.json").read_text(encoding="utf-8"))
    stages = [row for row in snapshot["tables"]["material_stage_runs"]
        if row["material_id"] == APPROVED_ID and row["stage"] == "analysis"
        and row["status"] == "success"]
    processing = next(row for row in snapshot["tables"]["material_processing"]
        if row["material_id"] == APPROVED_ID)
    stage = next(row for row in stages if row["input_digest"] == processing["current_content_digest"])
    stage["output_digest"] = "0" * 64
    with pytest.raises(ValueError, match="output digest does not match"):
        export_approved_analysis(SavedA06Repository(snapshot),
            analysis_dir=FIXTURE / "analysis", output_dir=tmp_path)


def test_export_accepts_previous_next_overlay_only_with_complete_graph_stage_evidence(tmp_path):
    import hashlib
    snapshot = json.loads((FIXTURE / "postgres_snapshot.json").read_text(encoding="utf-8"))
    tables = snapshot["tables"]
    records = {row["id"]: row for row in tables["materials"]}
    moderation = next(row for row in tables["moderation_results"]
        if row["material_id"] == REJECTED_ID and row["current"])

    # Construct an internally consistent second record from a saved real analysis
    # response so this regression covers two graph nodes without model inference.
    analysis_dir = tmp_path / "analysis"
    analysis_dir.mkdir()
    first_analysis = json.loads((FIXTURE / "analysis" / f"{APPROVED_ID}.json").read_text(encoding="utf-8"))
    (analysis_dir / f"{APPROVED_ID}.json").write_text(json.dumps(first_analysis, ensure_ascii=False), encoding="utf-8")
    second_analysis = copy.deepcopy(first_analysis)
    second_analysis["record"]["id"] = REJECTED_ID
    second_analysis["record"]["moderation_status"] = "pending"
    second_analysis["record"]["moderation_score"] = None
    second_analysis["metadata"]["material_id"] = REJECTED_ID
    # Keep every analytical value for this synthetic structural scenario aligned
    # with its current database projection; only the identity differs.
    records[REJECTED_ID].update(second_analysis["record"])
    encoded_record = json.dumps(second_analysis["record"], ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode("utf-8")
    analysis_stage = next(row for row in tables["material_stage_runs"]
        if row["material_id"] == REJECTED_ID and row["stage"] == "analysis"
        and row["status"] == "success")
    analysis_stage["output_digest"] = hashlib.sha256(encoded_record).hexdigest()
    analysis_stage["details"]["input_digest"] = second_analysis["metadata"]["input_digest"]
    (analysis_dir / f"{REJECTED_ID}.json").write_text(json.dumps(second_analysis, ensure_ascii=False), encoding="utf-8")

    records[REJECTED_ID]["moderation_status"] = "approved"
    records[REJECTED_ID]["moderation_score"] = 100.0
    moderation.update(decision="approved", operation_status="success")
    # The a06 snapshot is used as a fixture; this test establishes a second
    # approved record so it can exercise a directed graph projection.
    records[APPROVED_ID]["previous_ids"] = [REJECTED_ID]
    records[REJECTED_ID]["next_ids"] = [APPROVED_ID]
    graph_id = "f" * 64
    for material_id, outgoing in ((APPROVED_ID, []),
                                  (REJECTED_ID, [{"previous_id": REJECTED_ID, "next_id": APPROVED_ID}])):
        tables["material_stage_runs"].append({
            "run_id": "graph-run", "material_id": material_id, "stage": "education_graph",
            "status": "success", "input_digest": "e" * 64, "output_digest": graph_id,
            "created_at": "2026-12-12T08:00:00+00:00",
            "details": {"schema_version": "education-graph-v1", "graph_id": graph_id,
                "outgoing_edges": outgoing},
        })

    result = export_approved_analysis(SavedA06Repository(snapshot),
        analysis_dir=analysis_dir, output_dir=tmp_path / "out")
    assert set(result["approved_ids"]) == {APPROVED_ID, REJECTED_ID}
    exported = json.loads(Path(result["files"]["json"]).read_text(encoding="utf-8"))
    by_id = {item["record"]["id"]: item["record"] for item in exported["results"]}
    assert by_id[APPROVED_ID]["previous_ids"] == [REJECTED_ID]
    assert by_id[REJECTED_ID]["next_ids"] == [APPROVED_ID]


def test_export_rejects_graph_overlay_without_complete_graph_evidence(tmp_path):
    snapshot = json.loads((FIXTURE / "postgres_snapshot.json").read_text(encoding="utf-8"))
    row = next(item for item in snapshot["tables"]["materials"] if item["id"] == APPROVED_ID)
    row["previous_ids"] = ["unverified-material"]
    with pytest.raises(ValueError, match="previous_ids"):
        export_approved_analysis(SavedA06Repository(snapshot),
            analysis_dir=FIXTURE / "analysis", output_dir=tmp_path)
