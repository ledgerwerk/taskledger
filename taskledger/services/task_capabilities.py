"""Read-only task action capability checks."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from taskledger.domain.models import ActorRef, HarnessRef, TaskLock, TaskRecord
from taskledger.domain.states import EXIT_CODE_BAD_INPUT, IMPLEMENTABLE_TASK_STAGES
from taskledger.domain.task import is_archived_task
from taskledger.services.actors import resolve_effective_identity
from taskledger.services.next_action_logic import _implement_resume_command
from taskledger.services.run_store import (
    _current_lock,
    _running_run_details,
    _running_runs,
)
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_queries import dependency_blockers as _dependency_blockers
from taskledger.services.task_queries import optional_run as _optional_run
from taskledger.services.task_views import _task_active_stage
from taskledger.storage.locks import lock_is_expired
from taskledger.storage.task_store import resolve_task


def _archived_blocker(task: TaskRecord) -> dict[str, object]:
    return {
        "kind": "archived_task",
        "message": (
            f"Task {task.id} is archived and read-only. "
            f'Use taskledger task unarchive {task.id} --reason "..." first, '
            "then re-check next-action."
        ),
        "command_hint": (
            f'taskledger task unarchive {task.id} --reason "Restore archived task."'
        ),
    }


def _archived_task_capability(task: TaskRecord, action: str) -> dict[str, object]:
    return {
        "kind": "task_capability",
        "task_id": task.id,
        "action": action,
        "ok": False,
        "reason": "Task is archived and read-only.",
        "active_stage": None,
        "blocking": [_archived_blocker(task)],
    }


def _can_validate(
    workspace_root: Path,
    task: TaskRecord,
    lock: TaskLock | None,
    active_stage: str | None,
) -> tuple[bool, str, list[dict[str, object]]]:
    impl_run = _optional_run(workspace_root, task, task.latest_implementation_run)
    running_validation = _optional_run(workspace_root, task, task.latest_validation_run)
    has_running_validation = (
        running_validation is not None
        and running_validation.run_type == "validation"
        and running_validation.status == "running"
    )
    ok = (
        task.status_stage == "implemented"
        and lock is None
        and active_stage is None
        and not _running_runs(workspace_root, task)
        and not has_running_validation
        and impl_run is not None
        and impl_run.run_type == "implementation"
        and impl_run.status == "finished"
    )
    reason = (
        "Validation is ready."
        if ok
        else (
            "Validation requires implemented state, a finished implementation run, "
            "and no conflicting lock."
        )
    )
    blocking: list[dict[str, object]] = []
    if ok and impl_run is not None:
        from taskledger.services.workspace_snapshot import (
            compare_implementation_snapshot,
        )

        evaluation = compare_implementation_snapshot(workspace_root, task, impl_run)
        if not evaluation.ok:
            ok = False
            reason = "Validation is blocked by implementation snapshot mismatch."
            blocking.append(
                {
                    "kind": "implementation_snapshot",
                    "message": evaluation.message,
                    "reason_code": evaluation.reason_code,
                    "command_hint": evaluation.command_hint,
                    "details": evaluation.details,
                }
            )
    if (
        impl_run is None
        or impl_run.run_type != "implementation"
        or impl_run.status != "finished"
    ):
        blocking.append(
            {
                "kind": "implementation",
                "message": "No finished implementation run is available.",
            }
        )
    if lock is not None:
        blocking.append(
            {
                "kind": "lock",
                "message": f"Task has an active {lock.stage} lock from {lock.run_id}.",
            }
        )
    if has_running_validation and running_validation is not None:
        command_hint = (
            f"taskledger validate resume --task {task.id} "
            f'--run {running_validation.run_id} --reason "..."'
        )
        if (
            lock is not None
            and lock.run_id == running_validation.run_id
            and lock.stage == "validating"
            and lock_is_expired(lock)
        ):
            command_hint = command_hint.replace(
                "--reason", "--repair-expired-lock --reason"
            )
        blocking.append(
            {
                "kind": "validation",
                "message": (
                    f"Validation run {running_validation.run_id} is already running; "
                    "resume it instead of starting a new validation run."
                ),
                "command_hint": command_hint,
            }
        )
    return ok, reason, blocking


def can_perform(
    workspace_root: Path,
    task_ref: str,
    action: str,
    *,
    current_actor: ActorRef | None = None,
    current_harness: HarnessRef | None = None,
) -> dict[str, object]:
    """Report whether a task can enter or resume a lifecycle action.

    Effects:
    environment-read
    filesystem-read
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    if is_archived_task(task):
        return _archived_task_capability(task, action)
    lock = _current_lock(workspace_root, task.id)
    current_actor, current_harness = resolve_effective_identity(
        workspace_root, actor=current_actor, harness=current_harness, cwd=workspace_root
    )
    active_stage = _task_active_stage(workspace_root, task, lock=lock)
    ok = False
    reason = ""
    blocking: list[dict[str, object]] = []
    if action == "plan":
        ok = task.status_stage in {"draft", "plan_review"} and lock is None
        reason = (
            "Planning can start from draft or after plan review."
            if ok
            else (
                "Planning is only available from draft or plan_review "
                "without an active lock."
            )
        )
        if lock is not None:
            blocking.append(
                {
                    "kind": "lock",
                    "message": (
                        f"Task has an active {lock.stage} lock from {lock.run_id}."
                    ),
                }
            )
    elif action == "implement":
        running_runs = _running_runs(workspace_root, task)
        ok = (
            task.status_stage in IMPLEMENTABLE_TASK_STAGES
            and task.accepted_plan_version is not None
            and not _dependency_blockers(workspace_root, task)
            and not running_runs
            and lock is None
            and active_stage is None
        )
        reason = (
            "Implementation is ready."
            if ok
            else (
                "Implementation requires an accepted plan, valid stage, "
                "no conflicting lock, and completed dependencies."
            )
        )
        if task.accepted_plan_version is None:
            blocking.append(
                {"kind": "approval", "message": "No accepted plan version."}
            )
        blocking.extend(
            cast(list[dict[str, object]], _dependency_blockers(workspace_root, task))
        )
        if running_runs:
            running_run = running_runs[0]
            can_resume = (
                running_run.run_type == "implementation"
                and running_run.run_id == task.latest_implementation_run
            )
            blocking.append(
                {
                    "kind": "implementation",
                    "message": (
                        f"Task already has running {running_run.run_type} run "
                        f"{running_run.run_id}; "
                        + (
                            "use taskledger implement resume."
                            if can_resume
                            else "run taskledger doctor."
                        )
                    ),
                    "command_hint": (
                        _implement_resume_command(task.id)
                        if can_resume
                        else "taskledger doctor"
                    ),
                    **_running_run_details(task, running_run, lock),
                }
            )
        if lock is not None:
            blocking.append(
                {
                    "kind": "lock",
                    "message": (
                        f"Task has an active {lock.stage} lock from {lock.run_id}."
                    ),
                }
            )
    elif action in ("implement-resume", "expired-lock-resume"):
        ok, reason, resume_blockers = _check_resume_can_perform(
            action=action,
            task=task,
            lock=lock,
            active_stage=active_stage,
            workspace_root=workspace_root,
            current_actor=current_actor,
            current_harness=current_harness,
        )
        blocking.extend(resume_blockers)
    elif action == "implement-restart":
        validation_run = _optional_run(workspace_root, task, task.latest_validation_run)
        implementation_run = _optional_run(
            workspace_root,
            task,
            task.latest_implementation_run,
        )
        ok = (
            task.status_stage == "failed_validation"
            and task.accepted_plan_version is not None
            and validation_run is not None
            and validation_run.run_type == "validation"
            and validation_run.status in {"failed", "blocked"}
            and validation_run.result in {"failed", "blocked"}
            and implementation_run is not None
            and implementation_run.run_type == "implementation"
            and not _dependency_blockers(workspace_root, task)
            and lock is None
            and active_stage is None
        )
        reason = (
            "Implementation restart is ready."
            if ok
            else (
                "Implementation restart requires failed_validation state, "
                "an accepted plan, recorded failed validation, a previous "
                "implementation run, no conflicting lock, and completed dependencies."
            )
        )
        if task.accepted_plan_version is None:
            blocking.append(
                {"kind": "approval", "message": "No accepted plan version."}
            )
        if (
            validation_run is None
            or validation_run.run_type != "validation"
            or validation_run.status not in {"failed", "blocked"}
            or validation_run.result not in {"failed", "blocked"}
        ):
            blocking.append(
                {
                    "kind": "validation",
                    "message": "No failed validation run is available for restart.",
                }
            )
        if (
            implementation_run is None
            or implementation_run.run_type != "implementation"
        ):
            blocking.append(
                {
                    "kind": "implementation",
                    "message": "No previous implementation run is available.",
                }
            )
        blocking.extend(
            cast(list[dict[str, object]], _dependency_blockers(workspace_root, task))
        )
        if lock is not None:
            blocking.append(
                {
                    "kind": "lock",
                    "message": (
                        f"Task has an active {lock.stage} lock from {lock.run_id}."
                    ),
                }
            )
    elif action == "validate":
        ok, reason, validation_blockers = _can_validate(
            workspace_root, task, lock, active_stage
        )
        blocking.extend(validation_blockers)
    else:
        raise _cli_error(f"Unsupported action: {action}", EXIT_CODE_BAD_INPUT)
    return {
        "kind": "task_capability",
        "task_id": task.id,
        "action": action,
        "ok": ok,
        "reason": reason,
        "active_stage": active_stage,
        "blocking": blocking,
    }


