from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, cast

from taskledger.domain.actor import ActorRef, HarnessRef
from taskledger.domain.models import TaskLock, TaskRecord, TaskRunRecord
from taskledger.domain.states import (
    ACTIVE_TASK_STAGES,
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_INVALID_TRANSITION,
    EXIT_CODE_LOCK_CONFLICT,
    EXIT_CODE_MISSING,
    EXIT_CODE_STALE_LOCK_REQUIRES_BREAK,
    TaskStatusStage,
    normalize_run_type,
)
from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT, next_project_id
from taskledger.services.run_lookup import _current_lock, _require_run
from taskledger.services.task_events import (
    append_task_event,
    default_actor,
    write_broken_lock_audit,
)
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_queries import (
    accepted_plan_record_or_none as _accepted_plan_record_or_none,
)
from taskledger.services.task_queries import optional_run as _optional_run
from taskledger.storage.locks import (
    lock_is_expired,
    lock_status,
    read_lock,
    update_lock,
)
from taskledger.storage.task_store import (
    list_runs,
    load_active_locks,
    remove_lock_from_paths,
    resolve_task,
    resolve_taskledger_paths,
    save_lock_from_paths,
    save_run,
    save_task,
    task_lock_path,
    task_markdown_path,
)
from taskledger.storage.yaml_store import write_yaml_object
from taskledger.timeutils import utc_now_iso


def show_lock(
    workspace_root: Path,
    task_ref: str,
    *,
    current_actor: ActorRef | None = None,
    current_harness: HarnessRef | None = None,
) -> dict[str, object]:
    """Show a task lock and its current-execution diagnostics.

    Effects:
    filesystem-read
    process-identity
    system-time
    """
    from taskledger.services.lock_diagnostics import diagnose_lock
    from taskledger.services.storage_locations import _is_within

    task = resolve_task(workspace_root, task_ref)
    paths = resolve_taskledger_paths(workspace_root)
    lock_path = task_lock_path(paths, task.id)
    lock = read_lock(lock_path)
    diagnostics = diagnose_lock(
        lock,
        task_id=task.id,
        current_actor=current_actor,
        current_harness=current_harness,
    )
    try:
        lock_file_rel = lock_path.relative_to(paths.project_dir).as_posix()
    except ValueError:
        lock_file_rel = (
            f"runtime/{lock_path.relative_to(paths.runtime_root).as_posix()}"
        )
    return {
        "kind": "task_lock",
        "task_id": task.id,
        "lock": lock.to_dict() if lock is not None else None,
        "status": lock_status(lock),
        "diagnostics": diagnostics.to_dict(),
        "storage_root": paths.runtime_root.as_posix(),
        "inside_workspace": _is_within(paths.project_dir, workspace_root),
        "lock_file": lock_file_rel,
    }


