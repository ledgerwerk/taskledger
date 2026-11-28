"""Read-only schema and physical-layout diagnostics."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError
from taskledger.services.doctor_checks.project_inspection import inspect_project
from taskledger.storage.migrations import MigrationNeeded, inspect_records_for_migration
from taskledger.storage.project_context import load_project_context


def inspect_schema(workspace_root: Path) -> dict[str, object]:

    try:
        load_project_context(workspace_root, require_initialized=False)
    except LaunchError as exc:
        message = str(exc)
        return {
            "kind": "taskledger_schema_inspection",
            "internal_layout": None,
            "healthy": False,
            "errors": [message],
            "diagnostics": [
                {
                    "severity": "error",
                    "code": exc.code,
                    "message": message,
                    "details": dict(exc.details),
                }
            ],
        }
    project_diagnostics: list[dict[str, object]] = []
    try:
        payload = inspect_project(workspace_root)
        raw_diagnostics = payload.get("diagnostics", [])
        if isinstance(raw_diagnostics, list):
            project_diagnostics = [
                item for item in raw_diagnostics if isinstance(item, dict)
            ]
        schema_errors = [
            item
            for item in cast(list[str], payload["errors"])
            if "schema" in item.lower() or "version" in item.lower()
        ]
        for diagnostic in project_diagnostics:
            code = str(diagnostic.get("code", "")).upper()
            if diagnostic.get("severity") == "error" and (
                "IDENTITY" in code or "RELATION" in code or "AMBIGUOUS" in code
            ):
                diagnostic_message = diagnostic.get("message")
                if isinstance(diagnostic_message, str):
                    schema_errors.append(diagnostic_message)
    except Exception as exc:  # noqa: BLE001
        schema_errors = [str(exc)]
        project_diagnostics = [
            {
                "severity": "error",
                "code": getattr(exc, "code", "SCHEMA_PROJECT_SCAN_FAILED"),
                "message": str(exc),
            }
        ]
    needed: list[MigrationNeeded] = []
    try:
        needed, issues = inspect_records_for_migration(workspace_root)
        schema_errors.extend(issue.message for issue in issues)
    except Exception as exc:  # noqa: BLE001
        schema_errors.append(f"Unable to inspect schema records: {exc}")
    schema_errors.extend(
        (
            f"{item.object_type} record requires schema migration "
            f"{item.current_version} -> {item.target_version}: {item.path}"
        )
        for item in needed
    )
    internal_layout: dict[str, object] | None = None
    # Check storage.yaml layout version
    try:
        from taskledger.storage.meta import read_storage_meta

        meta = read_storage_meta(workspace_root)
        if meta is None:
            schema_errors.append(
                "Missing storage.yaml."
                " Run 'taskledger init' or 'taskledger migrate apply'."
            )
        elif meta.storage_layout_version > TASKLEDGER_STORAGE_LAYOUT_VERSION:
            schema_errors.append(
                f"Storage layout {meta.storage_layout_version} is newer than "
                f"supported {TASKLEDGER_STORAGE_LAYOUT_VERSION}. Upgrade taskledger."
            )
        elif meta.storage_layout_version < TASKLEDGER_STORAGE_LAYOUT_VERSION:
            schema_errors.append(
                f"Storage layout {meta.storage_layout_version}"
                " requires migration to"
                f" {TASKLEDGER_STORAGE_LAYOUT_VERSION}."
                " Run 'taskledger migrate apply --backup'."
            )
    except Exception as exc:  # noqa: BLE001
        schema_errors.append(f"Cannot read storage.yaml: {exc}")
    try:
        if (workspace_root / ".ledger" / "ledger.toml").is_file():
            from taskledger.storage.task_layout import inspect_task_directory_layout

            layout_inspection = inspect_task_directory_layout(workspace_root)
            internal_layout = layout_inspection.to_dict()
            if not layout_inspection.current:
                if layout_inspection.repairable:
                    affected = ", ".join(layout_inspection.legacy_ledgers)
                    if not affected:
                        affected = "storage metadata"
                    code = "TASK_DIRECTORY_LAYOUT_DRIFT"
                    message = (
                        "Physical task-directory layout requires reconciliation "
                        f"(declared {layout_inspection.declared_version}, expected "
                        f"{layout_inspection.target_version}; affected: {affected})."
                    )
                else:
                    code = "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
                    message = "Physical task-directory layout contains unsafe entries."
                schema_errors.append(message)
                project_diagnostics.append(
                    {
                        "severity": "error",
                        "code": code,
                        "message": message,
                        "details": internal_layout,
                    }
                )
    except Exception as exc:  # noqa: BLE001
        message = f"Unable to inspect physical task-directory layout: {exc}"
        schema_errors.append(message)
        project_diagnostics.append(
            {
                "severity": "error",
                "code": "TASK_DIRECTORY_LAYOUT_INSPECTION_FAILED",
                "message": message,
            }
        )

    return {
        "kind": "taskledger_schema_inspection",
        "internal_layout": internal_layout,
        "healthy": not schema_errors,
        "errors": schema_errors,
        "diagnostics": project_diagnostics
        + [
            {"severity": "error", "code": "SCHEMA_CHECK_FAILED", "message": error}
            for error in schema_errors
        ],
    }