def _check_resume_can_perform(
    *,
    action: str,
    task: TaskRecord,
    lock: TaskLock | None,
    active_stage: str | None,
    workspace_root: Path,
    current_actor: ActorRef,
    current_harness: HarnessRef,
) -> tuple[bool, str, list[dict[str, object]]]:
    blocking: list[dict[str, object]] = []
    implementation_run = _optional_run(
        workspace_root,
        task,
        task.latest_implementation_run,
    )
    dependency_blockers = _dependency_blockers(workspace_root, task)
    if (
        action == "implement-resume"
        and lock is not None
        and lock.stage == "implementing"
        and not lock_is_expired(lock)
        and implementation_run is not None
        and implementation_run.run_type == "implementation"
        and implementation_run.status == "running"
        and lock.run_id == implementation_run.run_id
        and active_stage == "implementation"
        and task.status_stage in {"approved", "implementing"}
        and task.accepted_plan_version is not None
    ):
        from taskledger.services.lock_diagnostics import (
            diagnose_lock,
            lock_owned_by_current_execution,
        )

        if lock_owned_by_current_execution(
            lock,
            current_actor=current_actor,
            current_harness=current_harness,
        ):
            return (
                False,
                (
                    "Implementation is already active in this session; "
                    "continue with todo next."
                ),
                [
                    {
                        "kind": "lock",
                        "message": (
                            "This execution already owns the active implementation "
                            "lock; no reacquisition is needed."
                        ),
                        "command_hint": f"taskledger todo next --task {task.id}",
                    }
                ],
            )
        diagnostics = diagnose_lock(
            lock,
            task_id=task.id,
            current_actor=current_actor,
            current_harness=current_harness,
        )
        if diagnostics.classification == "active_same_actor":
            message = (
                "Matching implementation run is active with a same-actor lock. "
                "Resume is not the next operation."
            )
            return (
                False,
                (
                    "Implementation is already active, so resume is unnecessary. "
                    "Follow next-action and continue the todo when "
                    "continuation_required is true."
                ),
                [
                    {
                        "kind": "already_active",
                        "message": message,
                        "command_hint": f"taskledger next-action --task {task.id}",
                    }
                ],
            )
    if action == "expired-lock-resume":
        ok = (
            task.status_stage in {"approved", "implementing"}
            and task.accepted_plan_version is not None
            and implementation_run is not None
            and implementation_run.run_type == "implementation"
            and implementation_run.status == "running"
            and not dependency_blockers
            and lock is not None
            and lock_is_expired(lock)
            and lock.run_id == implementation_run.run_id
        )
    else:
        ok = (
            task.status_stage in {"approved", "implementing"}
            and task.accepted_plan_version is not None
            and implementation_run is not None
            and implementation_run.run_type == "implementation"
            and implementation_run.status == "running"
            and not dependency_blockers
            and lock is None
            and active_stage is None
        )
    if ok:
        reason = "Implementation resume is ready."
    elif action == "expired-lock-resume":
        reason = (
            "Expired lock resume requires an expired implementation lock "
            "matching the running implementation run."
        )
    else:
        reason = (
            "Implementation resume requires approved or implementing state, "
            "an accepted plan, a running implementation run, no active lock, "
            "and completed dependencies."
        )
    if task.status_stage not in {"approved", "implementing"}:
        blocking.append(
            {
                "kind": "stage",
                "message": (
                    "Implementation resume requires approved or implementing state."
                ),
            }
        )
    if task.accepted_plan_version is None:
        blocking.append({"kind": "approval", "message": "No accepted plan version."})
    if (
        implementation_run is None
        or implementation_run.run_type != "implementation"
        or implementation_run.status != "running"
    ):
        blocking.append(
            {
                "kind": "implementation",
                "message": "No running implementation run is available to resume.",
            }
        )
    blocking.extend(cast(list[dict[str, object]], dependency_blockers))
    if lock is not None and not lock_is_expired(lock):
        blocking.append(
            {
                "kind": "lock",
                "message": (
                    f"Task has an active {lock.stage} lock from {lock.run_id}."
                ),
            }
        )
    if action == "expired-lock-resume" and (lock is None or not lock_is_expired(lock)):
        blocking.append(
            {
                "kind": "lock",
                "message": "No expired implementation lock found for resume.",
            }
        )
    return ok, reason, blocking
