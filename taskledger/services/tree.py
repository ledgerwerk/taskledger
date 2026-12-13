"""Read-only project-scoped tree view of Taskledger tasks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from taskledger.domain.models import TaskLock, TaskRecord
from taskledger.domain.policies import derive_active_stage
from taskledger.storage.locks import lock_is_expired
from taskledger.storage.project_context import load_project_context
from taskledger.storage.task_store import (
    list_changes,
    list_plans,
    list_questions,
    list_releases,
    list_runs,
    list_tasks,
    load_active_locks,
    load_active_task_state,
    load_todos,
    resolve_task,
    task_numeric_sort_key,
)


@dataclass(slots=True, frozen=True)
class TreeOptions:
    """Select task-tree scope, detail level, and rendering mode.

    Effects:
    pure
    """

    task_ref: str | None = None
    details: bool = False
    plain: bool = False
    include_archived: bool = False


# ---------------------------------------------------------------------------
# Build tree payload
# ---------------------------------------------------------------------------


def build_tree(workspace_root: Path, options: TreeOptions) -> dict[str, Any]:
    """Build a project or task-subtree payload from stored records.

    Effects:
    filesystem-read
    system-time
    """
    context = load_project_context(workspace_root)
    active_state = load_active_task_state(workspace_root)
    active_task_id = active_state.task_id if active_state else None
    project_tree = _build_ledger(
        workspace_root,
        is_current=True,
        active_task_id=active_task_id,
        task_ref=options.task_ref,
        details=options.details,
        include_archived=options.include_archived,
    )
    return {
        "kind": "taskledger_tree",
        "workspace_root": str(context.project_root),
        "scope": "task_subtree" if options.task_ref else "project",
        "active_task_id": project_tree["active_task_id"],
        "next_task_id": project_tree["next_task_id"],
        "task_count": project_tree["task_count"],
        "release_count": project_tree["release_count"],
        "releases": project_tree["releases"],
        "tasks": project_tree["tasks"],
        "orphaned_children": project_tree["orphaned_children"],
        "include_archived": options.include_archived,
        "details": options.details,
    }


def _build_ledger(
    workspace_root: Path,
    *,
    is_current: bool,
    active_task_id: str | None,
    task_ref: str | None,
    details: bool,
    include_archived: bool,
) -> dict[str, Any]:
    all_tasks = list_tasks(workspace_root)
    tasks = (
        all_tasks
        if include_archived
        else [task for task in all_tasks if task.archived_at is None]
    )
    releases = list_releases(workspace_root)

    locks = load_active_locks(workspace_root) if is_current else []
    lock_by_task: dict[str, TaskLock] = {}
    for lock in locks:
        if not lock_is_expired(lock):
            lock_by_task[lock.task_id] = lock

    next_task_id = _compute_next_task_id(all_tasks)

    task_nodes, orphans = _build_task_nodes(
        tasks,
        workspace_root=workspace_root,
        active_task_id=active_task_id,
        lock_by_task=lock_by_task,
        is_current=is_current,
        details=details,
        task_ref=task_ref,
    )

    release_nodes = [
        {
            "version": r.version,
            "boundary_task_id": r.boundary_task_id,
            "previous_version": r.previous_version,
        }
        for r in releases
    ]

    return {
        "active_task_id": active_task_id,
        "next_task_id": next_task_id,
        "task_count": len(tasks),
        "release_count": len(releases),
        "releases": release_nodes,
        "tasks": task_nodes,
        "orphaned_children": orphans,
    }


def _compute_next_task_id(tasks: list[TaskRecord]) -> str | None:
    if not tasks:
        return None
    max_num = 0
    for t in tasks:
        m = re.fullmatch(r"task-(\d+)", t.id)
        if m:
            max_num = max(max_num, int(m.group(1)))
    if max_num == 0:
        return None
    return f"task-{max_num + 1:04d}"


def _build_task_nodes(
    tasks: list[TaskRecord],
    *,
    workspace_root: Path,
    active_task_id: str | None,
    lock_by_task: dict[str, TaskLock],
    is_current: bool,
    details: bool,
    task_ref: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tasks_by_id = {t.id: t for t in tasks}
    tasks_by_uuid = {t.task_uuid: t for t in tasks if t.task_uuid is not None}
    children_by_parent: dict[str, list[TaskRecord]] = {t.id: [] for t in tasks}
    roots: list[TaskRecord] = []
    orphans: list[TaskRecord] = []

    for task in tasks:
        parent = (
            tasks_by_uuid.get(task.parent_task_uuid)
            if task.parent_task_uuid is not None
            else tasks_by_id.get(task.parent_task_id or "")
        )
        if parent is not None:
            children_by_parent[parent.id].append(task)
        elif task.parent_task_uuid or task.parent_task_id:
            orphans.append(task)
        else:
            roots.append(task)

    # If task_ref is specified, filter to that task's subtree
    if task_ref:
        try:
            target = resolve_task(workspace_root, task_ref, include_archived=True)
        except Exception:  # noqa: BLE001
            return [], []
        # Collect all descendants
        subtree_ids = _collect_subtree_ids(target.id, children_by_parent)
        subtree_ids.add(target.id)
        roots = [t for t in roots if t.id in subtree_ids]
        # Also check if the target is a child of some parent
        if (
            target.parent_task_uuid in tasks_by_uuid
            if target.parent_task_uuid is not None
            else target.parent_task_id in tasks_by_id
        ):
            # Target is a child; make it a root in the subtree view
            roots = [target]
        filtered_orphans = [o for o in orphans if o.id in subtree_ids]
        orphans = filtered_orphans
        # Update children_by_parent to only include subtree
        children_by_parent = {
            tid: [c for c in cs if c.id in subtree_ids]
            for tid, cs in children_by_parent.items()
            if tid in subtree_ids
        }

    def _active_stage(task_id: str) -> str | None:
        if not is_current:
            return None
        lock = lock_by_task.get(task_id)
        if lock is None:
            return None
        runs = list_runs(workspace_root, task_id)
        return derive_active_stage(lock, runs)

    def _counts(task_id: str) -> dict[str, Any] | None:
        if not details:
            return None
        todo_col = load_todos(workspace_root, task_id)
        total = len(todo_col.todos)
        done = sum(1 for t in todo_col.todos if t.done)
        plans = list_plans(workspace_root, task_id)
        questions = list_questions(workspace_root, task_id)
        runs_list = list_runs(workspace_root, task_id)
        changes = list_changes(workspace_root, task_id)
        has_lock = task_id in lock_by_task
        return {
            "plans": len(plans),
            "questions": len(questions),
            "runs": len(runs_list),
            "changes": len(changes),
            "todos": {
                "total": total,
                "done": done,
                "open": total - done,
            },
            "has_lock": has_lock,
        }

    visited: set[str] = set()

    def node(task: TaskRecord) -> dict[str, Any]:
        if task.id in visited:
            return {"id": task.id, "_cycle": True}
        visited.add(task.id)
        children = sorted(
            children_by_parent.get(task.id, []),
            key=lambda t: task_numeric_sort_key(t.id),
        )
        return {
            "id": task.id,
            "slug": task.slug,
            "title": task.title,
            "status_stage": task.status_stage,
            "archived": task.archived_at is not None,
            "active_stage": _active_stage(task.id),
            "is_active": task.id == active_task_id,
            "task_type": task.task_type,
            "parent_task_id": task.parent_task_id,
            "parent_relation": task.parent_relation,
            "counts": _counts(task.id),
            "children": [node(c) for c in children],
        }

    root_nodes = [
        node(t) for t in sorted(roots, key=lambda t: task_numeric_sort_key(t.id))
    ]
    orphan_nodes = [
        node(t) for t in sorted(orphans, key=lambda t: task_numeric_sort_key(t.id))
    ]
    return root_nodes, orphan_nodes


def _collect_subtree_ids(
    root_id: str,
    children_by_parent: dict[str, list[TaskRecord]],
) -> set[str]:
    ids: set[str] = set()
    stack = [root_id]
    while stack:
        tid = stack.pop()
        if tid in ids:
            continue
        ids.add(tid)
        for child in children_by_parent.get(tid, []):
            stack.append(child.id)
    return ids


# ---------------------------------------------------------------------------
# Render tree text
# ---------------------------------------------------------------------------

_UNICODE = {"mid": "├─ ", "last": "└─ ", "pipe": "│  ", "space": "   "}
_ASCII = {"mid": "+- ", "last": "`- ", "pipe": "|  ", "space": "   "}


def render_tree_text(payload: dict[str, Any], *, plain: bool = False) -> str:
    """Render a tree payload as Unicode or plain ASCII text.

    Effects:
    pure
    """
    glyphs = _ASCII if plain else _UNICODE
    lines: list[str] = ["TASKLEDGER TREE", str(payload["workspace_root"])]
    active = payload.get("active_task_id")
    lines.append(
        f"Project tasks={payload.get('task_count', 0)} active={active or 'none'}"
    )
    if payload.get("next_task_id"):
        lines.append(f"  next={payload['next_task_id']}")

    releases = payload.get("releases", [])
    tasks = payload.get("tasks", [])
    orphaned_raw = payload.get("orphaned_children", [])
    orphaned = orphaned_raw if isinstance(orphaned_raw, list) else []
    task_values = tasks if isinstance(tasks, list) else []
    sections = []
    if isinstance(releases, list) and releases:
        sections.append(("releases", releases))
    if task_values or orphaned:
        sections.append(("tasks", task_values))
    for index, (name, values) in enumerate(sections):
        is_last = index == len(sections) - 1
        branch = glyphs["last"] if is_last else glyphs["mid"]
        prefix = glyphs["space"] if is_last else glyphs["pipe"]
        lines.append(f"{branch}{name}")
        if name == "releases":
            for item_index, release in enumerate(values):
                item_branch = (
                    glyphs["last"] if item_index == len(values) - 1 else glyphs["mid"]
                )
                lines.append(
                    f"{prefix}{item_branch}{release['version']} -> "
                    f"{release['boundary_task_id']}"
                )
        else:
            for item_index, task in enumerate(values):
                _render_task_node(
                    lines,
                    task,
                    prefix,
                    item_index == len(values) - 1 and not orphaned,
                    glyphs,
                )
            if orphaned:
                orphan_prefix = prefix + glyphs["space"]
                lines.append(f"{prefix}{glyphs['last']}orphaned children")
                for item_index, task in enumerate(orphaned):
                    _render_task_node(
                        lines,
                        task,
                        orphan_prefix,
                        item_index == len(orphaned) - 1,
                        glyphs,
                    )
    if not sections:
        lines.append(f"{glyphs['last']}(no tasks)")
    return "\n".join(lines)


def _render_task_node(
    lines: list[str],
    task: dict[str, Any],
    parent_prefix: str,
    is_last: bool,
    glyphs: dict[str, str],
) -> None:
    branch = glyphs["last"] if is_last else glyphs["mid"]
    child_prefix = parent_prefix + (glyphs["space"] if is_last else glyphs["pipe"])

    parts: list[str] = [task["id"]]
    slug = task.get("slug")
    if slug:
        parts.append(slug)
    status = task.get("status_stage", "")
    active_stage = task.get("active_stage")
    if active_stage:
        parts.append(f"[{status}/{active_stage}]")
    else:
        parts.append(f"[{status}]")
    title = task.get("title", "")
    if title:
        parts.append(title)

    # Follow-up marker
    parent_relation = task.get("parent_relation")
    if parent_relation == "follow_up":
        parts.append("(follow-up)")

    # Recorded marker
    if task.get("task_type") == "recorded":
        parts.append("{recorded}")
    if task.get("archived"):
        parts.append("{archived}")

    # Active marker
    if task.get("is_active"):
        parts.append("*")

    # Details counts
    counts = task.get("counts")
    if counts and isinstance(counts, dict):
        todo_info = counts.get("todos", {})
        count_parts: list[str] = []
        if isinstance(todo_info, dict):
            count_parts.append(
                f"todos={todo_info.get('done', 0)}/{todo_info.get('total', 0)}"
            )
        count_parts.append(f"plans={counts.get('plans', 0)}")
        count_parts.append(f"runs={counts.get('runs', 0)}")
        count_parts.append(f"changes={counts.get('changes', 0)}")
        parts.append(" ".join(count_parts))

    lines.append(f"{parent_prefix}{branch}{' '.join(str(p) for p in parts)}")

    # Render children
    children = task.get("children", [])
    if isinstance(children, list):
        for ci, child in enumerate(children):
            c_is_last = ci == len(children) - 1
            if child.get("_cycle"):
                lines.append(f"{child_prefix}{glyphs['last']}(cycle: {child['id']})")
            else:
                _render_task_node(lines, child, child_prefix, c_is_last, glyphs)
