from __future__ import annotations

from pathlib import Path

from taskledger.domain.models import (
    DependencyWaiver,
    PlanRecord,
    TaskRecord,
    TaskRunRecord,
)
from taskledger.domain.states import (
    EXIT_CODE_APPROVAL_REQUIRED,
    EXIT_CODE_DEPENDENCY_BLOCKED,
)
from taskledger.errors import LaunchError
from taskledger.services.task_policy import cli_error
from taskledger.storage.task_store import (
    list_plans,
    load_requirements,
    resolve_plan,
    resolve_run,
    resolve_task,
)


def optional_run(
    workspace_root: Path,
    task: TaskRecord,
    run_id: str | None,
) -> TaskRunRecord | None:
    """Resolve an optional task run, returning none when it is absent.

    Effects:
    filesystem-read
    """
    if run_id is None:
        return None
    try:
        return resolve_run(workspace_root, task.id, run_id)
    except LaunchError:
        return None


def accepted_plan_record_or_none(
    workspace_root: Path,
    task: TaskRecord,
) -> PlanRecord | None:
    """Resolve the task's accepted plan record when it is still accepted.

    Effects:
    filesystem-read
    """
    if task.accepted_plan_version is None:
        return None
    try:
        accepted_plan = resolve_plan(
            workspace_root,
            task.id,
            version=task.accepted_plan_version,
        )
    except LaunchError:
        return None
    if accepted_plan.status != "accepted":
        return None
    return accepted_plan


def dependency_blockers(
    workspace_root: Path,
    task: TaskRecord,
) -> list[dict[str, str]]:
    """Return blockers for dependencies that have not reached done status.

    Effects:
    filesystem-read
    """
    blockers: list[dict[str, str]] = []
    for requirement in load_requirements(workspace_root, task.id).requirements:
        if _has_user_waiver(requirement.waiver):
            continue
        required = resolve_task(
            workspace_root,
            requirement.required_task_uuid or requirement.task_id,
        )
        if required.status_stage != "done":
            blockers.append(
                {
                    "kind": "dependency",
                    "message": (
                        f"Requirement {required.id} is still {required.status_stage}."
                    ),
                }
            )
    return blockers


def _has_user_waiver(waiver: DependencyWaiver | None) -> bool:
    return waiver is not None and waiver.actor.actor_type == "user"


def _latest_plan_or_none(workspace_root: Path, task_id: str) -> PlanRecord | None:
    plans = list_plans(workspace_root, task_id)
    return plans[-1] if plans else None


def ensure_dependencies_done(workspace_root: Path, task: TaskRecord) -> None:
    """Raise a lifecycle error when any required task is incomplete.

    Effects:
    filesystem-read
    """
    blocked: list[str] = []
    for requirement in load_requirements(workspace_root, task.id).requirements:
        if _has_user_waiver(requirement.waiver):
            continue
        required = resolve_task(workspace_root, requirement.task_id)
        if required.status_stage != "done":
            blocked.append(required.id)
    if blocked:
        raise cli_error(
            "Implementation is blocked by incomplete requirements: "
            + ", ".join(blocked),
            EXIT_CODE_DEPENDENCY_BLOCKED,
        )


def _require_accepted_plan_record(
    workspace_root: Path,
    task: TaskRecord,
    *,
    action: str,
) -> PlanRecord:
    if task.accepted_plan_version is None:
        raise cli_error(
            f"{action} requires an accepted plan version.",
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    accepted_plan = accepted_plan_record_or_none(workspace_root, task)
    if accepted_plan is None:
        try:
            stored_plan = resolve_plan(
                workspace_root,
                task.id,
                version=task.accepted_plan_version,
            )
        except LaunchError as exc:
            raise cli_error(
                f"{action} requires a stored accepted plan record.",
                EXIT_CODE_APPROVAL_REQUIRED,
            ) from exc
        if stored_plan.status != "accepted":
            raise cli_error(
                f"{action} requires an accepted plan record.",
                EXIT_CODE_APPROVAL_REQUIRED,
            )
        return stored_plan
    return accepted_plan


__all__ = [
    "accepted_plan_record_or_none",
    "dependency_blockers",
    "optional_run",
]
