"""No-database regression checks for the Windows schema-provision helper."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT=Path(__file__).resolve().parents[1]


def test_windows_powershell_helper_launches_python_without_database():
    powershell=shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell 5.1 is not installed in this environment")
    completed=subprocess.run([powershell,"-NoLogo","-NoProfile","-NonInteractive",
        "-ExecutionPolicy","Bypass","-File",str(ROOT/"scripts"/"prepare_incremental_schemas.ps1"),
        "-Suffix","20261212_a02","-SmokeTest"],cwd=ROOT,text=True,capture_output=True,timeout=45)
    assert completed.returncode==0, f"stdout={completed.stdout}\nstderr={completed.stderr}"
    assert "Smoke test passed" in completed.stdout
    assert "No database or psql was used" in completed.stdout


def test_target_preflight_smoke_preserves_sql_and_unicode_arguments(tmp_path):
    from scripts.check_incremental_target import IDENTITY_SQL, SCHEMA_SQL, run_self_test

    primary="eduagent_inc_20261212_a02"
    destination="eduagent_inc_dest_20261212_a02"
    original_path=str(tmp_path/"директория с пробелами"/"аргументы.json")
    output=tmp_path/"результаты"/"проверка.json"
    run_self_test(primary,destination,original_path,output)
    import json
    payload=json.loads(output.read_text(encoding="utf-8"))
    assert payload=={"primary":primary,"destination":destination,"path":original_path,
        "identity_sql":IDENTITY_SQL,"schema_sql":SCHEMA_SQL}


def test_provisioning_helper_uses_sql_files_and_has_no_destructive_sql():
    script=(ROOT/"scripts"/"prepare_incremental_schemas.ps1").read_text(encoding="utf-8")
    assert "python -c" not in script
    assert "-v','ON_ERROR_STOP=1','-f'" in script
    assert "DROP SCHEMA" not in script.upper()
    assert "TRUNCATE" not in script.upper()
    assert "REASSIGN OWNED" not in script.upper()
    assert "scripts\\check_incremental_target.py" in script
