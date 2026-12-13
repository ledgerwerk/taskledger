from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from taskledger.domain.lock import TaskLock
from taskledger.domain.models import ActorRef, HarnessRef, TaskRecord, TaskRunRecord
from taskledger.domain.states import EXIT_CODE_LOCK_CONFLICT
from taskledger.errors import LaunchError
from taskledger.services.run_store import (
    _acquire_lock,
    _current_lock,
    _release_expired_lock,
    _stale_lock_error,
)
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_queries import (
    ensure_dependencies_done as _ensure_dependencies_done,
)
from taskledger.storage.locks import lock_is_expired


def _active_lock_blocks_resume_error(
    task_id: str,
    lock: TaskLock,
    *,
    current_actor: ActorRef | None,
    current_harness: HarnessRef | None,
) -> LaunchError:
    """Build a diagnostics-aware error for a non-expired active lock."""
    from taskledger.services.lock_diagnostics import diagnose_lock

    diagnostics = diagnose_lock(
        lock,
        task_id=task_id,
        current_actor=current_actor,
        current_harness=current_harness,
    )
    holder = lock.holder
    pid_part = f" pid={holder.pid}" if holder.pid else ""
    message = (
        "Implementation resume cannot reacquire a non-expired active lock. "
        f"Task {task_id} has a non-expired {lock.stage} lock for "
        f"{lock.run_id} held by {holder.actor_type}:{holder.actor_name}"
        f"{pid_part}. {diagnostics.summary} "
        "--repair-expired-lock only applies after the lock expires."
    )
    remediation = list(diagnostics.remediation) or [
        f"taskledger lock show --task {task_id}"
    ]
    error = LaunchError(message)
    error.taskledger_exit_code = EXIT_CODE_LOCK_CONFLICT
    error.taskledger_error_code = "LOCK_CONFLICT"
    error.taskledger_data = {
        "task_id": task_id,
        "lock": lock.to_dict(),
        "diagnostics": diagnostics.to_dict(),
    }
    error.taskledger_remediation = remediation
    return error


@dataclass(frozen=True)
class ResumeLockResult:
    """Result metadata for reacquiring a task run's lock.

    Effects:
    pure
    """

    lock: TaskLock
    already_active: bool = False
    repaired_expired_lock: bool = False
    previous_lock_id: str | None = None


def reacquire_run_lock(
    workspace_root: Path,
    *,
    task: TaskRecord,
    run: TaskRunRecord,
    expected_stage: str,
    reason: str,
    actor: ActorRef,
    harness: HarnessRef | None,
    repair_expired_lock: bool,
) -> ResumeLockResult:
    """Reacquire the matching active-stage lock for an existing running run.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    existing = _current_lock(workspace_root, task.id)
    previous_lock_id: str | None = None
    if existing is not None:
        matches = existing.run_id == run.run_id and existing.stage == expected_stage
        if lock_is_expired(existing):
            if not repair_expired_lock:
                raise _stale_lock_error(task.id, existing)
            if not matches:
                raise _cli_error(
                    "Expired lock does not match the selected running run and stage.",
                    EXIT_CODE_LOCK_CONFLICT,
                )
            previous_lock_id = existing.lock_id
            _release_expired_lock(
                workspace_root,
                task.id,
                existing,
                reason=f"Expired lock released for resume: {reason}",
            )
        else:
            from taskledger.services.lock_diagnostics import (
                lock_owned_by_current_execution,
            )

            if matches and lock_owned_by_current_execution(
                existing, current_actor=actor, current_harness=harness
            ):
                return ResumeLockResult(lock=existing, already_active=True)
            if expected_stage == "implementing":
                raise _active_lock_blocks_resume_error(
                    task.id,
                    existing,
                    current_actor=actor,
                    current_harness=harness,
                )
            try:
                from taskledger.services.lock_diagnostics import diagnose_lock

                diagnostics = diagnose_lock(
                    existing,
                    task_id=task.id,
                    current_actor=actor,
                    current_harness=harness,
                )
                remediation = list(diagnostics.remediation)
                summary = diagnostics.summary
            except (ImportError, AttributeError):
                remediation = []
                summary = ""
            error = _cli_error(
                f"Cannot resume run {run.run_id}; task {task.id} has a non-expired "
                f"{existing.stage} lock for run {existing.run_id}. {summary}",
                EXIT_CODE_LOCK_CONFLICT,
            )
            error.taskledger_remediation = remediation or [
                f"taskledger lock show --task {task.id}"
            ]
            raise error

    if expected_stage == "implementing":
        _ensure_dependencies_done(workspace_root, task)

    lock = _acquire_lock(
        workspace_root,
        task=task,
        stage=expected_stage,
        run=run,
        reason=reason,
        actor=actor,
        harness=harness,
    )
    return ResumeLockResult(
        lock=lock,
        repaired_expired_lock=previous_lock_id is not None,
        previous_lock_id=previous_lock_id,
    )
