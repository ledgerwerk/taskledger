"""Read-only schema and physical-layout diagnostics."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import cast

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError
from taskledger.storage.migration_handoff import migration_required_handoff
from taskledger.storage.migrations import inspect_records_for_migration
from taskledger.storage.project_context import load_project_context
from taskledger.storage.task_layout import TaskDirectoryLayoutInspection


def _task_directory_layout_diagnostic(
    workspace_root: Path,
    layout: TaskDirectoryLayoutInspection,
) -> tuple[str, str, list[str]]:
    if (
        layout.declared_version is not None
        and layout.declared_version < layout.target_version
    ):
        error = migration_required_handoff(
            workspace_root,
            storage_layout_version=layout.declared_version,
        )
        remediation = error.details.get("remediation")
        return (
            error.code,
            str(error),
            [str(command) for command in remediation]
            if isinstance(remediation, list)
            else [],
        )

    affected = ", ".join(layout.legacy_ledgers + layout.invalid_ledgers) or "taskledger"
    message = (
        "Task-directory contents do not match the current storage layout "
        f"(expected {layout.target_version}; affected: {affected}). "
        "Taskledger no longer performs historical task-directory recovery."
    )
    remediation = [
        "Run `taskledger doctor schema --json` and preserve the reported files.",
        (
            "Restore a verified backup or contact the Taskledger maintainer "
            "before writing."
        ),
    ]
    return "TASKLEDGER_TASK_DIRECTORY_LAYOUT_INVALID", message, remediation


def _project_schema_diagnostics(
    workspace_root: Path,
    inspect_project: Callable[[Path], dict[str, object]],
) -> tuple[list[dict[str, object]], list[str]]:
    try:
        payload = inspect_project(workspace_root)
        raw_diagnostics = payload.get("diagnostics", [])
        project_diagnostics = (
            [item for item in raw_diagnostics if isinstance(item, dict)]
            if isinstance(raw_diagnostics, list)
            else []
        )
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
                message = diagnostic.get("message")
                if isinstance(message, str):
                    schema_errors.append(message)
    except Exception as exc:  # noqa: BLE001
        schema_errors = [str(exc)]
        project_diagnostics = [
            {
                "severity": "error",
                "code": getattr(exc, "code", "SCHEMA_PROJECT_SCAN_FAILED"),
                "message": str(exc),
            }
        ]
    return project_diagnostics, schema_errors


def inspect_schema(
    workspace_root: Path,
    *,
    inspect_project: Callable[[Path], dict[str, object]] | None = None,
) -> dict[str, object]:
    """Inspect record schemas, storage metadata, and physical task paths.

    post[]: __return__["kind"] == "taskledger_schema_inspection"
    post[]: __return__["healthy"] == (not __return__["errors"])
    Effects:
        callback-execution
        filesystem-read
    """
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

    if inspect_project is not None:
        project_diagnostics, schema_errors = _project_schema_diagnostics(
            workspace_root, inspect_project
        )
    else:
        project_diagnostics, schema_errors = [], []

    try:
        needed, issues = inspect_records_for_migration(workspace_root)
        schema_errors.extend(issue.message for issue in issues)
    except Exception as exc:  # noqa: BLE001
        needed = []
        schema_errors.append(f"Unable to inspect schema records: {exc}")
    schema_errors.extend(
        f"{item.object_type} record requires schema migration "
        f"{item.current_version} -> {item.target_version}: {item.path}"
        for item in needed
    )

    internal_layout: dict[str, object] | None = None
    try:
        from taskledger.storage.meta import read_storage_meta

        meta = read_storage_meta(workspace_root)
        if meta is None:
            schema_errors.append(
                "Missing storage.yaml. Run 'taskledger init' for a new project or "
                "use ledgermigrate for a historical project."
            )
        elif meta.storage_layout_version > TASKLEDGER_STORAGE_LAYOUT_VERSION:
            schema_errors.append(
                f"Storage layout {meta.storage_layout_version} is newer than "
                f"supported {TASKLEDGER_STORAGE_LAYOUT_VERSION}. Upgrade taskledger."
            )
        elif meta.storage_layout_version < TASKLEDGER_STORAGE_LAYOUT_VERSION:
            error = migration_required_handoff(
                workspace_root,
                storage_layout_version=meta.storage_layout_version,
            )
            message = str(error)
            schema_errors.append(message)
            project_diagnostics.append(
                {
                    "severity": "error",
                    "code": error.code,
                    "message": message,
                    "details": dict(error.details),
                    "remediation": error.details.get("remediation", []),
                }
            )
    except Exception as exc:  # noqa: BLE001
        schema_errors.append(f"Cannot read storage.yaml: {exc}")

    try:
        if (workspace_root / ".ledger" / "ledger.toml").is_file():
            from taskledger.storage.task_layout import inspect_task_directory_layout

            layout = inspect_task_directory_layout(workspace_root)
            internal_layout = layout.to_dict()
            if not layout.current:
                code, message, remediation = _task_directory_layout_diagnostic(
                    workspace_root, layout
                )
                schema_errors.append(message)
                project_diagnostics.append(
                    {
                        "severity": "error",
                        "code": code,
                        "message": message,
                        "details": internal_layout,
                        "remediation": remediation,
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
