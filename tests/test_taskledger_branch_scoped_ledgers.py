from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from taskledger.cli import app

runner = CliRunner()


def _invoke(tmp_path: Path, *args: str):
    return runner.invoke(app, ["--root", str(tmp_path), *args])


def _init(tmp_path: Path) -> None:
    result = _invoke(tmp_path, "init", "--project-name", "Project storage test")
    assert result.exit_code == 0, result.stdout


def test_tasks_use_one_project_identity_namespace(tmp_path: Path) -> None:
    _init(tmp_path)

    first = _invoke(tmp_path, "task", "create", "First task")
    second = _invoke(tmp_path, "task", "create", "Second task")

    assert first.exit_code == 0, first.stdout
    assert second.exit_code == 0, second.stdout
    assert "task-0001" in first.stdout
    assert "task-0002" in second.stdout


def test_ledger_namespace_command_is_removed(tmp_path: Path) -> None:
    _init(tmp_path)

    result = _invoke(tmp_path, "ledger", "status")

    assert result.exit_code != 0


def test_release_list_json_has_no_active_ledger_selector(tmp_path: Path) -> None:
    _init(tmp_path)

    result = _invoke(tmp_path, "--json", "release", "list")

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert "ledger_ref" not in payload["result"]


def test_doctor_reports_project_storage_as_healthy(tmp_path: Path) -> None:
    _init(tmp_path)

    doctor = _invoke(tmp_path, "doctor")

    assert doctor.exit_code == 0, doctor.stdout
    assert "healthy: true" in doctor.stdout
