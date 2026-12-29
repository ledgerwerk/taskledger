"""Repair helpers for task records, runs, and planning command changes.

These functions were extracted from services/tasks.py to shrink the monolith.
tasks.py re-exports them for backward compatibility.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Literal, cast

from taskledger.domain.states import (
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_INVALID_TRANSITION,
    EXIT_CODE_LOCK_CONFLICT,
)
from taskledger.errors import LaunchError
from taskledger.services.run_store import (
    _current_lock,
    _lock_matches_run,
    _require_run,
    _running_run_conflict_error,
)
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_queries import optional_run as _optional_run
from taskledger.storage.indexes import rebuild_taskledger_indexes
from taskledger.storage.project_context import require_mutable_project_context
from taskledger.storage.task_store import (
    change_markdown_path,
    list_changes,
    list_runs,
    require_taskledger_layout,
    resolve_task,
    resolve_taskledger_paths,
    save_run,
    save_task,
)
from taskledger.timeutils import utc_now_iso


def reindex(workspace_root: Path) -> dict[str, object]:
    """Rebuild Taskledger indexes and append the repair event.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    context = require_mutable_project_context(workspace_root)
    paths = require_taskledger_layout(workspace_root)
    counts = rebuild_taskledger_indexes(paths)
    _append_event(
        workspace_root,
        "*",
        "repair.index",
        cast(dict[str, object], counts),
    )
    payload: dict[str, object] = {"kind": "taskledger_reindex", "counts": counts}
    if context.cache_recovery is not None:
        payload["cache_recovery"] = context.cache_recovery.to_dict()
    return payload


