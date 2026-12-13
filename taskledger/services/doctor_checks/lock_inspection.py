"""Read-only task lock and run consistency diagnostics."""

from __future__ import annotations

from pathlib import Path

from taskledger.services.doctor_checks.project_inspection import _run_lock_mismatches
from taskledger.services.lock_inventory import build_lock_inventory
from taskledger.storage.task_identity import scan_task_identity_inventory
from taskledger.storage.task_store import resolve_taskledger_paths


def inspect_locks(workspace_root: Path) -> dict[str, object]:
    """Inspect lock records and consistency with task identity and runs.

    Effects:
    filesystem-read
    """
    errors: list[str] = []
    diagnostics: list[dict[str, object]] = []
    try:
        paths = resolve_taskledger_paths(workspace_root)
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        diagnostic = {
            "severity": "error",
            "code": getattr(exc, "code", "LOCK_PATH_RESOLUTION_FAILED"),
            "phase": "lock_inventory",
            "message": message,
            "details": getattr(exc, "details", {}),
        }
        return {
            "kind": "taskledger_lock_inspection",
            "healthy": False,
            "errors": [message],
            "expired_locks": [],
            "run_lock_mismatches": [],
            "summary": {},
            "entries": [],
            "diagnostics": [diagnostic],
        }

    try:
        scan_task_identity_inventory(paths)
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))
        diagnostics.append(
            {
                "severity": "error",
                "code": getattr(exc, "code", "TASK_IDENTITY_SCAN_FAILED"),
                "phase": "task_identity",
                "message": str(exc),
                "details": getattr(exc, "details", {}),
            }
        )
    try:
        inventory = build_lock_inventory(paths)
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))
        diagnostics.append(
            {
                "severity": "error",
                "code": getattr(exc, "code", "LOCK_INVENTORY_FAILED"),
                "phase": "lock_inventory",
                "message": str(exc),
                "details": getattr(exc, "details", {}),
            }
        )
        return {
            "kind": "taskledger_lock_inspection",
            "healthy": False,
            "errors": errors,
            "expired_locks": [],
            "run_lock_mismatches": [],
            "summary": {},
            "entries": [],
            "diagnostics": diagnostics,
        }

    expired_locks: list[dict[str, object]] = []
    stale_locks: list[dict[str, object]] = []
    malformed_locks: list[dict[str, object]] = []
    unverifiable_locks: list[dict[str, object]] = []
    live_locks: list[dict[str, object]] = []
    next_commands: list[str] = []

    for entry in inventory.entries:
        entry_dict = entry.to_dict()
        if entry.is_malformed:
            malformed_locks.append(entry_dict)
            errors.append(f"Malformed lock {entry.path}: {entry.parse_error}")
            diagnostics.append(
                {
                    "severity": "error",
                    "code": "MALFORMED_LOCK",
                    "phase": "lock_inventory",
                    "path": str(entry.path),
                    "message": entry.parse_error or "Malformed lock record.",
                }
            )
            continue
        if entry.identity_unresolved:
            diagnostics.append(
                {
                    "severity": "warning",
                    "code": "LOCK_IDENTITY_UNRESOLVED",
                    "phase": "lock_inventory",
                    "path": str(entry.path),
                    "file_health": entry_dict["file_health"],
                    "lease_state": entry_dict["lease_state"],
                    "identity_status": "unresolved",
                    "identity_error_code": entry.identity_error_code,
                    "message": entry.identity_error,
                }
            )
        classification = entry.classification
        if classification == "expired":
            expired_locks.append(entry_dict)
        elif classification in {
            "active_dead_local_process",
        }:
            stale_locks.append(entry_dict)
        elif classification in {
            "active_unverifiable_remote_or_unknown_process",
            "active_no_pid",
            "active_harness_session",
            "active_other_actor",
        }:
            unverifiable_locks.append(entry_dict)
        elif classification in {
            "active_live_local_process",
            "active_same_actor",
        }:
            live_locks.append(entry_dict)
        else:
            live_locks.append(entry_dict)

    # Collect remediation from stale/expired entries.
    for expired_or_stale in (*expired_locks, *stale_locks):
        diag = expired_or_stale.get("diagnostics", {})
        if isinstance(diag, dict):
            for cmd in diag.get("remediation", []):
                if isinstance(cmd, str) and not cmd.startswith("#"):
                    next_commands.append(cmd)

    try:
        run_lock_mismatches, mismatch_errors = _run_lock_mismatches(paths, inventory)
        errors.extend(mismatch_errors)
    except Exception as exc:  # noqa: BLE001
        run_lock_mismatches = []
        errors.append(str(exc))
        diagnostics.append(
            {
                "severity": "error",
                "code": getattr(exc, "code", "RUN_LOCK_SCAN_FAILED"),
                "phase": "run_lock_consistency",
                "message": str(exc),
                "details": getattr(exc, "details", {}),
            }
        )
    for mismatch in run_lock_mismatches:
        command = mismatch.get("next_command")
        if isinstance(command, str):
            next_commands.append(command)
    healthy = (
        not expired_locks
        and not stale_locks
        and not malformed_locks
        and not unverifiable_locks
        and not run_lock_mismatches
        and not errors
    )

    return {
        "kind": "taskledger_lock_inspection",
        "healthy": healthy,
        "errors": errors,
        "summary": {
            "total": inventory.lock_file_count,
            "live": len(live_locks),
            "expired": len(expired_locks),
            "stale": len(stale_locks),
            "malformed": len(malformed_locks),
            "identity_unresolved": inventory.identity_unresolved_count,
            "unverifiable": len(unverifiable_locks),
        },
        "live_locks": live_locks,
        "expired_locks": expired_locks,
        "stale_locks": stale_locks,
        "malformed_locks": malformed_locks,
        "unverifiable_locks": unverifiable_locks,
        "run_lock_mismatches": run_lock_mismatches,
        "next_commands": list(dict.fromkeys(next_commands)),
        "entries": [e.to_dict() for e in inventory.entries],
        "diagnostics": diagnostics,
    }
