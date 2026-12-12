from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from taskledger.cli import app
from taskledger.storage.layout_migration import inspect_migration
from taskledger.storage.project_context import load_project_context


def _canonical_project(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    result = CliRunner().invoke(
        app, ["--root", str(root), "init", "--create-sibling-store"]
    )
    assert result.exit_code == 0, result.stdout
    context = load_project_context(root)
    marker = context.project_root.parent / "ledger" / ".ledger-store"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("Ledgercore sibling store\n", encoding="utf-8")
    assert marker.is_file()
    return context


def _invoke_json(root: Path, command: str, subcommand: str) -> dict[str, object]:
    result = CliRunner().invoke(
        app, ["--root", str(root), "--json", command, subcommand]
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def test_complete_canonical_store_without_receipt_is_up_to_date(
    tmp_path: Path,
) -> None:
    context = _canonical_project(tmp_path / "project")
    receipts = list((context.paths.data_root / "migrations").glob("*.json"))
    assert receipts == []

    inspection = inspect_migration(context.project_root)

    assert inspection.target_classification == "COMPLETE_CANONICAL"
    assert inspection.internal_layout_status == "current"
    assert inspection.migration_required is False
    assert inspection.to_dict()["status"] == "up_to_date"

    status_payload = _invoke_json(context.project_root, "migrate", "status")
    assert status_payload["ok"] is True
    assert status_payload["result"]["status"] == "up_to_date"

    apply_payload = _invoke_json(context.project_root, "migrate", "apply")
    final = inspect_migration(context.project_root)

    assert apply_payload["result"]["status"] == "up_to_date"
    assert final.to_dict()["status"] == "up_to_date"
    assert list((context.paths.data_root / "migrations").glob("*.json")) == []


def test_complete_canonical_apply_preserves_unresolved_layout7_allocation(
    tmp_path: Path,
) -> None:
    context = _canonical_project(tmp_path / "project")
    legacy_dir = context.paths.tasks_dir / "task-0001"
    legacy_dir.mkdir()
    (legacy_dir / "allocation.marker").write_text("reserved\n", encoding="utf-8")

    inspection = inspect_migration(context.project_root)

    assert inspection.target_classification == "COMPLETE_CANONICAL"
    assert inspection.internal_layout_status == "reconciliation_required"
    assert inspection.migration_required is True
    assert inspection.to_dict()["status"] == "migration_needed"
    assert any(
        issue.code == "TASK_DIRECTORY_LAYOUT_DRIFT" for issue in inspection.issues
    )

    status_payload = _invoke_json(context.project_root, "migrate", "status")
    assert status_payload["result"]["status"] == "migration_needed"

    apply_result = CliRunner().invoke(
        app,
        ["--root", str(context.project_root), "--json", "migrate", "apply"],
    )
    assert apply_result.exit_code != 0
    apply_payload = json.loads(apply_result.stdout)
    assert apply_payload["error"]["code"] == "TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE"

    final = inspect_migration(context.project_root)
    assert legacy_dir.is_dir()
    assert final.internal_layout_status == "reconciliation_required"
    assert final.to_dict()["status"] == "migration_needed"


def test_layout6_plan_apply_and_doctor_handoff_to_ledgermigrate(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from taskledger.storage.meta import read_storage_meta, write_storage_meta

    context = _canonical_project(tmp_path / "layout6")
    meta = read_storage_meta(context.project_root)
    assert meta is not None
    write_storage_meta(
        context.project_root,
        replace(meta, storage_layout_version=6),
    )
    storage_path = context.paths.data_root / "storage.yaml"
    original_storage = storage_path.read_bytes()

    for subcommand in ("plan", "apply"):
        result = CliRunner().invoke(
            app,
            [
                "--root",
                str(context.project_root),
                "--json",
                "migrate",
                subcommand,
            ],
        )
        assert result.exit_code == 4
        payload = json.loads(result.stdout)
        assert payload["error"]["code"] == "TASKLEDGER_MIGRATION_REQUIRED"
        assert "ledgermigrate plan" in payload["error"]["message"]
        assert storage_path.read_bytes() == original_storage

    doctor = CliRunner().invoke(
        app,
        ["--root", str(context.project_root), "--json", "doctor"],
    )
    assert doctor.exit_code == 0, doctor.stdout
    doctor_payload = json.loads(doctor.stdout)
    diagnostics = doctor_payload["result"]["diagnostics"]
    assert any(
        item["code"] == "TASKLEDGER_MIGRATION_REQUIRED"
        and "ledgermigrate plan" in item["message"]
        for item in diagnostics
    )
    assert storage_path.read_bytes() == original_storage
