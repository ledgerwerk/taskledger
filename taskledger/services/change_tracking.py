"""Change tracking, command execution, run inspection, and event listing.

These functions were extracted from services/tasks.py to shrink the monolith.
tasks.py re-exports them for backward compatibility.
"""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import replace
from pathlib import Path

from taskledger.domain.models import CodeChangeRecord, TaskEvent
from taskledger.domain.policies import (
    implementation_mutation_decision,
    plan_command_decision,
)
from taskledger.domain.states import (
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_GENERIC_FAILURE,
    EXIT_CODE_INVALID_TRANSITION,
)
from taskledger.errors import LaunchError
from taskledger.ids import next_project_id
from taskledger.services import command_runner
from taskledger.services.command_runner import (
    _command_output,
    _command_summary,
    _write_command_artifact,
)
from taskledger.services.run_store import (
    _lock_for_mutation,
    _require_run,
    _require_running_run,
)
from taskledger.services.task_collections import (
    append_todo_evidence_ref,
    resolve_evidence_todo,
)
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.storage.events import load_events
from taskledger.storage.task_store import (
    TaskledgerStoragePaths,
    list_changes,
    resolve_task,
    resolve_taskledger_paths,
    save_change,
    save_run,
    save_task,
)
from taskledger.timeutils import utc_now_iso


def _git_change_state(workspace_root: Path) -> dict[str, str]:
    inside = _run_command(
        workspace_root,
        ("git", "rev-parse", "--is-inside-work-tree"),
        not_git_message="Git change scan requires a Git work tree.",
    )
    if inside.strip() != "true":
        raise _cli_error(
            "Git change scan requires a Git work tree.", EXIT_CODE_BAD_INPUT
        )
    branch = _run_command(workspace_root, ("git", "branch", "--show-current")).strip()
    status = _run_command(workspace_root, ("git", "status", "--short")).strip()
    diff_stat = _run_command(workspace_root, ("git", "diff", "--stat")).strip()
    return {
        "branch": branch or "(detached)",
        "status": status,
        "diff_stat": diff_stat,
    }


