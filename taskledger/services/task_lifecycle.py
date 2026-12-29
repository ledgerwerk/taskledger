"""Task lifecycle operations: create, activate, edit, cancel, close, follow-up, record.

These functions were extracted from services/tasks.py to shrink the monolith.
tasks.py re-exports them for backward compatibility.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Literal, cast

from taskledger.domain.models import (
    ActiveTaskState,
    ActorRef,
    CodeChangeRecord,
    FileLink,
    HarnessRef,
    LinkCollection,
    TaskRecord,
    TaskRunRecord,
)
from taskledger.domain.policies import metadata_edit_decision
from taskledger.domain.states import (
    ACTIVE_TASK_STAGES,
    EXIT_CODE_APPROVAL_REQUIRED,
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_INVALID_TRANSITION,
    EXIT_CODE_LOCK_CONFLICT,
    TaskStatusStage,
    normalize_task_status_stage,
    require_transition,
)
from taskledger.errors import LaunchError, LockConflict
from taskledger.ids import next_project_id, unique_slug
from taskledger.services.run_store import (
    _current_lock,
    _release_lock,
    _resumable_implementation_run,
    _stale_lock_error,
)
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_events import default_actor as _default_actor
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.services.task_queries import (
    _latest_plan_or_none,
)
from taskledger.services.task_queries import (
    accepted_plan_record_or_none as _accepted_plan_record_or_none,
)
from taskledger.services.task_queries import optional_run as _optional_run
from taskledger.services.task_views import (
    _active_task_payload,
    _lifecycle_payload,
    _summary_line,
    _task_with_sidecars,
)
from taskledger.storage.locks import lock_is_expired
from taskledger.storage.task_identity import TaskAllocation
from taskledger.storage.task_index import list_task_summaries
from taskledger.storage.task_store import (
    TaskledgerStoragePaths,
    clear_active_task_state,
    list_runs,
    list_tasks,
    load_active_task_state,
    require_mutable_taskledger_layout,
    resolve_task,
    resolve_taskledger_paths,
    save_active_task_state,
    save_change,
    save_links,
    save_run,
    save_task,
    save_task_from_paths,
    task_markdown_path,
)
from taskledger.timeutils import utc_now_iso

# ---------------------------------------------------------------------------
# Internal helpers exclusive to lifecycle operations
# ---------------------------------------------------------------------------


def _allocate_task_identity(paths: TaskledgerStoragePaths) -> TaskAllocation:
    """Reserve a UUIDv7 task bundle and return its current display alias."""
    from taskledger.storage.task_identity import allocate_task_identity

    return allocate_task_identity(paths)


def _actor_for_active_task(actor_type: str) -> ActorRef:
    if actor_type not in {"agent", "user", "system"}:
        raise _cli_error(
            f"Unsupported actor type: {actor_type}",
            EXIT_CODE_BAD_INPUT,
        )
    base = _default_actor()
    return replace(
        base,
        actor_type=cast(Literal["agent", "user", "system"], actor_type),
    )


def _ensure_active_switch_allowed(
    workspace_root: Path,
    task_id: str,
    *,
    force: bool,
    reason: str | None,
) -> None:
    lock = _current_lock(workspace_root, task_id)
    if lock is None or lock_is_expired(lock):
        return
    if force and reason and reason.strip():
        return
    raise LockConflict(
        f"Active task {task_id} has a live {lock.stage} lock from {lock.run_id}. "
        "Pass --force with --reason to switch or clear the active task.",
        task_id=task_id,
        details={"lock": lock.to_dict()},
        remediation=[
            f"taskledger lock show --task {task_id}",
            (
                'Pass --force --reason "..." only if you intend to leave '
                "the lock in place."
            ),
        ],
    )


def _follow_up_description(
    parent: TaskRecord,
    *,
    description: str | None,
    reason: str | None,
) -> str:
    parts: list[str] = []
    if description is not None and description.strip():
        parts.append(description.strip())
    parts.append(f"Follow-up of {parent.id} ({parent.slug}): {parent.title}.")
    if reason is not None and reason.strip():
        parts.append(f"Reason: {reason.strip()}")
    return "\n\n".join(parts)


def _copy_follow_up_links(
    file_links: Sequence[FileLink],
    *,
    copy_files: bool,
    copy_links: bool,
) -> tuple[FileLink, ...]:
    copied: list[FileLink] = []
    for item in file_links:
        is_external = _is_external_task_link(item)
        if is_external and not copy_links:
            continue
        if not is_external and not copy_files:
            continue
        copied.append(
            FileLink(
                path=item.path,
                kind=item.kind,
                label=item.label,
                required_for_validation=item.required_for_validation,
                target_type=item.target_type,
            )
        )
    return tuple(copied)


def _is_external_task_link(link: FileLink) -> bool:
    return link.kind == "other" or "://" in link.path or link.path.startswith("mailto:")


def _infer_uncancel_target(
    workspace_root: Path,
    task: TaskRecord,
) -> TaskStatusStage:
    validation_run = _optional_run(workspace_root, task, task.latest_validation_run)
    if (
        validation_run is not None
        and validation_run.run_type == "validation"
        and validation_run.status in {"failed", "blocked"}
        and validation_run.result in {"failed", "blocked"}
        and _accepted_plan_record_or_none(workspace_root, task) is not None
    ):
        return "failed_validation"
    implementation_run = _optional_run(
        workspace_root,
        task,
        task.latest_implementation_run,
    )
    if (
        implementation_run is not None
        and implementation_run.run_type == "implementation"
        and implementation_run.status == "finished"
    ):
        return "implemented"
    if _accepted_plan_record_or_none(workspace_root, task) is not None:
        return "approved"
    latest_plan = _latest_plan_or_none(workspace_root, task.id)
    if latest_plan is not None and latest_plan.status == "proposed":
        return "plan_review"
    return "draft"


def _validate_uncancel_target(
    workspace_root: Path,
    task: TaskRecord,
    target: TaskStatusStage,
) -> None:
    if target == "draft":
        return
    if target == "plan_review":
        latest_plan = _latest_plan_or_none(workspace_root, task.id)
        if latest_plan is None or latest_plan.status != "proposed":
            raise _cli_error(
                "Uncancel to plan_review requires a proposed plan.",
                EXIT_CODE_INVALID_TRANSITION,
            )
        return
    if target == "approved":
        if _accepted_plan_record_or_none(workspace_root, task) is None:
            raise _cli_error(
                "Uncancel to approved requires an accepted plan record.",
                EXIT_CODE_INVALID_TRANSITION,
            )
        return
    if target == "implemented":
        implementation_run = _optional_run(
            workspace_root,
            task,
            task.latest_implementation_run,
        )
        if (
            implementation_run is None
            or implementation_run.run_type != "implementation"
            or implementation_run.status != "finished"
        ):
            raise _cli_error(
                ("Uncancel to implemented requires a finished implementation run."),
                EXIT_CODE_INVALID_TRANSITION,
            )
        return
    if target == "failed_validation":
        validation_run = _optional_run(workspace_root, task, task.latest_validation_run)
        if _accepted_plan_record_or_none(workspace_root, task) is None:
            raise _cli_error(
                "Uncancel to failed_validation requires an accepted plan record.",
                EXIT_CODE_INVALID_TRANSITION,
            )
        if (
            validation_run is None
            or validation_run.run_type != "validation"
            or validation_run.status not in {"failed", "blocked"}
            or validation_run.result not in {"failed", "blocked"}
        ):
            raise _cli_error(
                (
                    "Uncancel to failed_validation requires a failed or blocked "
                    "validation run."
                ),
                EXIT_CODE_INVALID_TRANSITION,
            )
        return
    raise _cli_error(f"Invalid uncancel target: {target}", EXIT_CODE_BAD_INPUT)


def _uncancel_resumable_implementation_error(
    task: TaskRecord,
    run: TaskRunRecord,
) -> LaunchError:
    command = (
        f"taskledger implement resume --task {task.id} "
        '--reason "Reacquire implementation lock for existing running run."'
    )
    error = LaunchError(
        (
            f"Task {task.id} is not cancelled; it has a running implementation "
            "run with no active lock."
        ),
        remediation=[command],
        details={"run_id": run.run_id, "status_stage": task.status_stage},
        task_id=task.id,
    )
    error.taskledger_exit_code = EXIT_CODE_INVALID_TRANSITION
    error.taskledger_error_code = "INVALID_TRANSITION"
    return error


# ---------------------------------------------------------------------------
# Public lifecycle operations
# ---------------------------------------------------------------------------


def create_task(
    workspace_root: Path,
    *,
    title: str,
    description: str,
    slug: str | None = None,
    priority: str | None = None,
    labels: tuple[str, ...] = (),
    owner: str | None = None,
) -> TaskRecord:
    """Allocate and persist a new task with a stable task identity.

    Effects:
    filesystem-read
    filesystem-write
    system-random
    system-time
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    task_slug = unique_slug(
        slug or title, (item.slug for item in list_task_summaries(paths)), empty="task"
    )
    allocation = _allocate_task_identity(paths)
    task = TaskRecord(
        id=allocation.task_id,
        task_uuid=str(allocation.task_uuid),
        slug=task_slug,
        title=title,
        body=description.strip(),
        description_summary=_summary_line(description),
        priority=priority,
        labels=tuple(dict.fromkeys(labels)),
        owner=owner,
    )
    save_task_from_paths(paths, task)
    _append_event(
        workspace_root,
        task.id,
        "task.created",
        {"slug": task.slug, "title": task.title},
    )
    return task


