"""Read-only schema and physical-layout diagnostics."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import cast

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError
from taskledger.storage.migrations import (
    inspect_records_for_migration,
    layout7_migration_handoff,
)
from taskledger.storage.project_context import load_project_context
from taskledger.storage.task_layout import TaskDirectoryLayoutInspection


def _task_directory_recovery_commands(
    layout: TaskDirectoryLayoutInspection,
) -> list[str]:
    commands = []
    for ledger in layout.ledgers:
        plan = ledger.recovery_plan
        if plan is None:
            continue
        plan_id = plan.get("plan_id")
        if not isinstance(plan_id, str):
            continue
        actions = plan.get("available_actions")
        if not isinstance(actions, list):
            actions = ["apply"] if plan.get("apply_safe") is True else []
        for action in actions:
            if action not in {"apply", "resume", "rollback"}:
                continue
            commands.append(
                f"taskledger migrate recover --ledger-ref {ledger.ledger_ref} "
                f"--action {action} --plan-id {plan_id} --reason "
                '"Reviewed task-directory recovery"'
            )
    return commands


def _task_directory_layout_diagnostic(
    layout: TaskDirectoryLayoutInspection,
) -> tuple[str, str, list[str]]:
    recovery_plans = [
        (ledger, ledger.recovery_plan)
        for ledger in layout.ledgers
        if ledger.recovery_plan is not None
    ]
    remediation = ["Run `taskledger migrate plan` and review its actions."]
    if layout.repairable and recovery_plans:
        ledger, plan = recovery_plans[0]
        recovery_kind = plan.get("recovery_kind")
        if recovery_kind == "mixed_journal_synthesis":
            code = (
                "TASK_DIRECTORY_MIXED_LAYOUT_RECOVERY_PENDING"
                if plan.get("journal_status") is not None
                else "TASK_DIRECTORY_MIXED_LAYOUT_JOURNAL_MISSING"
            )
            message = (
                "A proven mixed task-directory recovery is available for "
                f"ledger {ledger.ledger_ref}."
            )
        elif recovery_kind == "legacy_tombstone_canonicalization":
            code = "TASK_DIRECTORY_LEGACY_TOMBSTONE_DRIFT"
            message = (
                "Validated legacy task tombstones can be canonicalized in "
                f"ledger {ledger.ledger_ref}."
            )
        else:
            code = "TASK_DIRECTORY_LAYOUT_DRIFT"
            message = "Physical task-directory layout requires reconciliation."
        remediation.extend(_task_directory_recovery_commands(layout))
    elif layout.repairable:
        affected = ", ".join(layout.legacy_ledgers) or "storage metadata"
        code = "TASK_DIRECTORY_LAYOUT_DRIFT"
        message = (
            "Physical task-directory layout requires reconciliation "
            f"(declared {layout.declared_version}, expected {layout.target_version}; "
            f"affected: {affected})."
        )
        remediation.append("Run `taskledger migrate apply`.")
    else:
        blocker = None
        for _ledger, plan in recovery_plans:
            plan_blockers = plan.get("blockers")
            if not isinstance(plan_blockers, list):
                continue
            blocker = next(
                (item for item in plan_blockers if isinstance(item, dict)), None
            )
            if blocker is not None:
                break
        diagnostic = next(
            (
                item
                for ledger in layout.ledgers
                for item in ledger.diagnostics
                if item.get("severity") == "error"
            ),
            None,
        )
        if blocker is not None:
            blocker_code = blocker.get("code")
            code = (
                "TASK_DIRECTORY_RECOVERY_COLLISION"
                if blocker_code == "TASKLEDGER_TASK_IDENTITY_CONFLICT"
                else str(
                    blocker_code or "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
                )
            )
            message = str(blocker.get("message", "Task-directory recovery is blocked."))
        elif diagnostic is not None:
            code = str(diagnostic.get("code", "TASK_DIRECTORY_LAYOUT_INVALID"))
            message = str(
                diagnostic.get("message", "Physical task-directory layout is invalid.")
            )
        else:
            code = "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
            message = "Physical task-directory layout contains unsafe entries."
        remediation.append(
            "Resolve the reported blocker, then rerun `taskledger migrate plan`."
        )
    return code, message, remediation


def _project_schema_diagnostics(
    workspace_root: Path,
    inspect_project: Callable[[Path], dict[str, object]],
) -> tuple[list[dict[str, object]], list[str]]:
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
    return project_diagnostics, schema_errors


def inspect_schema(
    workspace_root: Path,
    *,
    inspect_project: Callable[[Path], dict[str, object]] | None = None,
) -> dict[str, object]:
    """Inspect project schema versions and physical storage layout.

    Effects:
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
        elif meta.storage_layout_version == 6:
            error = layout7_migration_handoff(workspace_root)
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
                code, message, remediation = _task_directory_layout_diagnostic(
                    layout_inspection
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