def break_lock(
    workspace_root: Path,
    task_ref: str,
    *,
    reason: str,
) -> dict[str, object]:
    """Break a task lock and record audit and task events.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    paths = resolve_taskledger_paths(workspace_root)
    lock_path = task_lock_path(paths, task.id)
    lock = read_lock(lock_path)
    if lock is None:
        raise LaunchError(
            "No active lock exists for the task. "
            "This is normal after plan propose, implement finish, or validate finish. "
            "Run `taskledger next-action` to see what to do next.",
            exit_code=EXIT_CODE_MISSING,
        )
    matching_run = next(
        (
            run
            for run in list_runs(workspace_root, task.id)
            if run.status == "running"
            and lock.run_id == run.run_id
            and lock.stage
            == {
                "planning": "planning",
                "implementation": "implementing",
                "validation": "validating",
            }.get(run.run_type)
        ),
        None,
    )
    broken_lock = replace(
        lock,
        broken_at=utc_now_iso(),
        broken_by=default_actor(),
        broken_reason=reason.strip(),
    )
    recovery_details: dict[str, object] = {}
    if matching_run is not None:
        if matching_run.run_type == "planning":
            next_command = (
                "taskledger repair run "
                f"--task {task.id} --run {matching_run.run_id} "
                '--reason "Planning lock holder was no longer valid."'
            )
        elif matching_run.run_type == "implementation":
            next_command = (
                f"taskledger implement resume --task {task.id} "
                '--reason "Reacquire implementation lock for existing running run."'
            )
        elif matching_run.run_type == "validation":
            next_command = (
                f"taskledger validate resume --task {task.id} "
                f"--run {matching_run.run_id} "
                '--reason "Reacquire validation lock for existing running run."'
            )
        recovery_details = {
            "orphaned_run": {
                "run_id": matching_run.run_id,
                "run_type": matching_run.run_type,
                "status": matching_run.status,
            },
            "next_commands": [next_command],
        }
    audit_path = write_broken_lock_audit(paths, task.id, broken_lock)
    rel_path = audit_path.relative_to(paths.project_dir).as_posix()
    append_task_event(
        workspace_root,
        task.id,
        "lock.broken",
        {"lock_id": lock.lock_id, "reason": reason, "audit_path": rel_path},
    )
    append_task_event(
        workspace_root,
        task.id,
        "repair.lock_broken",
        {"lock_id": lock.lock_id, "reason": reason, "audit_path": rel_path},
    )
    remove_lock_from_paths(paths, task.id)
    return {
        "ok": True,
        "command": "repair lock",
        "task_id": task.id,
        "status_stage": task.status_stage,
        "changed": True,
        "warnings": [],
        **recovery_details,
        "lock": broken_lock.to_dict(),
        "reason": reason,
        "audit_path": rel_path,
    }


def break_orphan_lock(
    workspace_root: Path,
    task_id: str,
    *,
    reason: str,
) -> dict[str, object]:
    """Break a lock whose task record is missing and write recovery audit.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    try:
        task_id_parts = TASK_ID_FORMAT.parse_parts(task_id)
    except ValueError as exc:
        raise LaunchError(f"Invalid task ID for orphan lock: {task_id!r}.") from exc
    if TASK_ID_FORMAT.format(task_id_parts.number) != task_id:
        raise LaunchError(f"Non-canonical task ID for orphan lock: {task_id!r}.")
    if not reason.strip():
        raise LaunchError("Orphan lock repair requires a non-empty reason.")

    paths = resolve_taskledger_paths(workspace_root)
    if task_markdown_path(paths, task_id).is_file():
        raise LaunchError(f"Task {task_id} exists; its lock is not orphaned.")
    lock_path = task_lock_path(paths, task_id)
    lock = read_lock(lock_path)
    if lock is None:
        raise LaunchError(f"No active lock exists for missing task {task_id}.")
    if lock.task_id != task_id:
        raise LaunchError(
            f"Lock {lock_path} identifies task {lock.task_id}, not {task_id}."
        )

    broken_at = utc_now_iso()
    broken_lock = replace(
        lock,
        broken_at=broken_at,
        broken_by=default_actor(),
        broken_reason=reason.strip(),
    )
    timestamp = broken_at.replace(":", "").replace("-", "")
    audit_path = (
        paths.ledger_dir
        / "recovery"
        / "orphan-locks"
        / task_id
        / f"broken-lock-{timestamp}.yaml"
    )
    write_yaml_object(audit_path, broken_lock.to_dict())
    relative_audit_path = audit_path.relative_to(paths.ledger_dir).as_posix()
    append_task_event(
        workspace_root,
        "*",
        "repair.orphan_lock_broken",
        {
            "task_id": task_id,
            "lock_id": lock.lock_id,
            "reason": reason.strip(),
            "audit_path": relative_audit_path,
        },
    )
    remove_lock_from_paths(paths, task_id)
    return {
        "kind": "orphan_lock_repair",
        "task_id": task_id,
        "changed": True,
        "lock": broken_lock.to_dict(),
        "reason": reason.strip(),
        "audit_path": relative_audit_path,
    }


def list_locks(workspace_root: Path) -> dict[str, object]:
    """List persisted task locks with classification and diagnostics.

    Effects:
    filesystem-read
    process-identity
    system-time
    """
    from taskledger.services.lock_inventory import build_lock_inventory
    from taskledger.storage.task_store import resolve_taskledger_paths

    paths = resolve_taskledger_paths(workspace_root)
    inventory = build_lock_inventory(paths)
    entries: list[dict[str, object]] = []
    for entry in inventory.entries:
        entry_dict: dict[str, object] = {
            "task_id": entry.task_id,
            "path": str(entry.path),
            "classification": entry.classification,
        }
        if entry.lock is not None:
            entry_dict.update(entry.lock.to_dict())
            from taskledger.storage.locks import lock_status

            entry_dict["status"] = lock_status(entry.lock)
        if entry.diagnostics is not None:
            entry_dict["diagnostics"] = entry.diagnostics.to_dict()
        if entry.parse_error is not None:
            entry_dict["parse_error"] = entry.parse_error
        entries.append(entry_dict)
    return {
        "kind": "task_lock_list",
        "locks": entries,
        "summary": inventory.to_dict(),
    }