def create_follow_up_task(
    workspace_root: Path,
    parent_ref: str,
    *,
    title: str,
    description: str | None = None,
    slug: str | None = None,
    labels: tuple[str, ...] = (),
    activate: bool = False,
    copy_files: bool = False,
    copy_links: bool = False,
    reason: str | None = None,
) -> dict[str, object]:
    """Create a follow-up task and optionally make it active.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-random
    system-time
    """
    paths = require_mutable_taskledger_layout(workspace_root)
    parent = _task_with_sidecars(
        workspace_root,
        resolve_task(workspace_root, parent_ref),
    )
    _ensure_not_archived(parent, operation="create follow-up for")
    if parent.status_stage != "done":
        raise _cli_error(
            "Follow-up tasks require a done parent task.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    task_slug = unique_slug(
        slug or title, (item.slug for item in list_task_summaries(paths)), empty="task"
    )
    body = _follow_up_description(parent, description=description, reason=reason)
    copied_links = _copy_follow_up_links(
        parent.file_links,
        copy_files=copy_files,
        copy_links=copy_links,
    )
    allocation = _allocate_task_identity(paths)
    child = TaskRecord(
        id=allocation.task_id,
        task_uuid=str(allocation.task_uuid),
        slug=task_slug,
        title=title,
        body=body,
        description_summary=_summary_line(body),
        labels=tuple(dict.fromkeys((*labels, "follow-up"))),
        file_links=copied_links,
        parent_task_id=parent.id,
        parent_task_uuid=parent.task_uuid,
        parent_relation="follow_up",
    )
    save_task_from_paths(paths, child)
    if copied_links:
        save_links(workspace_root, LinkCollection(task_id=child.id, links=copied_links))
    _append_event(
        workspace_root,
        parent.id,
        "task.follow_up.created",
        {
            "child_task_id": child.id,
            "child_task_uuid": child.task_uuid,
            "child_slug": child.slug,
            "reason": reason,
        },
    )
    _append_event(
        workspace_root,
        child.id,
        "task.created",
        {
            "slug": child.slug,
            "title": child.title,
            "parent_task_id": parent.id,
            "parent_relation": "follow_up",
            "parent_task_uuid": parent.task_uuid,
        },
    )
    if activate:
        activate_task(workspace_root, child.id, reason=reason, actor_type="agent")
    return {
        "kind": "task_follow_up_created",
        "task_id": child.id,
        "slug": child.slug,
        "parent_task_id": parent.id,
        "parent_relation": "follow_up",
        "activated": activate,
        "next_command": (
            "taskledger plan start"
            if activate
            else f'taskledger task activate {child.id} --reason "Start follow-up delta"'
        ),
    }