def _run_command(
    workspace_root: Path,
    argv: tuple[str, ...],
    *,
    not_git_message: str | None = None,
) -> str:
    completed = subprocess.run(
        list(argv),
        cwd=workspace_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode == 0:
        return completed.stdout
    if not_git_message and "not a git repository" in completed.stderr.lower():
        raise _cli_error(not_git_message, EXIT_CODE_BAD_INPUT)
    raise _cli_error(
        completed.stderr.strip() or f"Command failed: {' '.join(argv)}",
        EXIT_CODE_GENERIC_FAILURE,
    )


def add_change(
    workspace_root: Path,
    task_ref: str,
    *,
    path: str,
    kind: str,
    summary: str,
    git_commit: str | None = None,
    git_diff_stat: str | None = None,
    command: str | None = None,
    before_hash: str | None = None,
    after_hash: str | None = None,
    exit_code: int | None = None,
    artifact_refs: tuple[str, ...] = (),
    todo_id: str | None = None,
) -> CodeChangeRecord:
    """Record an implementation change against the active run and task.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="record changes on")
    run = _require_running_run(
        workspace_root,
        task,
        task.latest_implementation_run,
        expected_type="implementation",
    )
    _enforce_decision(
        implementation_mutation_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            run=run,
            action="record code changes",
        )
    )

    focused_todo = resolve_evidence_todo(workspace_root, task.id, todo_id)
    change = CodeChangeRecord(
        change_id=next_project_id(
            "change",
            [item.change_id for item in list_changes(workspace_root, task.id)],
        ),
        task_id=task.id,
        implementation_run=run.run_id,
        timestamp=utc_now_iso(),
        kind=kind,
        path=path,
        summary=summary.strip(),
        git_commit=git_commit,
        git_diff_stat=git_diff_stat,
        command=command,
        before_hash=before_hash,
        after_hash=after_hash,
        exit_code=exit_code,
    )
    save_change(workspace_root, change)
    save_run(
        workspace_root,
        replace(
            run,
            change_refs=(*run.change_refs, change.change_id),
            artifact_refs=(*run.artifact_refs, *artifact_refs),
        ),
    )
    save_task(
        workspace_root,
        replace(
            task,
            code_change_log_refs=(*task.code_change_log_refs, change.change_id),
            updated_at=utc_now_iso(),
        ),
    )
    if focused_todo is not None:
        append_todo_evidence_ref(
            workspace_root, task.id, focused_todo.id, change_id=change.change_id
        )
    _append_event(
        workspace_root,
        task.id,
        "change.logged",
        {"change_id": change.change_id, "path": path},
    )
    return change


def scan_changes(
    workspace_root: Path,
    task_ref: str,
    *,
    from_git: bool,
    summary: str,
) -> CodeChangeRecord:
    """Capture Git change state and record it as implementation evidence.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    if not from_git:
        raise _cli_error(
            "scan-changes currently requires --from-git.",
            EXIT_CODE_BAD_INPUT,
        )
    git_state = _git_change_state(workspace_root)
    diff_stat = "\n".join(
        [
            f"branch: {git_state['branch']}",
            "status:",
            git_state["status"] or "(clean)",
            "diff_stat:",
            git_state["diff_stat"] or "(no diff)",
        ]
    )
    return add_change(
        workspace_root,
        task_ref,
        path=".",
        kind="scan",
        summary=summary.strip() or "Scanned Git changes.",
        command="git branch --show-current && git status --short && git diff --stat",
        git_diff_stat=diff_stat,
    )


def run_planning_command(
    workspace_root: Path,
    task_ref: str,
    *,
    argv: tuple[str, ...],
    command_cwd: Path | None = None,
) -> dict[str, object]:
    """Run and record a command during the active planning run.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    from taskledger.services.agent_logging import record_managed_shell_command

    if not argv:
        raise _cli_error("plan command requires a command to run.", EXIT_CODE_BAD_INPUT)
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="run planning command on")
    run = _require_running_run(
        workspace_root,
        task,
        task.latest_planning_run,
        expected_type="planning",
    )
    _enforce_decision(
        plan_command_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            run=run,
        )
    )
    execution_cwd = (command_cwd or workspace_root).expanduser().resolve()
    completed = command_runner.run_managed_command(
        argv,
        cwd=execution_cwd,
        workspace_root=workspace_root,
    )
    record_managed_shell_command(
        workspace_root,
        task_id=task.id,
        run_id=run.run_id,
        run_type="planning",
        argv=argv,
        exit_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        command_cwd=execution_cwd,
    )
    output = _command_output(argv, completed.stdout, completed.stderr)
    artifact_result = None
    if len(output) > 4000 or output.count("\n") > 50:
        artifact_result = _write_command_artifact(
            workspace_root,
            task.id,
            run.run_id,
            output,
        )
    artifact_ref = artifact_result.ref if artifact_result is not None else None
    summary = _command_summary(
        argv, completed.returncode, artifact_ref, artifact_result
    )
    updated_run = replace(
        run,
        worklog=(*run.worklog, summary),
        artifact_refs=(*run.artifact_refs, *((artifact_ref,) if artifact_ref else ())),
    )
    save_run(workspace_root, updated_run)
    save_task(
        workspace_root,
        replace(task, updated_at=utc_now_iso()),
    )
    _append_event(
        workspace_root,
        task.id,
        "plan.command",
        {
            "run_id": run.run_id,
            "command": shlex.join(argv),
            "exit_code": completed.returncode,
            "artifact_ref": artifact_ref,
        },
    )
    return {
        "kind": "planning_command",
        "task_id": task.id,
        "change": None,
        "exit_code": completed.returncode,
        "cwd": str(execution_cwd),
        "artifact_path": artifact_ref,
        "artifact_truncated": artifact_result.truncated if artifact_result else False,
        "artifact_original_bytes": artifact_result.original_bytes
        if artifact_result
        else None,
        "artifact_stored_bytes": artifact_result.stored_bytes
        if artifact_result
        else None,
        "artifact_limit_bytes": artifact_result.limit_bytes
        if artifact_result
        else None,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def show_task_run(
    workspace_root: Path,
    task_ref: str,
    *,
    run_id: str | None = None,
    run_type: str,
) -> dict[str, object]:
    """Resolve and serialize one task run of the requested type.

    Effects:
    filesystem-read
    """
    task = resolve_task(workspace_root, task_ref)
    selected_run_id = run_id
    if selected_run_id is None:
        if run_type == "implementation":
            selected_run_id = task.latest_implementation_run
        elif run_type == "validation":
            selected_run_id = task.latest_validation_run
        else:
            selected_run_id = task.latest_planning_run
    run = _require_run(workspace_root, task, selected_run_id)
    if run.run_type != run_type:
        raise _cli_error(
            f"Run {run.run_id} is {run.run_type}, not {run_type}.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return {"kind": "task_run", "task_id": task.id, "run": run.to_dict()}


def normalize_task_event_identity(
    paths: TaskledgerStoragePaths,
    event: TaskEvent,
    *,
    attributions: dict[str, dict[str, object]] | None = None,
) -> TaskEvent:
    """Normalize an event's task identity using recovery attribution data.

    Effects:
    filesystem-read
    """
    from taskledger.storage.task_identity import (
        AMBIGUOUS_LEGACY_TASK_REF,
        task_identity_for_stored_ref,
    )

    if event.task_id == "*":
        return event
    if attributions is None:
        from taskledger.storage.event_identity_history import (
            load_event_identity_attributions,
        )

        attributions = load_event_identity_attributions(paths)

    mapping = attributions.get(event.event_id)
    if event.task_uuid is None and mapping is not None:
        source_legacy_task_id = mapping.get("source_legacy_task_id")
        task_uuid = mapping.get("task_uuid")
        task_id_at_recovery = mapping.get("task_id_at_recovery")
        if (
            not isinstance(source_legacy_task_id, str)
            or not isinstance(task_uuid, str)
            or not isinstance(task_id_at_recovery, str)
        ):
            raise LaunchError(
                f"Event identity history is invalid for event {event.event_id}.",
                code="TASKLEDGER_EVENT_IDENTITY_HISTORY_INVALID",
                details={"event_id": event.event_id},
            )
        if source_legacy_task_id != event.task_id:
            raise LaunchError(
                f"Event identity history disagrees with event {event.event_id}.",
                code="TASKLEDGER_EVENT_IDENTITY_HISTORY_INVALID",
                details={"event_id": event.event_id},
            )
        try:
            identity = task_identity_for_stored_ref(
                paths,
                task_id=task_id_at_recovery,
                task_uuid=task_uuid,
            )
        except LaunchError as exc:
            raise LaunchError(
                f"Event identity history targets a missing task UUID: {task_uuid}.",
                code="TASKLEDGER_EVENT_IDENTITY_HISTORY_INVALID",
                details={"event_id": event.event_id, "task_uuid": task_uuid},
            ) from exc
        return replace(
            event,
            task_id=identity.task_id,
            task_uuid=str(identity.task_uuid),
        )

    try:
        identity = task_identity_for_stored_ref(
            paths, task_id=event.task_id, task_uuid=event.task_uuid
        )
    except LaunchError as exc:
        if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
            raise
        return event
    return replace(
        event,
        task_id=identity.task_id,
        task_uuid=str(identity.task_uuid),
    )


def list_recent_events(
    paths: TaskledgerStoragePaths,
    *,
    task_uuid: str | None = None,
    limit: int = 50,
) -> list[TaskEvent]:
    """Return the most recent normalized events, optionally filtered by task UUID.

    Effects:
    filesystem-read
    """
    if limit <= 0:
        return []
    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
    )

    attributions = load_event_identity_attributions(paths)
    recent: list[TaskEvent] = []
    for event in reversed(load_events(paths.events_dir)):
        normalized = normalize_task_event_identity(
            paths, event, attributions=attributions
        )
        if task_uuid is not None and normalized.task_uuid != task_uuid:
            continue
        recent.append(normalized)
        if len(recent) == limit:
            break
    return list(reversed(recent))


def list_events(workspace_root: Path) -> list[dict[str, object]]:
    """List normalized task events from the project event log.

    Effects:
    filesystem-read
    """
    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
    )

    paths = resolve_taskledger_paths(workspace_root)
    attributions = load_event_identity_attributions(paths)
    normalized = [
        normalize_task_event_identity(paths, event, attributions=attributions)
        for event in load_events(paths.events_dir)
    ]
    return [item.to_dict() for item in normalized]