def _start_run(
    workspace_root: Path,
    task: TaskRecord,
    *,
    run_type: str,
    stage: str,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> TaskRunRecord:
    existing_lock = _current_lock(workspace_root, task.id)
    if existing_lock is not None:
        if lock_is_expired(existing_lock):
            raise _stale_lock_error(task.id, existing_lock)
        raise _cli_error(
            _lock_conflict_message(task.id, existing_lock),
            EXIT_CODE_LOCK_CONFLICT,
        )
    running_runs = _running_runs(workspace_root, task)
    if running_runs:
        raise _running_run_conflict_error(task, running_runs[0], existing_lock)
    resolved_actor = actor or default_actor()
    run = TaskRunRecord(
        run_id=next_project_id(
            "run",
            [item.run_id for item in list_runs(workspace_root, task.id)],
        ),
        task_id=task.id,
        run_type=normalize_run_type(run_type),
        actor=resolved_actor,
        harness=harness,
        based_on_plan_version=task.accepted_plan_version or task.latest_plan_version,
    )
    save_run(workspace_root, run)
    _acquire_lock(
        workspace_root,
        task=task,
        stage=stage,
        run=run,
        reason={
            "planning": "plan task",
            "implementation": "implement approved plan",
            "validation": "validate implementation",
        }[run_type],
        actor=resolved_actor,
        harness=harness,
    )
    return run


def _running_runs(workspace_root: Path, task: TaskRecord) -> list[TaskRunRecord]:
    return [
        item for item in list_runs(workspace_root, task.id) if item.status == "running"
    ]


def _lock_matches_run(lock: TaskLock | None, run: TaskRunRecord) -> bool:
    expected_stage = {
        "planning": "planning",
        "implementation": "implementing",
        "validation": "validating",
    }[run.run_type]
    return (
        lock is not None
        and not lock_is_expired(lock)
        and lock.run_id == run.run_id
        and lock.stage == expected_stage
    )


def _running_run_details(
    task: TaskRecord,
    run: TaskRunRecord,
    lock: TaskLock | None,
) -> dict[str, object]:
    return {
        "task_id": task.id,
        "running_run": {
            "run_id": run.run_id,
            "run_type": run.run_type,
            "status": run.status,
            "has_matching_lock": _lock_matches_run(lock, run),
        },
        "suggested_command": "taskledger doctor",
    }


def _running_run_conflict_error(
    task: TaskRecord,
    run: TaskRunRecord,
    lock: TaskLock | None,
    *,
    message: str | None = None,
    error_code: str = "RUNNING_RUN_CONFLICT",
    exit_code: int = EXIT_CODE_LOCK_CONFLICT,
) -> LaunchError:
    lock_phrase = (
        "has a matching active lock"
        if _lock_matches_run(lock, run)
        else "has no matching active lock"
    )
    error = LaunchError(
        message
        or (
            f"Cannot start work for {task.id} because {run.run_type} run "
            f"{run.run_id} is still marked running and {lock_phrase}. "
            "Run `taskledger doctor`."
        ),
        details=_running_run_details(task, run, lock),
        task_id=task.id,
    )
    error.taskledger_exit_code = exit_code
    error.taskledger_error_code = error_code
    error.taskledger_data = error.to_error_payload()
    return error


def _acquire_lock(
    workspace_root: Path,
    *,
    task: TaskRecord,
    stage: str,
    run: TaskRunRecord,
    reason: str,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> TaskLock:
    if stage not in ACTIVE_TASK_STAGES:
        raise _cli_error("Only active stages can acquire locks.", EXIT_CODE_BAD_INPUT)
    paths = resolve_taskledger_paths(workspace_root)
    lock_path = task_lock_path(paths, task.id)
    existing = read_lock(lock_path)
    if existing is not None:
        if lock_is_expired(existing):
            raise _stale_lock_error(task.id, existing)
        if existing.run_id == run.run_id:
            return existing
        raise _cli_error(
            _lock_conflict_message(task.id, existing), EXIT_CODE_LOCK_CONFLICT
        )
    now = datetime.now(timezone.utc)
    resolved_actor = actor or default_actor()
    lock = TaskLock(
        lock_id=_next_lock_id(workspace_root, now),
        task_id=task.id,
        task_uuid=task.task_uuid,
        stage=cast(Literal["planning", "implementing", "validating"], stage),
        run_id=run.run_id,
        created_at=now.isoformat(),
        expires_at=(now + timedelta(hours=2)).isoformat(),
        lease_seconds=7200,
        last_heartbeat_at=now.isoformat(),
        reason=reason,
        holder=resolved_actor,
        actor=resolved_actor,
        harness=harness,
    )
    try:
        save_lock_from_paths(paths, task.id, lock, create_only=True)
    except LaunchError as exc:
        raise _cli_error(
            _lock_conflict_message(task.id, read_lock(lock_path) or lock),
            EXIT_CODE_LOCK_CONFLICT,
        ) from exc
    append_task_event(workspace_root, task.id, "lock.acquired", lock.to_dict())
    append_task_event(
        workspace_root,
        task.id,
        "stage.entered",
        {"stage": stage, "run_id": run.run_id},
    )
    return lock


def _require_matching_active_lock(
    workspace_root: Path,
    *,
    task_id: str,
    expected_stage: str,
    run_id: str,
) -> TaskLock:
    lock = _current_lock(workspace_root, task_id)
    if (
        lock is None
        or lock.stage != expected_stage
        or lock.run_id != run_id
        or lock_is_expired(lock)
    ):
        raise _cli_error(
            f"Task {task_id} has no matching active {expected_stage} lock "
            f"for run {run_id}.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    return lock


def _release_lock(
    workspace_root: Path,
    *,
    task: TaskRecord,
    expected_stage: str,
    run_id: str,
    target_stage: TaskStatusStage,
    event_name: str,
    extra_data: dict[str, object] | None = None,
    delete_only: bool = False,
    expected_lock_id: str | None = None,
) -> None:
    paths = resolve_taskledger_paths(workspace_root)
    lock_path = task_lock_path(paths, task.id)
    lock = read_lock(lock_path)
    if lock is None:
        raise _cli_error(
            f"Task {task.id} has no active {expected_stage} lock to release.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    if (
        lock.stage != expected_stage
        or lock.run_id != run_id
        or (expected_lock_id is not None and lock.lock_id != expected_lock_id)
    ):
        raise _cli_error(
            "Active lock does not match the expected stage/run.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    data = {"stage": expected_stage, "run_id": run_id, **(extra_data or {})}
    append_task_event(workspace_root, task.id, event_name, data)
    remove_lock_from_paths(paths, task.id)
    append_task_event(
        workspace_root,
        task.id,
        "lock.released",
        {"lock_id": lock.lock_id, "stage": expected_stage},
    )
    if delete_only:
        return
    save_task(
        workspace_root,
        replace(task, status_stage=target_stage, updated_at=utc_now_iso()),
    )


def _release_expired_lock(
    workspace_root: Path,
    task_id: str,
    lock: TaskLock,
    *,
    reason: str,
) -> None:
    """Release an expired lock with audit trail, no stage transition."""
    paths = resolve_taskledger_paths(workspace_root)
    # Write broken-lock audit record
    broken = replace(
        lock,
        broken_at=utc_now_iso(),
        broken_reason=reason,
    )
    write_broken_lock_audit(paths, task_id, broken)
    remove_lock_from_paths(paths, task_id)
    append_task_event(
        workspace_root,
        task_id,
        "lock.expired_released",
        {
            "lock_id": lock.lock_id,
            "stage": lock.stage,
            "run_id": lock.run_id,
            "reason": reason,
        },
    )


def _lock_conflict_message(task_id: str, lock: TaskLock) -> str:
    if lock_is_expired(lock):
        return (
            f"Task {task_id} has an expired {lock.stage} lock from {lock.run_id}. "
            "Recover it explicitly with: "
            f'taskledger repair lock --task {task_id} --reason "recover stale '
            f'{lock.stage} lock"'
        )
    return f"Task {task_id} is locked by {lock.run_id} for {lock.stage}."


def _next_lock_id(workspace_root: Path, now: datetime) -> str:
    paths = resolve_taskledger_paths(workspace_root)
    prefix = now.strftime("lock-%Y%m%dT%H%M%SZ")
    existing = [item.lock_id for item in load_active_locks(workspace_root)]
    existing.extend(
        path.stem.removeprefix("broken-")
        for path in paths.tasks_dir.glob("*/audit/broken-lock-*.yaml")
    )
    sequence = sum(1 for item in existing if item.startswith(prefix)) + 1
    return f"{prefix}-{sequence:04d}"


def _stale_lock_error(task_id: str, lock: TaskLock) -> LaunchError:
    error = LaunchError(
        f"Task {task_id} has an expired {lock.stage} lock from {lock.run_id}. "
        "Break it explicitly before continuing."
    )
    error.taskledger_exit_code = EXIT_CODE_STALE_LOCK_REQUIRES_BREAK
    error.taskledger_error_type = "StaleLockRequiresBreak"
    error.taskledger_remediation = [
        (
            f"taskledger repair lock --task {task_id} "
            f'--reason "recover stale {lock.stage} lock"'
        )
    ]
    error.taskledger_data = {
        "task_id": task_id,
        "lock": lock.to_dict(),
    }
    return error


def _require_lock(workspace_root: Path, task_id: str) -> TaskLock:
    lock = _current_lock(workspace_root, task_id)
    if lock is None:
        raise _cli_error("No active lock found.", EXIT_CODE_LOCK_CONFLICT)
    if lock_is_expired(lock):
        raise _stale_lock_error(task_id, lock)
    return lock


def _resumable_implementation_run(
    workspace_root: Path,
    task: TaskRecord,
    *,
    lock: TaskLock | None,
) -> TaskRunRecord | None:
    if lock is not None:
        return None
    run = _optional_run(workspace_root, task, task.latest_implementation_run)
    if (
        run is not None
        and run.run_type == "implementation"
        and run.status == "running"
        and _accepted_plan_record_or_none(workspace_root, task) is not None
    ):
        return run
    return None


def _require_running_run(
    workspace_root: Path,
    task: TaskRecord,
    run_id: str | None,
    *,
    expected_type: str,
) -> TaskRunRecord:
    run = _require_run(workspace_root, task, run_id)
    if run.run_type != expected_type or run.status != "running":
        raise _cli_error(
            f"Task does not have a running {expected_type} run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return run


def renew_lock_lease(
    workspace_root: Path,
    expected_lock: TaskLock,
    *,
    current_actor: ActorRef,
    current_harness: HarnessRef | None,
    now: datetime | None = None,
) -> TaskLock:
    """Extend an active implementation lock lease owned by this execution.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    from taskledger.services.lock_diagnostics import (
        lock_owned_by_current_execution,
    )

    lock_path = task_lock_path(
        resolve_taskledger_paths(workspace_root), expected_lock.task_id
    )
    current_lock = read_lock(lock_path)
    if current_lock is None or current_lock.lock_id != expected_lock.lock_id:
        raise _cli_error(
            f"Implementation lock for task {expected_lock.task_id} "
            "changed before lease renewal.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    if (
        current_lock.stage != "implementing"
        or current_lock.run_id != expected_lock.run_id
    ):
        raise _cli_error(
            f"Implementation lock for task {expected_lock.task_id} "
            "no longer matches its active run.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    if lock_is_expired(current_lock):
        raise _stale_lock_error(expected_lock.task_id, current_lock)
    if not lock_owned_by_current_execution(
        current_lock,
        current_actor=current_actor,
        current_harness=current_harness,
    ):
        raise _cli_error(
            f"Current execution does not own implementation lock "
            f"{current_lock.lock_id}.",
            EXIT_CODE_LOCK_CONFLICT,
        )

    task = resolve_task(workspace_root, current_lock.task_id)
    run = _require_run(workspace_root, task, current_lock.run_id)
    if (
        task.status_stage != "implementing"
        or task.latest_implementation_run != current_lock.run_id
        or run.run_type != "implementation"
        or run.status != "running"
    ):
        raise _cli_error(
            f"Implementation lock {current_lock.lock_id} no longer matches "
            "an active implementation run.",
            EXIT_CODE_LOCK_CONFLICT,
        )

    renewed_at = now or datetime.now(timezone.utc)
    renewed_lock = replace(
        current_lock,
        last_heartbeat_at=renewed_at.isoformat(),
        expires_at=(
            renewed_at + timedelta(seconds=current_lock.lease_seconds)
        ).isoformat(),
    )
    update_lock(lock_path, renewed_lock)
    return renewed_lock


def _lock_for_mutation(workspace_root: Path, task_id: str) -> TaskLock | None:
    lock = _current_lock(workspace_root, task_id)
    if lock is not None and lock_is_expired(lock):
        raise _stale_lock_error(task_id, lock)
    return lock