def list_follow_up_tasks(workspace_root: Path, parent_ref: str) -> list[TaskRecord]:
    """List follow-up tasks linked to a parent task.

    Effects:
    filesystem-read
    """
    parent = resolve_task(workspace_root, parent_ref)
    return [
        task
        for task in list_tasks(workspace_root)
        if (
            task.parent_relation == "follow_up"
            and (
                task.parent_task_uuid == parent.task_uuid
                or (task.parent_task_uuid is None and task.parent_task_id == parent.id)
            )
        )
    ]


def record_completed_task(
    workspace_root: Path,
    *,
    title: str,
    description: str | None = None,
    summary: str,
    slug: str | None = None,
    labels: tuple[str, ...] = (),
    owner: str | None = None,
    changes: tuple[tuple[str, str, str], ...] = (),
    evidence: tuple[str, ...] = (),
    completed_by: ActorRef | None = None,
    recorded_by: ActorRef | None = None,
    harness: HarnessRef | None = None,
    allow_empty_record: bool = False,
    reason: str | None = None,
) -> dict[str, object]:
    """Record a manually completed task directly in done status.

    Creates a task with task_type=recorded, a synthetic finished implementation
    run, code change records, and a finished/passed validation run. Does not
    acquire locks or activate the task.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-random
    system-time
    """
    if not title.strip():
        raise _cli_error("Title must not be empty.", EXIT_CODE_BAD_INPUT)
    if not summary.strip():
        raise _cli_error("Summary must not be empty.", EXIT_CODE_BAD_INPUT)
    if not changes and not evidence and not allow_empty_record:
        raise _cli_error(
            (
                "At least one --change or --evidence is required. "
                'Use --allow-empty-record --reason "..." to record '
                "changes or evidence."
            ),
            EXIT_CODE_BAD_INPUT,
        )
    if allow_empty_record and not (reason or "").strip():
        raise _cli_error("--allow-empty-record requires --reason.", EXIT_CODE_BAD_INPUT)
    # Validate change inputs
    for raw_path, raw_kind, raw_summary in changes:
        if not raw_path.strip():
            raise _cli_error("Change path must not be empty.", EXIT_CODE_BAD_INPUT)
        if not raw_kind.strip():
            raise _cli_error("Change kind must not be empty.", EXIT_CODE_BAD_INPUT)
        if not raw_summary.strip():
            raise _cli_error("Change summary must not be empty.", EXIT_CODE_BAD_INPUT)

    paths = require_mutable_taskledger_layout(workspace_root)
    task_slug = unique_slug(
        slug or title, (item.slug for item in list_task_summaries(paths)), empty="task"
    )
    now = utc_now_iso()
    resolved_completed_by = completed_by or _default_actor()
    resolved_recorded_by = recorded_by or _default_actor()

    allocation = _allocate_task_identity(paths)
    task = TaskRecord(
        id=allocation.task_id,
        task_uuid=str(allocation.task_uuid),
        slug=task_slug,
        title=title.strip(),
        body=(description or "").strip(),
        description_summary=_summary_line(description or title),
        labels=tuple(dict.fromkeys(labels)),
        owner=owner,
        status_stage="done",
        task_type="recorded",
        recorded_at=now,
        recorded_by=resolved_recorded_by,
    )
    save_task_from_paths(paths, task)

    from taskledger.storage.task_store import list_changes as _list_changes

    runs = list_runs(workspace_root, task.id)
    existing_run_ids = [item.run_id for item in runs]

    # Synthetic finished implementation run
    impl_run = TaskRunRecord(
        run_id=next_project_id("run", existing_run_ids),
        task_id=task.id,
        run_type="implementation",
        status="finished",
        started_at=now,
        finished_at=now,
        actor=resolved_completed_by,
        harness=harness,
        summary=summary.strip(),
        worklog=("Recorded completed work after it was performed outside taskledger.",),
    )
    save_run(workspace_root, impl_run)
    existing_run_ids.append(impl_run.run_id)

    # Code change records
    change_ids: list[str] = []
    all_changes = _list_changes(workspace_root, task.id)
    existing_change_ids = [item.change_id for item in all_changes]
    for raw_path, raw_kind, raw_summary in changes:
        change = CodeChangeRecord(
            change_id=next_project_id("change", existing_change_ids),
            task_id=task.id,
            implementation_run=impl_run.run_id,
            timestamp=now,
            kind=raw_kind.strip(),
            path=raw_path.strip(),
            summary=raw_summary.strip(),
        )
        save_change(workspace_root, change)
        change_ids.append(change.change_id)
        existing_change_ids.append(change.change_id)

    # Update implementation run with change refs
    if change_ids:
        impl_run = replace(impl_run, change_refs=tuple(change_ids))
        save_run(workspace_root, impl_run)

    # Synthetic finished/passed validation run if evidence exists
    validation_run: TaskRunRecord | None = None
    if evidence:
        validation_run = TaskRunRecord(
            run_id=next_project_id("run", existing_run_ids),
            task_id=task.id,
            run_type="validation",
            status="finished",
            started_at=now,
            finished_at=now,
            actor=resolved_completed_by,
            harness=harness,
            based_on_implementation_run=impl_run.run_id,
            summary="Recorded validation evidence for manually completed work.",
            evidence=evidence,
            result="passed",
        )
        save_run(workspace_root, validation_run)

    # Update task with run and change refs
    updated = replace(
        task,
        latest_implementation_run=impl_run.run_id,
        latest_validation_run=validation_run.run_id if validation_run else None,
        code_change_log_refs=tuple(change_ids),
    )
    save_task(workspace_root, updated)

    _append_event(
        workspace_root,
        task.id,
        "task.created",
        {"slug": task.slug, "title": task.title, "task_type": "recorded"},
    )
    _append_event(
        workspace_root,
        task.id,
        "task.recorded",
        {
            "task_type": "recorded",
            "recorded_at": now,
            "recorded_by": resolved_recorded_by.to_dict(),
        },
    )
    for cid in change_ids:
        _append_event(
            workspace_root,
            task.id,
            "change.logged",
            {"change_id": cid},
        )
    _append_event(
        workspace_root,
        task.id,
        "implementation.finished",
        {"run_id": impl_run.run_id, "recorded": True},
    )
    if validation_run is not None:
        _append_event(
            workspace_root,
            task.id,
            "validation.finished",
            {
                "run_id": validation_run.run_id,
                "result": "passed",
                "recorded": True,
            },
        )

    return {
        "kind": "recorded_task",
        "task_id": task.id,
        "slug": task.slug,
        "status_stage": "done",
        "task_type": "recorded",
        "implementation_run_id": impl_run.run_id,
        "validation_run_id": validation_run.run_id if validation_run else None,
        "change_ids": change_ids,
        "evidence": list(evidence),
        "next_command": f"taskledger task show {task.id}",
    }


