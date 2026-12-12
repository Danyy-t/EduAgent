from typer.testing import CliRunner

from eduagent.cli import app


def test_db_cli_exposes_storage_commands():
    result=CliRunner().invoke(app,["db","--help"])
    assert result.exit_code==0
    assert all(command in result.stdout for command in ("doctor","init","status","export","import"))


def test_db_doctor_without_dsn_fails_safely(tmp_path):
    config=tmp_path/"local.yaml"
    config.write_text("storage:\n  dsn_env: EDUAGENT_TEST_MISSING_DSN\n",encoding="utf-8")
    result=CliRunner().invoke(app,["db","doctor","--config",str(config)],
        env={"EDUAGENT_TEST_MISSING_DSN":""})
    assert result.exit_code==1
    assert "EDUAGENT_TEST_MISSING_DSN" in result.stdout and "is" in result.stdout and "not set" in result.stdout
    assert "password" not in result.stdout.lower()
