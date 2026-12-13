from __future__ import annotations

from datetime import datetime
from pathlib import Path
from textwrap import shorten
from typing import cast

from taskledger.domain.event import TaskEvent
from taskledger.domain.policies import derive_active_stage
from taskledger.domain.task import TaskRecord
from taskledger.services.change_tracking import list_recent_events
from taskledger.services.ready_work import READY_STATUSES, priority_rank
from taskledger.storage.locks import read_lock
from taskledger.storage.task_index import (
    TaskSummaryRecord,
    list_task_summaries,
)
from taskledger.storage.task_store import (
    list_runs,
    load_active_task_state,
    load_todos,
    resolve_task,
    resolve_taskledger_paths,
    task_lock_path,
)


def _summary_to_row(s: TaskSummaryRecord) -> dict[str, object]:
    return {
        "task_id": s.id,
        "slug": s.slug,
        "title": s.title,
        "priority": s.priority,
        "status_stage": s.status_stage,
        "active_stage": None,
    }


def _task_by_id_or_resolve(
    workspace_root: Path,
    task_id: str,
    summary_by_id: dict[str, TaskSummaryRecord],
) -> TaskRecord:
    return resolve_task(workspace_root, task_id)


def _status_to_active_stage(status_stage: str) -> str | None:
    return {
        "planning": "planning",
        "implementing": "implementation",
        "validating": "validation",
    }.get(status_stage)


def _task_summary(
    workspace_root: Path,
    task: TaskRecord,
    *,
    include_active_stage: bool = True,
    include_next_action: bool = False,
) -> dict[str, object]:
    active_stage = None
    if include_active_stage or include_next_action:
        lock = read_lock(
            task_lock_path(resolve_taskledger_paths(workspace_root), task.id)
        )
        runs = list_runs(workspace_root, task.id)
        active_stage = derive_active_stage(lock, runs) or _status_to_active_stage(
            task.status_stage
        )
    payload: dict[str, object] = {
        "task_id": task.id,
        "slug": task.slug,
        "title": task.title,
        "priority": task.priority,
        "status_stage": task.status_stage,
        "active_stage": active_stage,
    }
    if include_next_action:
        from taskledger.services.navigation import next_action_for_task

        todos = load_todos(workspace_root, task.id).todos
        payload["next_action"] = next_action_for_task(workspace_root, task)
        payload["todo_progress"] = {
            "done": sum(1 for todo in todos if todo.done),
            "total": len(todos),
        }
    return payload


def _event_time(value: str) -> tuple[str, str]:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return (value, value)
    return (parsed.strftime("%H:%M"), parsed.strftime("%H:%M:%S"))


def _event_message(event: TaskEvent) -> str:
    data = event.data

    if event.event == "implementation.started":
        run_id = data.get("run_id")
        restart = data.get("restart")
        if isinstance(run_id, str) and run_id:
            return (
                f"Restarted implementation {run_id}"
                if restart
                else f"Started implementation {run_id}"
            )
        return "Started implementation"

    if event.event == "todo.completed":
        todo_id = data.get("todo_id")
        evidence = data.get("evidence")
        if isinstance(todo_id, str) and todo_id:
            if isinstance(evidence, str) and evidence.strip():
                return f"Completed {todo_id}: {evidence.strip()}"
            return f"Completed {todo_id}"

    if event.event == "implementation.check.logged":
        check_id = data.get("check_id")
        command = data.get("command")
        if isinstance(check_id, str) and isinstance(command, str) and command:
            return f"Checked {check_id}: {command}"
        if isinstance(command, str) and command:
            return f"Checked: {command}"

    if event.event == "validation.check.logged":
        criterion = data.get("criterion_id")
        status = data.get("status")
        if isinstance(criterion, str) and criterion:
            return f"Validation {criterion}: {status or 'recorded'}"
        return "Validation check recorded"

    for key in (
        "summary",
        "message",
        "reason",
        "note",
        "text",
        "path",
        "evidence",
        "command",
        "todo_id",
        "check_id",
        "run_id",
    ):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return event.event


