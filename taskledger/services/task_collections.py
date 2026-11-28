"""Task sidecar collection operations: todos, file links, requirements, introductions.

These functions were extracted from services/tasks.py to shrink the monolith.
tasks.py re-exports them for backward compatibility.
"""

from __future__ import annotations

import getpass
from dataclasses import replace
from pathlib import Path

from taskledger.domain.models import (
    ActorRef,
    DependencyRequirement,
    DependencyWaiver,
    FileLink,
    HarnessRef,
    IntroductionRecord,
    LinkCollection,
    RequirementCollection,
    TaskRecord,
    TaskTodo,
    TodoCollection,
)
from taskledger.domain.policies import (
    require_known_actor_role,
    todo_add_decision,
    todo_toggle_decision,
)
from taskledger.domain.states import (
    EXIT_CODE_APPROVAL_REQUIRED,
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_MISSING,
    EXIT_CODE_VALIDATION_FAILED,
    normalize_file_link_kind,
)
from taskledger.errors import LaunchError
from taskledger.ids import next_project_id, slugify_project_ref
from taskledger.refs import global_ref_for_local_id, local_id_from_ref
from taskledger.services.file_links import file_status as build_file_status
from taskledger.services.file_links import (
    refresh_file_baseline as refresh_file_link_baseline,
)
from taskledger.services.file_links import with_baseline
from taskledger.services.next_action_payload import _todo_command_hints
from taskledger.services.run_store import _lock_for_mutation, renew_lock_lease
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_events import default_actor as _default_actor
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.services.task_queries import optional_run as _optional_run
from taskledger.services.task_views import _task_with_sidecars
from taskledger.storage.task_store import (
    list_introductions,
    load_requirements,
    resolve_introduction,
    resolve_task,
    save_introduction,
    save_links,
    save_requirements,
    save_task,
    save_todos,
)
from taskledger.timeutils import utc_now_iso

# ---------------------------------------------------------------------------
# Internal helpers exclusive to collection operations
# ---------------------------------------------------------------------------


def _unique_slug(existing: list[IntroductionRecord], value: str) -> str:
    base = slugify_project_ref(value, empty="task")
    taken = {item.slug for item in existing}
    if base not in taken:
        return base
    suffix = 2
    while f"{base}-{suffix}" in taken:
        suffix += 1
    return f"{base}-{suffix}"


def _normalize_local_id(workspace_root: Path, ref: str, prefix: str) -> str:
    normalized = ref.strip().lower()
    try:
        return local_id_from_ref(workspace_root, normalized, kind=prefix)
    except LaunchError:
        raw_prefix = f"{prefix}-"
        if not normalized.startswith(raw_prefix):
            return normalized
        suffix = normalized.removeprefix(raw_prefix)
        if not suffix.isdigit():
            return normalized
        return f"{prefix}-{int(suffix):04d}"


def _next_todo_payload(task_id: str, todo: TaskTodo) -> dict[str, object]:
    return {
        "kind": "next_todo",
        "task_id": task_id,
        "next_todo_id": todo.id,
        "next_todo": todo.to_dict(),
        "commands": _todo_command_hints(todo.id),
        "can_finish_implementation": False,
    }


# ---------------------------------------------------------------------------
# Introductions
# ---------------------------------------------------------------------------


def create_introduction(
    workspace_root: Path,
    *,
    title: str,
    body: str,
    slug: str | None = None,
    labels: tuple[str, ...] = (),
) -> IntroductionRecord:
    intros = list_introductions(workspace_root)
    intro = IntroductionRecord(
        id=next_project_id("intro", [item.id for item in intros]),
        slug=_unique_slug(intros, slug or title),
        title=title,
        body=body.strip(),
        labels=tuple(dict.fromkeys(labels)),
    )
    save_introduction(workspace_root, intro)
    return intro


def link_introduction(
    workspace_root: Path, task_ref: str, introduction_ref: str
) -> TaskRecord:
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="link introduction on")
    intro = resolve_introduction(workspace_root, introduction_ref)
    updated = replace(
        task,
        introduction_ref=intro.id,
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "task.updated",
        {"introduction_ref": intro.id},
    )
    return updated


# ---------------------------------------------------------------------------
# Requirements / Dependencies
# ---------------------------------------------------------------------------


