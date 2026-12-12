from __future__ import annotations

import pytest

from scripts.run_incremental_acceptance import SCENARIOS, validate_destination, validate_target


def test_incremental_target_requires_loopback_dedicated_database_user_and_schema():
    target=validate_target(
        "postgresql+psycopg://eduagent_participant:secret@localhost:5432/eduagent_test",
        "eduagent_inc_run_20261212a",
    )
    assert target=={"database":"eduagent_test","host":"loopback",
        "user":"eduagent_participant","schema":"eduagent_inc_run_20261212a"}


@pytest.mark.parametrize("dsn,schema",[
    ("postgresql+psycopg://eduagent_participant:secret@example.com:5432/eduagent_test",
     "eduagent_inc_test"),
    ("postgresql+psycopg://eduagent_participant:secret@localhost:5432/production",
     "eduagent_inc_test"),
    ("postgresql+psycopg://postgres:secret@localhost:5432/eduagent_test",
     "eduagent_inc_test"),
    ("postgresql+psycopg://eduagent_participant:secret@localhost:5432/eduagent_test",
     "eduagent"),
    ("sqlite:///unsafe.db","eduagent_inc_test"),
])
def test_incremental_target_refuses_unsafe_targets(dsn,schema):
    with pytest.raises(ValueError):
        validate_target(dsn,schema)


def test_machine_report_declares_all_required_acceptance_scenarios():
    assert set(SCENARIOS)=={f"S{i:02d}" for i in range(1,16)}


def test_snapshot_destination_requires_separate_isolated_schema():
    dsn="postgresql+psycopg://eduagent_participant:secret@127.0.0.1:5432/eduagent_test"
    assert validate_destination(dsn,"eduagent_inc_dest_run_20261212b")["schema"]=="eduagent_inc_dest_run_20261212b"
    with pytest.raises(ValueError):
        validate_destination(dsn,"eduagent_inc_run_20261212b")
