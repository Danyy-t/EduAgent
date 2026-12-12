from scripts.run_final_v04_e2e import (
    _complete_material_ids,
    _phase_checkpoint_usable,
    _snapshot_integrity,
)


def snapshot(status="partial"):
    material_id = "material-1"
    return {
        "approved_selection_valid": True,
        "records": {material_id: {"id": material_id}},
        "source_links": [{"material_id": material_id,
            "uri": "file:///C:/test/short_statistics.txt", "active": True}],
        "processing": {material_id: {"status": status, "content_digest": "content",
            "policy_digest": "policy", "active": True}},
        "versions": {material_id: 1},
        "moderation_current": {material_id: [{"decision": "needs_review", "status": "partial",
            "content_digest": "content", "policy_digest": "policy", "current": True}]},
    }


def test_persisted_partial_checkpoint_can_continue_without_being_called_success():
    value = snapshot("partial")
    usable, problems = _phase_checkpoint_usable(value, ["short_statistics.txt"])
    assert usable and problems == []
    assert value["processing"]["material-1"]["status"] == "partial"
    assert _snapshot_integrity(value, ["short_statistics.txt"])["status"] == "passed"


def test_failed_checkpoint_is_not_replayed_as_valid():
    usable, problems = _phase_checkpoint_usable(snapshot("failed"), ["short_statistics.txt"])
    assert not usable
    assert any(problem.startswith("material_processing_state_not_replayable") for problem in problems)


def test_only_successfully_processed_active_materials_are_no_retry_group():
    value = snapshot("partial")
    value["processing"]["material-2"] = {"status": "success", "active": True}
    value["processing"]["material-3"] = {"status": "success", "active": False}
    assert _complete_material_ids(value) == {"material-2"}


def test_snapshot_integrity_rejects_stale_current_moderation_digest():
    value = snapshot("success")
    value["moderation_current"]["material-1"][0]["content_digest"] = "old-content"
    result = _snapshot_integrity(value, ["short_statistics.txt"])
    assert result["status"] == "failed"
    assert result["problems"] == ["current_moderation_digest_mismatch:short_statistics.txt"]