def add_requirement(
    workspace_root: Path, task_ref: str, required_task_ref: str
) -> TaskRecord:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    _ensure_not_archived(task, operation="add requirement to")
    required = resolve_task(workspace_root, required_task_ref)
    requirement_records = list(load_requirements(workspace_root, task.id).requirements)
    if not any(
        item.required_task_uuid == required.task_uuid
        or (
            item.required_task_uuid is None
            and (item.required_task_id or item.task_id) == required.id
        )
        for item in requirement_records
    ):
        requirement_records.append(
            DependencyRequirement(
                task_id=required.id,
                required_task_id=required.id,
                parent_task_id=task.id,
                required_task_uuid=required.task_uuid,
                parent_task_uuid=task.task_uuid,
            )
        )
    updated = replace(
        task,
        requirements=tuple(
            item.required_task_id or item.task_id for item in requirement_records
        ),
        updated_at=utc_now_iso(),
    )
    save_requirements(
        workspace_root,
        RequirementCollection(
            task_id=updated.id, requirements=tuple(requirement_records)
        ),
    )
    save_task(workspace_root, updated)
    return updated


def remove_requirement(
    workspace_root: Path, task_ref: str, required_task_ref: str
) -> TaskRecord:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    _ensure_not_archived(task, operation="remove requirement from")
    required = resolve_task(workspace_root, required_task_ref)
    requirement_records = tuple(
        item
        for item in load_requirements(workspace_root, task.id).requirements
        if not (
            item.required_task_uuid == required.task_uuid
            or (
                item.required_task_uuid is None
                and (item.required_task_id or item.task_id) == required.id
            )
        )
    )
    updated = replace(
        task,
        requirements=tuple(
            item.required_task_id or item.task_id for item in requirement_records
        ),
        updated_at=utc_now_iso(),
    )
    save_requirements(
        workspace_root,
        RequirementCollection(task_id=updated.id, requirements=requirement_records),
    )
    save_task(workspace_root, updated)
    return updated