def activate_task(
    workspace_root: Path,
    ref: str,
    *,
    reason: str | None = None,
    actor_type: str = "user",
    force: bool = False,
) -> dict[str, object]:
    """Set the active task after checking locks and lifecycle constraints.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, ref)
    _ensure_not_archived(task, operation="activate")
    previous = load_active_task_state(workspace_root)
    previous_task_id = previous.task_id if previous is not None else None
    previous_task_uuid = previous.task_uuid if previous is not None else None
    if previous_task_id == task.id and previous is not None:
        return _active_task_payload(
            workspace_root,
            task,
            state=previous,
            changed=False,
            previous_task_id=previous.previous_task_id,
        )
    if previous_task_id is not None:
        _ensure_active_switch_allowed(
            workspace_root,
            previous_task_id,
            force=force,
            reason=reason,
        )
    state = ActiveTaskState(
        task_id=task.id,
        task_uuid=task.task_uuid,
        previous_task_uuid=previous_task_uuid,
        activated_by=_actor_for_active_task(actor_type),
        reason=reason,
        previous_task_id=previous_task_id,
    )
    save_active_task_state(workspace_root, state)
    if previous_task_id is not None:
        _append_event(
            workspace_root,
            previous_task_id,
            "task.deactivated",
            {
                "reason": reason,
                "next_task_id": task.id,
                "next_task_uuid": task.task_uuid,
                "forced": force,
            },
        )
    _append_event(
        workspace_root,
        task.id,
        "task.activated",
        {
            "reason": reason,
            "previous_task_id": previous_task_id,
            "previous_task_uuid": previous_task_uuid,
            "forced": force,
        },
    )
    return _active_task_payload(
        workspace_root,
        task,
        state=state,
        changed=True,
        previous_task_id=previous_task_id,
    )


def deactivate_task(
    workspace_root: Path,
    *,
    reason: str,
    actor_type: str = "user",
    force: bool = False,
) -> dict[str, object]:
    """Clear the current active task after checking lock constraints.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    return clear_active_task(
        workspace_root,
        reason=reason,
        actor_type=actor_type,
        force=force,
    )