def repair_task_record(
    workspace_root: Path,
    task_ref: str,
    *,
    reason: str,
) -> dict[str, object]:
    """Record a repair inspection without changing task state.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    if not reason.strip():
        raise _cli_error("Task repair requires --reason.", EXIT_CODE_BAD_INPUT)
    task = resolve_task(workspace_root, task_ref)
    warnings = [("Recorded a repair inspection event only; no task state was changed.")]
    recovery_commands: list[str] = []
    implementation_run = _optional_run(
        workspace_root,
        task,
        task.latest_implementation_run,
    )
    if (
        task.status_stage == "implementing"
        and implementation_run is not None
        and implementation_run.run_type == "implementation"
        and implementation_run.status == "running"
        and _current_lock(workspace_root, task.id) is None
    ):
        recovery_commands.append(
            "taskledger implement resume "
            '--reason "Reacquire implementation lock for existing running run."'
        )
    elif task.status_stage == "cancelled":
        recovery_commands.append(
            "taskledger task uncancel "
            '--reason "Restore the task to a safe durable stage."'
        )
    _append_event(
        workspace_root,
        task.id,
        "repair.task",
        {"reason": reason.strip()},
    )
    return {
        "kind": "task_repair",
        "task_id": task.id,
        "changed": False,
        "reason": reason.strip(),
        "warnings": warnings,
        "recovery_commands": recovery_commands,
    }


def repair_orphaned_planning_run(
    workspace_root: Path,
    task_ref: str,
    *,
    run_id: str | None = None,
    reason: str,
) -> dict[str, object]:
    """Recover an orphaned run without taking over an active lock.

    Planning runs may be explicitly finished. Runs left running on a cancelled
    task may be explicitly abandoned, which makes the task safe to uncancel.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    repair_reason = reason.strip()
    if not repair_reason:
        raise _cli_error("Run repair requires --reason.", EXIT_CODE_BAD_INPUT)
    task = resolve_task(workspace_root, task_ref)
    if task.status_stage == "cancelled" and run_id is None:
        raise _cli_error(
            "Repairing an orphaned run on a cancelled task requires --run.",
            EXIT_CODE_BAD_INPUT,
        )
    selected_run_id = run_id or task.latest_planning_run
    run = _require_run(workspace_root, task, selected_run_id)
    if run.status != "running" and not (
        task.status_stage in {"cancelled", "draft", "plan_review"}
        and run.status == "paused"
    ):
        raise _cli_error(
            "Run repair requires a running run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    active_lock = _current_lock(workspace_root, task.id)
    if active_lock is not None:
        if _lock_matches_run(active_lock, run):
            raise _cli_error(
                "Run repair refuses to change a run with a matching active lock.",
                EXIT_CODE_LOCK_CONFLICT,
            )
        raise _running_run_conflict_error(
            task,
            run,
            active_lock,
            message=(
                "Run repair requires no active lock for the selected run. "
                "Run `taskledger doctor`."
            ),
        )

    new_status: Literal["aborted", "finished"]
    if task.status_stage == "cancelled":
        new_status = "aborted"
        action = "abandoned_cancelled_orphan"
        summary = f"Abandoned after task cancellation: {repair_reason}"
        next_command = (
            f"taskledger task uncancel --task {task.id} --to draft "
            '--reason "Restore the cancelled task to draft."'
        )
    elif run.run_type == "implementation" and task.status_stage in {
        "draft",
        "plan_review",
    }:
        new_status = "aborted"
        action = "abandoned_orphan_run"
        summary = f"Abandoned orphaned implementation run: {repair_reason}"
        next_command = f"taskledger next-action --task {task.id}"
    elif run.run_type == "planning":
        new_status = "finished"
        action = "finished_orphan_run"
        summary = f"Repaired orphaned planning run: {repair_reason}"
        next_command = f"taskledger next-action --task {task.id}"
    else:
        raise _cli_error(
            "Only orphaned planning runs, implementation runs on draft or "
            "plan_review tasks, or runs on cancelled tasks can be repaired.",
            EXIT_CODE_INVALID_TRANSITION,
        )

    save_run(
        workspace_root,
        replace(
            run,
            status=new_status,
            finished_at=utc_now_iso(),
            summary=summary,
        ),
    )
    _append_event(
        workspace_root,
        task.id,
        "repair.run",
        {
            "action": action,
            "run_id": run.run_id,
            "run_type": run.run_type,
            "previous_status": run.status,
            "new_status": new_status,
            "reason": repair_reason,
        },
    )
    rebuild_taskledger_indexes(resolve_taskledger_paths(workspace_root))
    return {
        "kind": "run_repair",
        "action": action,
        "task_id": task.id,
        "run_id": run.run_id,
        "run_type": run.run_type,
        "previous_status": run.status,
        "new_status": new_status,
        "next_command": next_command,
    }


def repair_non_implementation_changes(
    workspace_root: Path,
    task_ref: str,
    *,
    apply: bool = False,
    plan_id: str | None = None,
    reason: str = "",
) -> dict[str, object]:
    """Review or remove change records lacking implementation provenance.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    repair_reason = reason.strip()
    if apply and not repair_reason:
        raise _cli_error(
            "Change-run reconciliation requires --reason when using --apply.",
            EXIT_CODE_BAD_INPUT,
        )
    if apply and not plan_id:
        raise _cli_error(
            "Change-run reconciliation requires a reviewed dry-run --plan-id.",
            EXIT_CODE_BAD_INPUT,
        )
    if not apply and plan_id is not None:
        raise _cli_error(
            "--plan-id is only valid when applying a change-run reconciliation.",
            EXIT_CODE_BAD_INPUT,
        )

    task = resolve_task(workspace_root, task_ref)
    paths = resolve_taskledger_paths(workspace_root)
    run_map = {run.run_id: run for run in list_runs(workspace_root, task.id)}
    candidates: list[dict[str, object]] = []
    source_records: list[tuple[Path, bytes]] = []
    for change in list_changes(workspace_root, task.id):
        run = run_map.get(change.implementation_run)
        if run is not None and run.run_type == "implementation":
            continue
        change_path = change_markdown_path(paths, task.id, change.change_id)
        try:
            raw_record = change_path.read_bytes()
        except OSError as exc:
            raise LaunchError(
                f"Unable to read change record {change.change_id}: {exc}"
            ) from exc
        entry: dict[str, object] = {
            "change_id": change.change_id,
            "implementation_run": change.implementation_run,
            "run_type": run.run_type if run is not None else None,
            "run_status": run.status if run is not None else None,
            "kind": change.kind,
            "path": change.path,
            "summary": change.summary,
            "source_path": change_path.relative_to(paths.tasks_dir).as_posix(),
            "source_sha256": hashlib.sha256(raw_record).hexdigest(),
            "record": change.to_dict(),
        }
        candidates.append(entry)
        source_records.append((change_path, raw_record))

    fingerprint = {
        "task_id": task.id,
        "task_updated_at": task.updated_at,
        "code_change_log_refs": list(task.code_change_log_refs),
        "changes": [
            {
                "change_id": entry["change_id"],
                "implementation_run": entry["implementation_run"],
                "run_type": entry["run_type"],
                "run_status": entry["run_status"],
                "source_sha256": entry["source_sha256"],
            }
            for entry in candidates
        ],
    }
    computed_plan_id = hashlib.sha256(
        json.dumps(fingerprint, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if apply and plan_id != computed_plan_id:
        raise LaunchError(
            (
                "Change-run reconciliation plan changed since dry-run; "
                "inspect a fresh plan."
            ),
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            details={
                "expected_plan_id": plan_id,
                "current_plan_id": computed_plan_id,
            },
        )
    if not candidates:
        return {
            "kind": "change_run_reconciliation",
            "status": "nothing_to_reconcile",
            "task_id": task.id,
            "dry_run": not apply,
            "plan_id": computed_plan_id,
            "changes": [],
        }
    if not apply:
        return {
            "kind": "change_run_reconciliation",
            "status": "dry_run",
            "task_id": task.id,
            "dry_run": True,
            "plan_id": computed_plan_id,
            "changes": candidates,
            "next_command": (
                "taskledger repair change-runs "
                f"--task {task.id} --apply --plan-id {computed_plan_id} "
                '--reason "Preserve misattributed change history."'
            ),
        }

    if _current_lock(workspace_root, task.id) is not None or any(
        run.status == "running" for run in run_map.values()
    ):
        raise _cli_error(
            "Change-run reconciliation requires no active lock or running task run.",
            EXIT_CODE_LOCK_CONFLICT,
        )

    audit_records = [
        {
            **entry,
            "source_record_base64": base64.b64encode(raw_record).decode("ascii"),
        }
        for entry, (_, raw_record) in zip(candidates, source_records, strict=True)
    ]
    audit_event_id = _append_event(
        workspace_root,
        task.id,
        "repair.change_run_reconciliation",
        {
            "action": "preserved_unattributed_change_records",
            "plan_id": computed_plan_id,
            "reason": repair_reason,
            "changes": audit_records,
            "note": (
                "Original change records are preserved here because their recorded "
                "run is not an implementation run; no replacement ownership was "
                "inferred."
            ),
        },
    )
    if audit_event_id is None:
        raise LaunchError(
            "Change-run reconciliation requires task event logging to be enabled."
        )

    reconciled_ids = {str(entry["change_id"]) for entry in candidates}
    updated_refs = tuple(
        ref for ref in task.code_change_log_refs if ref not in reconciled_ids
    )
    if updated_refs != task.code_change_log_refs:
        save_task(
            workspace_root,
            replace(task, code_change_log_refs=updated_refs, updated_at=utc_now_iso()),
        )
    for change_path, _ in source_records:
        change_path.unlink()
    rebuild_taskledger_indexes(paths)
    return {
        "kind": "change_run_reconciliation",
        "status": "reconciled",
        "task_id": task.id,
        "dry_run": False,
        "plan_id": computed_plan_id,
        "reconciled_changes": sorted(reconciled_ids),
        "audit_event_id": audit_event_id,
        "reason": repair_reason,
    }


def repair_planning_command_changes(
    workspace_root: Path,
    task_ref: str,
    *,
    reason: str,
    dry_run: bool = False,
) -> dict[str, object]:
    """Move planning command records to their run worklog when requested.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    repair_reason = reason.strip()
    if not repair_reason:
        raise _cli_error(
            "Planning command changes repair requires --reason.",
            EXIT_CODE_BAD_INPUT,
        )
    task = resolve_task(workspace_root, task_ref)
    paths = resolve_taskledger_paths(workspace_root)
    changes = list_changes(workspace_root, task.id)
    repaired_changes: list[str] = []
    dry_run_summary: list[str] = []

    for change in changes:
        if change.kind != "command":
            continue
        run = _optional_run(workspace_root, task, change.implementation_run)
        if run is None or run.run_type != "planning":
            continue

        repaired_changes.append(change.change_id)
        change_path = change_markdown_path(paths, task.id, change.change_id)

        if not dry_run:
            updated_run = replace(
                run,
                worklog=(*run.worklog, change.summary),
                artifact_refs=(
                    *run.artifact_refs,
                    *(
                        (change.change_id,)
                        if not change.change_id.startswith("artifact_")
                        else ()
                    ),
                ),
            )
            save_run(workspace_root, updated_run)

            if change_path.exists():
                change_path.unlink()

            save_task(
                workspace_root,
                replace(
                    task,
                    code_change_log_refs=tuple(
                        ref
                        for ref in task.code_change_log_refs
                        if ref != change.change_id
                    ),
                    updated_at=utc_now_iso(),
                ),
            )

            _append_event(
                workspace_root,
                task.id,
                "repair.change",
                {
                    "action": "moved_planning_command_to_worklog",
                    "change_id": change.change_id,
                    "run_id": run.run_id,
                    "reason": repair_reason,
                },
            )
        else:
            dry_run_summary.append(
                f"Would move change {change.change_id} summary to "
                f"planning run {run.run_id} worklog"
            )

    if not dry_run:
        rebuild_taskledger_indexes(paths)

    return {
        "kind": "planning_command_changes_repair",
        "task_id": task.id,
        "dry_run": dry_run,
        "repaired_changes": repaired_changes,
        "reason": repair_reason,
        "summary": dry_run_summary if dry_run else None,
    }