def waive_requirement(
    workspace_root: Path,
    task_ref: str,
    required_task_ref: str,
    *,
    actor_type: str,
    reason: str,
) -> TaskRecord:
    if actor_type != "user":
        raise _cli_error(
            "Only user dependency waivers can unblock implementation.",
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    if not reason.strip():
        raise _cli_error("Dependency waiver requires --reason.", EXIT_CODE_BAD_INPUT)
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    _ensure_not_archived(task, operation="waive requirement on")
    required = resolve_task(workspace_root, required_task_ref)
    sidecar = load_requirements(workspace_root, task.id)
    requirements = list(sidecar.requirements)
    for index, item in enumerate(requirements):
        if item.required_task_uuid == required.task_uuid or (
            item.required_task_uuid is None
            and (item.required_task_id or item.task_id) == required.id
        ):
            requirements[index] = replace(
                item,
                required_task_id=required.id,
                parent_task_id=task.id,
                required_task_uuid=required.task_uuid,
                parent_task_uuid=task.task_uuid,
                waiver=DependencyWaiver(
                    actor=ActorRef(
                        actor_type="user",
                        actor_name=getpass.getuser() or "user",
                        tool="manual",
                    ),
                    reason=reason.strip(),
                ),
            )
            break
    else:
        requirements.append(
            DependencyRequirement(
                task_id=required.id,
                required_task_id=required.id,
                parent_task_id=task.id,
                required_task_uuid=required.task_uuid,
                parent_task_uuid=task.task_uuid,
                waiver=DependencyWaiver(
                    actor=ActorRef(
                        actor_type="user",
                        actor_name=getpass.getuser() or "user",
                        tool="manual",
                    ),
                    reason=reason.strip(),
                ),
            )
        )
    save_requirements(
        workspace_root,
        RequirementCollection(task_id=task.id, requirements=tuple(requirements)),
    )
    updated = replace(
        task,
        requirements=tuple(
            item.required_task_id or item.task_id for item in requirements
        ),
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "requirement.waived",
        {
            "required_task_id": required.id,
            "required_task_uuid": required.task_uuid,
            "reason": reason.strip(),
        },
    )
    return updated


# ---------------------------------------------------------------------------
# File links
# ---------------------------------------------------------------------------


def add_file_link(
    workspace_root: Path,
    task_ref: str,
    *,
    path: str,
    kind: str,
    label: str | None = None,
    required_for_validation: bool = False,
    snapshot: bool | None = None,
) -> TaskRecord:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    _ensure_not_archived(task, operation="add file link to")
    links = list(task.file_links)
    existing = next((item for item in links if item.path == path), None)
    if existing is None:
        new_link = FileLink(
            path=path,
            kind=normalize_file_link_kind(kind),
            label=label,
            required_for_validation=required_for_validation,
        )
        if snapshot is not False:
            new_link = with_baseline(new_link, workspace_root)
    else:
        new_link = replace(
            existing,
            kind=normalize_file_link_kind(kind),
            label=label,
            required_for_validation=required_for_validation,
            updated_at=utc_now_iso(),
        )
        if snapshot is True:
            new_link = with_baseline(new_link, workspace_root)
    if existing is not None:
        links = [item for item in links if item.path != path]
    links.append(new_link)
    updated = replace(
        task,
        file_links=tuple(links),
        updated_at=utc_now_iso(),
    )
    save_links(
        workspace_root, LinkCollection(task_id=updated.id, links=updated.file_links)
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "file.linked",
        {
            "path": path,
            "kind": kind,
            "snapshot": snapshot,
            "target_type": new_link.target_type,
        },
    )
    return updated


def remove_file_link(workspace_root: Path, task_ref: str, *, path: str) -> TaskRecord:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    _ensure_not_archived(task, operation="remove file link from")
    remaining = tuple(item for item in task.file_links if item.path != path)
    updated = replace(
        task,
        file_links=remaining,
        updated_at=utc_now_iso(),
    )
    save_links(workspace_root, LinkCollection(task_id=updated.id, links=remaining))
    save_task(workspace_root, updated)
    return updated


def list_file_links(workspace_root: Path, task_ref: str) -> dict[str, object]:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    return {
        "kind": "task_file_links",
        "task_id": task.id,
        "file_links": [item.to_dict() for item in task.file_links],
    }


def file_status(workspace_root: Path, task_ref: str) -> dict[str, object]:
    return build_file_status(workspace_root, task_ref)


def refresh_file_baseline(
    workspace_root: Path,
    task_ref: str,
    *,
    path: str,
    reason: str,
) -> dict[str, object]:
    return refresh_file_link_baseline(
        workspace_root,
        task_ref,
        path,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# Todos
# ---------------------------------------------------------------------------


def add_todo(
    workspace_root: Path,
    task_ref: str,
    *,
    text: str,
    source: str | None = None,
    mandatory: bool = False,
) -> TaskRecord:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    _ensure_not_archived(task, operation="add todo to")
    lock = _lock_for_mutation(workspace_root, task.id)
    # Infer source from active lock unless explicitly provided
    if source is not None:
        resolved_source = source
    elif lock is not None and lock.stage == "planning":
        resolved_source = "planner"
    elif lock is not None and lock.stage == "implementing":
        resolved_source = "implementer"
    else:
        resolved_source = "user"
    actor_role = require_known_actor_role(resolved_source)
    _enforce_decision(
        todo_add_decision(
            task,
            lock,
            actor_role=actor_role,
        )
    )
    todo = TaskTodo(
        id=next_project_id("todo", [item.id for item in task.todos]),
        text=text.strip(),
        source=resolved_source,
        mandatory=mandatory,
        active_at=utc_now_iso()
        if lock is not None and lock.stage == "implementing"
        else None,
    )
    updated = replace(
        task,
        todos=(*task.todos, todo),
        updated_at=utc_now_iso(),
    )
    save_todos(workspace_root, TodoCollection(task_id=updated.id, todos=updated.todos))
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "todo.added",
        {"todo_id": todo.id, "text": todo.text},
    )
    return updated


def set_todo_done(
    workspace_root: Path,
    task_ref: str,
    todo_id: str,
    *,
    done: bool,
    evidence: str | None = None,
    artifacts: tuple[str, ...] = (),
    changes: tuple[str, ...] = (),
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> TaskRecord:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    _ensure_not_archived(task, operation="update todo on")
    normalized_todo_id = _normalize_local_id(workspace_root, todo_id, "todo")
    lock = _lock_for_mutation(workspace_root, task.id)
    resolved_actor = actor or _default_actor()
    _enforce_decision(todo_toggle_decision(task, lock, actor_role="user"))
    renew_implementation_lock = False
    if done and lock is not None and lock.stage == "implementing":
        from taskledger.services.lock_diagnostics import (
            lock_owned_by_current_execution,
        )

        run = _optional_run(workspace_root, task, lock.run_id)
        renew_implementation_lock = (
            lock.task_id == task.id
            and task.status_stage == "implementing"
            and task.latest_implementation_run == lock.run_id
            and run is not None
            and run.run_type == "implementation"
            and run.status == "running"
            and lock_owned_by_current_execution(
                lock, current_actor=resolved_actor, current_harness=harness
            )
        )
    now = utc_now_iso()
    todos = [
        replace(
            todo,
            done=done,
            status="done" if done else "open",
            updated_at=now,
            done_at=now if done else None,
            completed_by=resolved_actor if done else None,
            completed_in_harness=harness if done else None,
            evidence=(
                (*todo.evidence, evidence.strip())
                if done and evidence and evidence.strip()
                else todo.evidence
            ),
            artifact_refs=(*todo.artifact_refs, *artifacts)
            if done
            else todo.artifact_refs,
            change_refs=(*todo.change_refs, *changes) if done else todo.change_refs,
        )
        if todo.id in {todo_id, normalized_todo_id}
        else todo
        for todo in task.todos
    ]
    if not any(todo.id in {todo_id, normalized_todo_id} for todo in task.todos):
        raise _cli_error(f"Todo not found: {todo_id}", EXIT_CODE_MISSING)
    updated = replace(task, todos=tuple(todos), updated_at=now)
    save_todos(workspace_root, TodoCollection(task_id=updated.id, todos=updated.todos))
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "todo.completed" if done else "todo.toggled",
        {
            "todo_id": todo_id,
            "done": done,
            "evidence": evidence,
            "artifacts": list(artifacts),
            "changes": list(changes),
        },
    )
    if renew_implementation_lock and lock is not None:
        renew_lock_lease(
            workspace_root,
            lock,
            current_actor=resolved_actor,
            current_harness=harness,
        )
    return updated


def show_todo(workspace_root: Path, task_ref: str, todo_id: str) -> dict[str, object]:
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    normalized_todo_id = _normalize_local_id(workspace_root, todo_id, "todo")
    for todo in task.todos:
        if todo.id == todo_id or todo.id == normalized_todo_id:
            return {
                "kind": "task_todo",
                "task_id": task.id,
                "task_ref": global_ref_for_local_id(workspace_root, task.id),
                "todo": {
                    **todo.to_dict(),
                    "global_ref": global_ref_for_local_id(
                        workspace_root,
                        todo.id,
                    ),
                },
            }
    raise _cli_error(f"Todo not found: {todo_id}", EXIT_CODE_MISSING)


def todo_status(workspace_root: Path, task_ref: str) -> dict[str, object]:
    """Get todo status and progress for a task."""
    task = resolve_task(workspace_root, task_ref)
    return _build_todo_gate_report(workspace_root, task)


def next_todo(workspace_root: Path, task_ref: str) -> dict[str, object]:
    """Get the next unfinished todo for a task."""
    task = _task_with_sidecars(workspace_root, resolve_task(workspace_root, task_ref))
    todos = task.todos

    # Prefer active todos first, then first open todo
    for todo in todos:
        if not todo.done and hasattr(todo, "status") and todo.status == "active":
            return _next_todo_payload(task.id, todo)

    for todo in todos:
        if not todo.done:
            return _next_todo_payload(task.id, todo)

    return {
        "kind": "next_todo",
        "task_id": task.id,
        "next_todo_id": None,
        "next_todo": None,
        "commands": [],
        "can_finish_implementation": True,
    }


def _build_todo_gate_report(
    workspace_root: Path, task: TaskRecord
) -> dict[str, object]:
    """Build a report of todo completion status for finish gate validation."""
    task = _task_with_sidecars(workspace_root, task)
    todos = task.todos
    open_todos = [
        todo.id
        for todo in todos
        if not todo.done
        and todo.status not in {"done", "skipped"}
        and (
            not todo.mandatory
            or todo.active_at is not None
            or todo.source == "plan"
            or todo.source_plan_id is not None
        )
    ]
    blockers = [
        {
            "kind": "todo_open",
            "ref": todo_id,
            "message": f"Todo {todo_id} is not done.",
            "command_hint": f'taskledger todo done {todo_id} --evidence "..."',
        }
        for todo_id in open_todos
    ]
    return {
        "kind": "todo_gate_report",
        "task_id": task.id,
        "total": len(todos),
        "done": len(todos) - len(open_todos),
        "open_todos": open_todos,
        "blockers": blockers,
        "can_finish_implementation": not open_todos,
    }


def _require_todos_complete_for_implementation_finish(
    workspace_root: Path, task: TaskRecord
) -> None:
    """Enforce that all todos are done before finishing implementation."""
    report = _build_todo_gate_report(workspace_root, task)
    if report["can_finish_implementation"]:
        return
    error = LaunchError("Cannot finish implementation because todos are incomplete.")
    error.taskledger_exit_code = EXIT_CODE_VALIDATION_FAILED
    error.taskledger_error_code = "IMPLEMENTATION_TODOS_INCOMPLETE"
    error.taskledger_data = report
    raise error


def _normalize_todo_text(text: str) -> str:
    return " ".join(text.casefold().split())