def clear_active_task(
    workspace_root: Path,
    *,
    reason: str,
    actor_type: str = "user",
    force: bool = False,
) -> dict[str, object]:
    """Clear active-task state, with explicit handling for live locks.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    state = load_active_task_state(workspace_root)
    if state is None:
        from taskledger.errors import NoActiveTask

        raise NoActiveTask()
    _ensure_active_switch_allowed(
        workspace_root,
        state.task_id,
        force=force,
        reason=reason,
    )
    paths = resolve_taskledger_paths(workspace_root)
    if force and not task_markdown_path(paths, state.task_id).is_file():
        if not reason.strip():
            raise LaunchError(
                "Forced deactivation of a missing active task requires a reason."
            )
        clear_active_task_state(workspace_root)
        _append_event(
            workspace_root,
            "*",
            "repair.active_task_cleared",
            {
                "task_id": state.task_id,
                "task_uuid": state.task_uuid,
                "reason": reason.strip(),
                "actor_type": actor_type,
                "forced": True,
            },
        )
        from taskledger.refs import global_ref_for_local_id

        return {
            "kind": "active_task",
            "task_id": state.task_id,
            "task_ref": global_ref_for_local_id(workspace_root, state.task_id),
            "slug": None,
            "title": None,
            "status_stage": None,
            "active_stage": None,
            "active": False,
            "changed": True,
            "previous_task_id": state.previous_task_id,
            "state": state.to_dict(),
            "repair": "cleared_dangling_active_task",
        }
    from taskledger.storage.task_store import (
        resolve_active_task as storage_resolve_active_task,
    )

    task = storage_resolve_active_task(workspace_root)
    clear_active_task_state(workspace_root)
    _append_event(
        workspace_root,
        task.id,
        "task.deactivated",
        {"reason": reason, "forced": force, "actor_type": actor_type},
    )
    return _active_task_payload(
        workspace_root,
        task,
        state=state,
        changed=True,
        previous_task_id=state.previous_task_id,
        active=False,
    )


def edit_task(
    workspace_root: Path,
    ref: str,
    *,
    title: str | None = None,
    description: str | None = None,
    priority: str | None = None,
    owner: str | None = None,
    add_labels: tuple[str, ...] = (),
    remove_labels: tuple[str, ...] = (),
    add_notes: tuple[str, ...] = (),
) -> TaskRecord:
    """Edit task metadata while enforcing the active-lock policy.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, ref)
    _ensure_not_archived(task, operation="edit")
    _enforce_decision(
        metadata_edit_decision(task, _current_lock(workspace_root, task.id))
    )
    labels = [item for item in task.labels if item not in set(remove_labels)]
    for label in add_labels:
        if label not in labels:
            labels.append(label)
    notes = (*task.notes, *[note for note in add_notes if note])
    updated = replace(
        task,
        title=title or task.title,
        body=description.strip() if description is not None else task.body,
        description_summary=(
            _summary_line(description)
            if description is not None
            else task.description_summary
        ),
        priority=priority or task.priority,
        owner=owner or task.owner,
        labels=tuple(labels),
        notes=notes,
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "task.updated",
        {"title": updated.title},
    )
    return updated


