from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from taskledger.cli import app
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.meta import read_storage_meta, write_storage_meta


def _canonical_project(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    result = CliRunner().invoke(app, ["--root", str(root), "init"])
    assert result.exit_code == 0, result.stdout
    return init_canonical_project_state(root, data_storage="project")[0]


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_current_format_operates_without_local_migration_commands(
    tmp_path: Path,
) -> None:
    context = _canonical_project(tmp_path / "project")
    runner = CliRunner()

    create = runner.invoke(
        app,
        ["--root", str(context.project_root), "task", "create", "Current task"],
    )
    assert create.exit_code == 0, create.stdout

    doctor = runner.invoke(
        app,
        ["--root", str(context.project_root), "--json", "doctor", "schema"],
    )
    assert doctor.exit_code == 0, doctor.stdout
    payload = json.loads(doctor.stdout)
    assert payload["result"]["healthy"] is True


def test_current_layout_reports_legacy_task_directories_without_recovery(
    tmp_path: Path,
) -> None:
    context = _canonical_project(tmp_path / "project")
    legacy_dir = context.paths.tasks_dir / "task-0001"
    legacy_dir.mkdir()
    marker = legacy_dir / "allocation.marker"
    marker.write_bytes(b"reserved\n")

    result = CliRunner().invoke(
        app,
        ["--root", str(context.project_root), "--json", "doctor", "schema"],
    )
    payload = json.loads(result.stdout)
    diagnostics = payload["result"]["diagnostics"]
    layout = next(
        item
        for item in diagnostics
        if item["code"] == "TASKLEDGER_TASK_DIRECTORY_LAYOUT_INVALID"
    )

    assert payload["result"]["healthy"] is False
    assert layout["remediation"]
    assert "taskledger migrate" not in str(layout).lower()
    assert marker.read_bytes() == b"reserved\n"


def test_historical_layouts_handoff_without_mutation(tmp_path: Path) -> None:
    runner = CliRunner()
    for layout_version in (2, 3, 4, 5, 6):
        context = _canonical_project(tmp_path / f"layout-{layout_version}")
        meta = read_storage_meta(context.project_root)
        assert meta is not None
        write_storage_meta(
            context.project_root,
            replace(meta, storage_layout_version=layout_version),
        )
        before = _snapshot(context.project_root)

        mutation = runner.invoke(
            app,
            [
                "--root",
                str(context.project_root),
                "--json",
                "task",
                "create",
                "must-not-migrate",
            ],
        )
        assert mutation.exit_code == 4, mutation.stdout
        mutation_payload = json.loads(mutation.stdout)
        assert mutation_payload["error"]["code"] == "TASKLEDGER_MIGRATION_REQUIRED"
        assert "ledgermigrate inspect" in mutation_payload["error"]["message"]

        doctor = runner.invoke(
            app,
            ["--root", str(context.project_root), "--json", "doctor", "schema"],
        )
        doctor_payload = json.loads(doctor.stdout)
        assert any(
            item["code"] == "TASKLEDGER_MIGRATION_REQUIRED"
            for item in doctor_payload["result"]["diagnostics"]
        )
        assert _snapshot(context.project_root) == before