def monitor_snapshot(
    workspace_root: Path,
    *,
    task_ref: str | None = None,
    max_events: int = 10,
    max_ready: int = 10,
    activity_scope: str = "ledger",
) -> dict[str, object]:
    """Build a read-only dashboard snapshot for the current workspace.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    summaries = list_task_summaries(paths, visibility="visible")
    summary_by_id = {s.id: s for s in summaries}

    # Resolve the selected/active task (full record for detailed display).
    selected = None
    if task_ref is not None:
        selected = resolve_task(workspace_root, task_ref)
    else:
        active_state = load_active_task_state(workspace_root)
        if active_state is not None:
            selected = _task_by_id_or_resolve(
                workspace_root, active_state.task_id, summary_by_id
            )

    # In-progress and ready rows use summaries only.
    in_progress = sorted(
        [
            _summary_to_row(s)
            for s in summaries
            if s.status_stage in {"planning", "implementing", "validating"}
        ],
        key=lambda item: (
            priority_rank(cast(str | None, item.get("priority"))),
            str(item["task_id"]),
        ),
    )
    ready = sorted(
        [_summary_to_row(s) for s in summaries if s.status_stage in READY_STATUSES],
        key=lambda item: (
            priority_rank(cast(str | None, item.get("priority"))),
            str(item["task_id"]),
        ),
    )[:max_ready]

    activity_task_uuid = None
    if activity_scope == "task" and selected is not None:
        from taskledger.storage.task_identity import task_identity_for_ref

        identity = task_identity_for_ref(paths, selected.task_uuid or selected.id)
        activity_task_uuid = str(identity.task_uuid)
    recent_events = list(
        reversed(
            list_recent_events(
                paths,
                task_uuid=activity_task_uuid,
                limit=max_events,
            )
        )
    )
    activity: list[dict[str, object]] = []
    for event in recent_events:
        s = summary_by_id.get(event.task_id)
        time_short, _ = _event_time(event.ts)
        activity.append(
            {
                "time": time_short,
                "session_id": event.actor.session_id
                or (event.harness.session_id if event.harness is not None else None),
                "event": event.event,
                "task_id": event.task_id,
                "slug": s.slug if s is not None else None,
                "message": _event_message(event),
            }
        )

    return {
        "kind": "monitor_snapshot",
        "active": _task_summary(workspace_root, selected, include_next_action=True)
        if selected is not None
        else None,
        "in_progress": in_progress,
        "activity": activity,
        "ready": ready,
        "counts": {"ready": len(ready), "in_progress": len(in_progress)},
        "activity_scope": activity_scope,
        "warnings": [],
    }


def render_monitor_text(
    payload: dict[str, object],
    *,
    width: int | None = None,
    height: int | None = None,
    plain: bool = False,
) -> str:
    """Render a monitor snapshot as concise terminal text.

    Effects:
    pure
    """
    del height
    del plain
    max_width = max(40, width or 100)

    def _fit(text: str, *, reserve: int = 0) -> str:
        return shorten(text, width=max(12, max_width - reserve), placeholder="...")

    lines: list[str] = ["CURRENT WORK"]
    active = payload.get("active")
    if isinstance(active, dict):
        header = (
            f"FOCUSED: {active['task_id']} "
            f"[{active.get('status_stage')}] "
            f"{(active.get('priority') or '').strip()} "
            f"{_fit(str(active.get('title') or ''), reserve=28)}"
        ).rstrip()
        lines.append(header)
        next_action = active.get("next_action")
        if isinstance(next_action, dict):
            action = next_action.get("action")
            reason = next_action.get("reason")
            if isinstance(action, str):
                line = f"NEXT: {action}"
                if isinstance(reason, str) and reason:
                    line += f" - {_fit(reason, reserve=10)}"
                lines.append(line)
            command = next_action.get("next_command")
            if isinstance(command, str) and command:
                lines.append(f"COMMAND: {_fit(command, reserve=10)}")
    else:
        lines.append("FOCUSED: none")

    lines.append("")
    lines.append("IN PROGRESS:")
    in_progress = payload.get("in_progress")
    if isinstance(in_progress, list) and in_progress:
        for item in in_progress:
            if not isinstance(item, dict):
                continue
            lines.append(
                "  "
                + _fit(
                    f"{item.get('task_id')} {item.get('priority') or ''} "
                    f"{item.get('title') or ''}",
                    reserve=2,
                )
            )
    else:
        lines.append("  (none)")

    lines.append("")
    activity_scope = payload.get("activity_scope")
    if activity_scope == "task" and isinstance(active, dict):
        lines.append(f"TASK ACTIVITY: {active['task_id']}")
    else:
        lines.append("RECENT LEDGER ACTIVITY")
    activity = payload.get("activity")
    if isinstance(activity, list) and activity:
        for item in activity:
            if not isinstance(item, dict):
                continue
            lines.append(
                _fit(
                    f"{item.get('time') or '--:--'} "
                    f"{item.get('session_id') or '-'} "
                    f"{item.get('task_id') or '-'} "
                    f"{item.get('message') or item.get('event') or ''}"
                )
            )
    else:
        lines.append("(empty)")

    lines.append("")
    lines.append("TASK LIST")
    ready = payload.get("ready")
    if isinstance(ready, list):
        lines.append(f"READY ({len(ready)}):")
        if ready:
            for item in ready:
                if not isinstance(item, dict):
                    continue
                lines.append(
                    "  "
                    + _fit(
                        f"{item.get('task_id')} {item.get('priority') or ''} "
                        f"{item.get('title') or ''}",
                        reserve=2,
                    )
                )
        else:
            lines.append("  (none)")

    footer_time = "--:--:--"
    if isinstance(activity, list) and activity:
        first = activity[0]
        if isinstance(first, dict):
            _, footer_time = _event_time(str(first.get("time") or footer_time))
    lines.append("")
    lines.append(f"Last: {footer_time}    Ctrl-C: quit")
    return "\n".join(lines)