def cancel_task(
    workspace_root: Path,
    ref: str,
    *,
    reason: str | None = None,
) -> dict[str, object]:
    """Cancel a task and terminate any run owned by its active stage.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, ref)
    _ensure_not_archived(task, operation="cancel")
    require_transition(task.status_stage, "cancelled")
    from taskledger.storage.locks import read_lock
    from taskledger.storage.task_store import task_lock_path

    lock_path = task_lock_path(resolve_taskledger_paths(workspace_root), task.id)
    lock = read_lock(lock_path)
    active_runs = [
        run
        for run in list_runs(workspace_root, task.id)
        if run.status in {"running", "paused"}
    ]
    expected_run_type = {
        "planning": "planning",
        "implementing": "implementation",
        "validating": "validation",
    }.get(task.status_stage)
    if len(active_runs) > 1:
        raise _cli_error(
            "Task cancellation found multiple nonterminal runs. "
            "Run `taskledger doctor` before retrying",
            EXIT_CODE_INVALID_TRANSITION,
        )
    run = active_runs[0] if active_runs else None
    if run is not None and run.run_type != expected_run_type:
        raise _cli_error(
            (
                f"Task cancellation found a nonterminal {run.run_type} run "
                f"inconsistent with stage {task.status_stage}. "
                "Run `taskledger doctor` before retrying."
            ),
            EXIT_CODE_INVALID_TRANSITION,
        )
    if lock is not None and (
        run is None
        or run.status != "running"
        or lock.run_id != run.run_id
        or lock.stage != task.status_stage
    ):
        raise _cli_error(
            "Task cancellation found a lock/run mismatch. "
            "Run `taskledger doctor` before retrying.",
            EXIT_CODE_LOCK_CONFLICT,
        )

    cancellation_reason = reason.strip() if reason and reason.strip() else "cancelled"
    warnings: list[str] = []
    if run is not None and run.run_type in {"implementation", "validation"}:
        from taskledger.services.external_work_tracking import cancel_external_work_run

        try:
            warnings.extend(
                cancel_external_work_run(workspace_root, task, run, cancellation_reason)
            )
        except LaunchError as exc:
            warnings.append(f"External work cancellation recording failed: {exc}")
    if run is not None:
        now = utc_now_iso()
        save_run(
            workspace_root,
            replace(
                run,
                status="aborted",
                finished_at=now,
                summary=f"Task cancelled: {cancellation_reason}",
            ),
        )
        if lock is None:
            _append_event(
                workspace_root,
                task.id,
                "stage.failed",
                {
                    "stage": task.status_stage,
                    "run_id": run.run_id,
                    "reason": cancellation_reason,
                },
            )

    if lock is not None:
        _release_lock(
            workspace_root,
            task=task,
            expected_stage=lock.stage,
            run_id=lock.run_id,
            target_stage="cancelled",
            event_name="stage.failed",
            extra_data={"reason": cancellation_reason},
            expected_lock_id=lock.lock_id,
        )
        task = resolve_task(workspace_root, ref)
    updated = replace(task, status_stage="cancelled", updated_at=utc_now_iso())
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "task.cancelled",
        {"reason": reason},
    )
    active_state = load_active_task_state(workspace_root)
    if active_state is not None and active_state.task_id == updated.id:
        deactivate_task(
            workspace_root,
            reason=reason or "Task cancelled.",
            actor_type="agent",
        )
    return _lifecycle_payload(
        "task cancel",
        updated,
        warnings=warnings,
        changed=True,
    )


def uncancel_task(
    workspace_root: Path,
    ref: str,
    *,
    target_stage: str | None,
    reason: str,
    actor: ActorRef | None = None,
    allow_agent_uncancel: bool = False,
) -> dict[str, object]:
    """Restore a cancelled task to a validated non-active lifecycle stage.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, ref)
    _ensure_not_archived(task, operation="uncancel")
    if task.status_stage != "cancelled":
        resumable_run = _resumable_implementation_run(
            workspace_root,
            task,
            lock=_current_lock(workspace_root, task.id),
        )
        if resumable_run is not None and task.status_stage == "implementing":
            raise _uncancel_resumable_implementation_error(task, resumable_run)
        raise _cli_error(
            "Only cancelled tasks can be uncancelled.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    lock = _current_lock(workspace_root, task.id)
    if lock is not None:
        if lock_is_expired(lock):
            raise _stale_lock_error(task.id, lock)
        raise _cli_error(
            "Cancelled task has an active lock; repair the lock first.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    orphaned_run = next(
        (
            run
            for run in list_runs(workspace_root, task.id)
            if run.status in {"running", "paused"}
        ),
        None,
    )
    if orphaned_run is not None:
        command = (
            f"taskledger repair run --task {task.id} --run {orphaned_run.run_id} "
            '--reason "Abandon orphaned run after task cancellation."'
        )
        error = LaunchError(
            f"Cancelled task {task.id} has a nonterminal {orphaned_run.run_type} run.",
            remediation=[command],
            details={"run_id": orphaned_run.run_id, "status": orphaned_run.status},
            task_id=task.id,
        )
        error.taskledger_exit_code = EXIT_CODE_INVALID_TRANSITION
        error.taskledger_error_code = "INVALID_TRANSITION"
        raise error
    uncancel_reason = reason.strip()
    if not uncancel_reason:
        raise _cli_error("Uncancel requires --reason.", EXIT_CODE_BAD_INPUT)
    resolved_actor = actor or _default_actor()
    if resolved_actor.actor_type == "system":
        raise _cli_error(
            "System actors cannot uncancel tasks.",
            EXIT_CODE_BAD_INPUT,
        )
    if resolved_actor.actor_type != "user" and not allow_agent_uncancel:
        raise _cli_error(
            "Agent uncancel requires --allow-agent-uncancel and --reason.",
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    target = (
        _infer_uncancel_target(workspace_root, task)
        if target_stage is None
        else normalize_task_status_stage(target_stage)
    )
    if target in ACTIVE_TASK_STAGES or target in {"done", "cancelled"}:
        raise _cli_error(
            f"Invalid uncancel target: {target}",
            EXIT_CODE_BAD_INPUT,
        )
    _validate_uncancel_target(workspace_root, task, target)
    updated = replace(task, status_stage=target, updated_at=utc_now_iso())
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "task.uncancelled",
        {
            "from": "cancelled",
            "to": target,
            "reason": uncancel_reason,
            "actor": resolved_actor.to_dict(),
        },
    )
    return _lifecycle_payload("task uncancel", updated, warnings=[], changed=True)


def close_task(
    workspace_root: Path,
    ref: str,
    *,
    note: str | None = None,
) -> dict[str, object]:
    """Close a completed task and record the actor and closure note.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, ref)
    _ensure_not_archived(task, operation="close")
    if task.status_stage != "done":
        raise _cli_error(
            "Only done tasks can be closed via task close.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if task.closed_at is not None:
        return _lifecycle_payload("task close", task, warnings=[], changed=False)
    closed_at = utc_now_iso()
    updated = replace(
        task,
        closed_at=closed_at,
        closed_by=_default_actor(),
        closure_note=note,
        updated_at=closed_at,
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "task.closed",
        {"closed_at": closed_at, "note": note},
    )
    return _lifecycle_payload("task close", updated, warnings=[], changed=True)
