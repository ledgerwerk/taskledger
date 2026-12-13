"""Task detail and summary read models."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from taskledger import refs
from taskledger.domain.models import (
    ActiveTaskState,
    TaskLock,
    TaskRecord,
    TaskRunRecord,
)
from taskledger.domain.policies import derive_active_stage
from taskledger.domain.states import EXIT_CODE_BAD_INPUT
from taskledger.domain.task import is_archived_task
from taskledger.errors import LaunchError, NoActiveTask, make_launch_error
from taskledger.refs import file_ref_for_local_id, global_ref_for_local_id
from taskledger.storage.indexes import load_active_locks_from_index
from taskledger.storage.locks import lock_is_expired, read_lock
from taskledger.storage.sidecar_index import load_sidecar_index
from taskledger.storage.task_index import TaskSummaryRecord
from taskledger.storage.task_index import (
    list_task_summaries as list_task_summary_records,
)
from taskledger.storage.task_store import (
    TaskVisibility,
    list_changes,
    list_plans,
    list_questions,
    list_runs,
    list_tasks,
    load_active_task_state,
    load_active_task_state_from_paths,
    load_links,
    load_requirements,
    load_todos,
    resolve_lock,
    resolve_task,
    resolve_taskledger_paths,
    task_lock_path,
)
from taskledger.storage.task_store import (
    resolve_active_task as storage_resolve_active_task,
)


def _summary_active_stage(
    task: TaskSummaryRecord,
    sidecar: dict[str, object] | None,
    lock: TaskLock | None,
) -> str | None:
    if sidecar is None or lock is None:
        return None
    runs = sidecar.get("runs")
    running = runs.get("running") if isinstance(runs, dict) else None
    if not isinstance(running, list) or lock.run_id not in running:
        return None
    if lock.run_type == "planning" and lock.run_id == task.latest_planning_run:
        return "planning"
    if (
        lock.run_type == "implementation"
        and lock.run_id == task.latest_implementation_run
    ):
        return "implementation"
    if lock.run_type == "validation" and lock.run_id == task.latest_validation_run:
        return "validation"
    return None


def list_task_summaries(
    workspace_root: Path,
    *,
    include_archived: bool = False,
    archived_only: bool = False,
    slug: str | None = None,
) -> list[dict[str, object]]:
    """List task summaries with visibility, active-stage, and reference fields.

    Effects:
    filesystem-read
    """
    if include_archived and archived_only:
        raise make_launch_error(
            "Use either include_archived or archived_only, not both.",
            EXIT_CODE_BAD_INPUT,
        )
    visibility: TaskVisibility
    if include_archived:
        visibility = "all"
    elif archived_only:
        visibility = "archived"
    else:
        visibility = "visible"

    paths = resolve_taskledger_paths(workspace_root)
    tasks = list_task_summary_records(paths, visibility=visibility)
    active_locks = {
        lock.task_uuid or lock.task_id: lock
        for lock in load_active_locks_from_index(paths)
    }
    sidecars = load_sidecar_index(paths)
    active_state = load_active_task_state_from_paths(paths)
    active_task_id = active_state.task_id if active_state is not None else None
    ref_context = refs.ref_context_for_workspace(workspace_root)
    slug_filter = slug.strip().lower() if slug and slug.strip() else None
    rows: list[dict[str, object]] = []
    for task in tasks:
        if slug_filter is not None and task.slug != slug_filter:
            continue
        rows.append(
            {
                "id": task.id,
                "global_ref": global_ref_for_local_id(
                    workspace_root, task.id, context=ref_context
                ),
                "file_ref": file_ref_for_local_id(
                    workspace_root, task.id, context=ref_context
                ),
                "slug": task.slug,
                "title": task.title,
                "status": task.status_stage,
                "status_stage": task.status_stage,
                "is_active": task.id == active_task_id,
                "active_stage": _summary_active_stage(
                    task,
                    sidecars.get(task.task_uuid or task.id),
                    active_locks.get(task.task_uuid or task.id),
                ),
                "accepted_plan_version": task.accepted_plan_version,
                "archived": task.archived_at is not None,
                "archived_at": task.archived_at,
            }
        )
    return rows


def resolve_active_task(workspace_root: Path) -> TaskRecord:
    """Resolve the workspace's current active task.

    Effects:
    filesystem-read
    """
    return storage_resolve_active_task(workspace_root)


def show_active_task(workspace_root: Path) -> dict[str, object]:
    """Show the active task and its active-task metadata.

    Effects:
    filesystem-read
    """
    state = load_active_task_state(workspace_root)
    if state is None:
        raise NoActiveTask()
    task = storage_resolve_active_task(workspace_root)
    return _active_task_payload(
        workspace_root,
        task,
        state=state,
        changed=False,
        previous_task_id=state.previous_task_id,
    )


def _show_direct_uuid_task_with_relation_errors(
    workspace_root: Path, ref: str
) -> dict[str, object] | None:
    from taskledger.ids import parse_uuid7
    from taskledger.storage.task_store import (
        load_task_bundle_by_uuid,
        load_task_bundle_details_by_uuid,
        resolve_taskledger_paths,
    )

    try:
        task_uuid = str(parse_uuid7(ref.strip().lower()))
    except ValueError:
        return None
    paths = resolve_taskledger_paths(workspace_root)
    task = load_task_bundle_by_uuid(paths, task_uuid)
    relationship_diagnostics: list[dict[str, object]] = []
    parent_task: dict[str, object] | None = None
    if task.parent_task_id and not task.parent_task_uuid:
        relationship_diagnostics.append(
            {
                "severity": "error",
                "code": "PARENT_TASK_UUID_MISSING",
                "task_id": task.id,
                "task_uuid": task_uuid,
                "parent_task_id": task.parent_task_id,
                "message": (
                    "Parent task is stored only as a legacy alias; direct UUID "
                    "inspection did not resolve aliases."
                ),
            }
        )
    elif task.parent_task_uuid:
        try:
            parent = load_task_bundle_by_uuid(paths, task.parent_task_uuid)
        except LaunchError as exc:
            relationship_diagnostics.append(
                {
                    "severity": "error",
                    "code": "PARENT_TASK_UUID_UNRESOLVED",
                    "task_id": task.id,
                    "task_uuid": task_uuid,
                    "parent_task_uuid": task.parent_task_uuid,
                    "message": str(exc),
                }
            )
        else:
            if task.parent_task_id and task.parent_task_id != parent.id:
                relationship_diagnostics.append(
                    {
                        "severity": "error",
                        "code": "PARENT_TASK_ID_MISMATCH",
                        "task_id": task.id,
                        "task_uuid": task_uuid,
                        "parent_task_id": task.parent_task_id,
                        "parent_task_uuid": task.parent_task_uuid,
                        "resolved_parent_task_id": parent.id,
                        "message": (
                            "Stored parent task ID disagrees with its UUID target."
                        ),
                    }
                )
            else:
                parent_task = {
                    "task_id": parent.id,
                    "task_uuid": parent.task_uuid,
                    "title": parent.title,
                    "slug": parent.slug,
                }
    if not relationship_diagnostics:
        return None
    task, plans, questions, runs, changes = load_task_bundle_details_by_uuid(
        paths, task_uuid
    )
    lock_root = paths.runtime_root / "locks"
    lock_candidates = [lock_root / f"{task_uuid}.yaml"]
    if task.id.startswith("task-"):
        lock_candidates.append(lock_root / f"{task.id}.yaml")
    lock_candidates.append(paths.tasks_dir / task_uuid / "lock.yaml")
    lock_path = next(
        (path for path in lock_candidates if path.is_file()), lock_candidates[0]
    )
    inspection_diagnostics: list[dict[str, object]] = []
    try:
        lock = read_lock(lock_path)
    except LaunchError as exc:
        lock = None
        inspection_diagnostics.append(
            {
                "severity": "warning",
                "code": "TASK_LOCK_READ_FAILED",
                "task_id": task.id,
                "task_uuid": task_uuid,
                "path": str(lock_path),
                "message": str(exc),
            }
        )
    active_stage = (
        _task_active_stage(workspace_root, task, lock=lock, runs=runs)
        if lock is not None
        else None
    )
    relationship_diagnostics.append(
        {
            "severity": "warning",
            "code": "FOLLOW_UP_TASKS_NOT_SCANNED",
            "task_id": task.id,
            "task_uuid": task_uuid,
            "message": (
                "Direct UUID inspection does not enumerate unrelated task bundles."
            ),
        }
    )
    payload: dict[str, object] = {
        "kind": "task",
        "task": _task_payload(workspace_root, task, active_stage=active_stage),
        "lock": lock.to_dict() if lock is not None else None,
        "plans": [plan.to_dict() for plan in plans],
        "questions": [question.to_dict() for question in questions],
        "runs": [run.to_dict() for run in runs],
        "changes": [change.to_dict() for change in changes],
        "parent_task": parent_task,
        "follow_up_tasks": [],
        "relationship_diagnostics": relationship_diagnostics,
    }
    if inspection_diagnostics:
        payload["inspection_diagnostics"] = inspection_diagnostics
    return payload


def show_task(
    workspace_root: Path,
    ref: str,
    *,
    include_archived: bool = False,
) -> dict[str, object]:
    """Show a task with its runs, plans, links, and relationship context.

    Effects:
    filesystem-read
    """
    direct_payload = _show_direct_uuid_task_with_relation_errors(workspace_root, ref)
    if direct_payload is not None:
        return direct_payload

    task = _task_with_sidecars(
        workspace_root,
        resolve_task(workspace_root, ref, include_archived=include_archived),
    )
    lock = read_lock(task_lock_path(resolve_taskledger_paths(workspace_root), task.id))
    plans = list_plans(workspace_root, task.id)
    questions = list_questions(workspace_root, task.id)
    runs = list_runs(workspace_root, task.id)
    changes = list_changes(workspace_root, task.id)
    relationships = build_task_relationship_payload(workspace_root, task)
    active_stage = _task_active_stage(
        workspace_root,
        task,
        lock=lock,
        runs=runs,
    )
    return {
        "kind": "task",
        "task": _task_payload(workspace_root, task, active_stage=active_stage),
        "lock": lock.to_dict() if lock is not None else None,
        "plans": [plan.to_dict() for plan in plans],
        "questions": [question.to_dict() for question in questions],
        "runs": [run.to_dict() for run in runs],
        "changes": [change.to_dict() for change in changes],
        "parent_task": relationships["parent_task"],
        "follow_up_tasks": relationships["follow_up_tasks"],
    }


def _task_with_sidecars(workspace_root: Path, task: TaskRecord) -> TaskRecord:
    return replace(
        task,
        requirements=_task_requirements(workspace_root, task),
        file_links=load_links(workspace_root, task.id).links,
        todos=load_todos(workspace_root, task.id).todos,
    )


def _task_payload(
    workspace_root: Path,
    task: TaskRecord,
    *,
    active_stage: str | None,
) -> dict[str, object]:
    payload = task.to_dict()
    archived = is_archived_task(task)
    payload["archived"] = archived
    payload["visibility"] = "archived" if archived else "visible"
    payload["global_ref"] = global_ref_for_local_id(workspace_root, task.id)
    payload["file_ref"] = file_ref_for_local_id(workspace_root, task.id)
    payload["active_stage"] = active_stage
    return payload


def _active_task_payload(
    workspace_root: Path,
    task: TaskRecord,
    *,
    state: ActiveTaskState,
    changed: bool,
    previous_task_id: str | None,
    active: bool = True,
) -> dict[str, object]:
    return {
        "kind": "active_task",
        "task_id": task.id,
        "task_ref": global_ref_for_local_id(workspace_root, task.id),
        "slug": task.slug,
        "title": task.title,
        "status_stage": task.status_stage,
        "active_stage": _task_active_stage(workspace_root, task) if active else None,
        "active": active,
        "changed": changed,
        "previous_task_id": previous_task_id,
        "state": state.to_dict(),
    }


def _task_active_stage(
    workspace_root: Path,
    task: TaskRecord,
    *,
    lock: TaskLock | None = None,
    runs: list[TaskRunRecord] | None = None,
) -> str | None:
    current_lock = lock or resolve_lock(workspace_root, task.id)
    if current_lock is None or lock_is_expired(current_lock):
        return None
    task_runs = runs if runs is not None else list_runs(workspace_root, task.id)
    return derive_active_stage(current_lock, task_runs)


def _task_requirements(workspace_root: Path, task: TaskRecord) -> tuple[str, ...]:
    return tuple(
        item.task_id for item in load_requirements(workspace_root, task.id).requirements
    )


def _lifecycle_payload(
    command: str,
    task: TaskRecord,
    *,
    warnings: list[str],
    changed: bool,
    plan_version: int | None = None,
    run: TaskRunRecord | None = None,
    lock: TaskLock | None = None,
    result: str | None = None,
) -> dict[str, object]:
    active_stage = (
        derive_active_stage(lock, (run,))
        if lock is not None and run is not None
        else None
    )
    payload: dict[str, object] = {
        "ok": True,
        "command": command,
        "task_id": task.id,
        "status": task.status_stage,
        "status_stage": task.status_stage,
        "active_stage": active_stage,
        "changed": changed,
        "warnings": warnings,
        "lock": lock.to_dict() if lock is not None else None,
    }
    if plan_version is not None:
        payload["plan_version"] = plan_version
    if run is not None:
        payload["run_id"] = run.run_id
        payload["run"] = run.to_dict()
    if result is not None:
        payload["result"] = result
    return payload


def build_task_relationship_payload(
    workspace_root: Path,
    task: TaskRecord,
) -> dict[str, object]:
    """Build parent and follow-up task summaries for one task.

    Effects:
    filesystem-read
    """
    parent_task = None
    if task.parent_task_uuid is not None or task.parent_task_id is not None:
        parent = resolve_task(
            workspace_root, task.parent_task_uuid or task.parent_task_id or ""
        )
        parent_task = _relationship_task_summary(workspace_root, parent)
    follow_up_tasks = [
        _relationship_task_summary(workspace_root, child)
        for child in list_tasks(workspace_root)
        if child.parent_relation == "follow_up"
        and (
            child.parent_task_uuid == task.task_uuid
            or (child.parent_task_uuid is None and child.parent_task_id == task.id)
        )
    ]
    return {
        "parent_task": parent_task,
        "follow_up_tasks": follow_up_tasks,
    }


def _relationship_task_summary(
    workspace_root: Path,
    task: TaskRecord,
) -> dict[str, object]:
    runs = list_runs(workspace_root, task.id)
    lock = read_lock(task_lock_path(resolve_taskledger_paths(workspace_root), task.id))
    active_stage = (
        None
        if lock is None or lock_is_expired(lock)
        else derive_active_stage(lock, runs)
    )
    latest_validation = next(
        (run for run in reversed(runs) if run.run_type == "validation"),
        None,
    )
    return {
        "task_id": task.id,
        "slug": task.slug,
        "title": task.title,
        "status_stage": task.status_stage,
        "active_stage": active_stage,
        "accepted_plan": (
            f"plan-v{task.accepted_plan_version}"
            if task.accepted_plan_version is not None
            else None
        ),
        "accepted_plan_version": task.accepted_plan_version,
        "latest_validation_run": (
            latest_validation.run_id if latest_validation is not None else None
        ),
        "latest_validation_result": (
            latest_validation.result or latest_validation.status
            if latest_validation is not None
            else None
        ),
    }


def _summary_line(text: str | None) -> str | None:
    if text is None:
        return None
    stripped = " ".join(text.split())
    return stripped[:117] + "..." if len(stripped) > 120 else stripped
