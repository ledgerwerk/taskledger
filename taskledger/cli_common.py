from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, TypeVar

import typer

from taskledger.domain.models import ActorRef, HarnessRef
from taskledger.error_metadata import error_code as _error_code
from taskledger.error_metadata import error_exit_code as _error_exit_code
from taskledger.error_metadata import launch_error_exit_code as _launch_error_exit_code
from taskledger.error_metadata import task_id_from_value as _task_id_from_value
from taskledger.errors import LaunchError, TaskledgerError
from taskledger.ledgercore_adapter.runtime import (
    make_cli_error_envelope,
    make_cli_success_envelope,
)
from taskledger.storage.paths import discover_workspace_root
from taskledger.storage.task_store import TaskRecord, resolve_task_or_active

launch_error_exit_code = _launch_error_exit_code

if TYPE_CHECKING:
    from taskledger.storage.project_context import TaskledgerProjectContext
    from taskledger.storage.task_store import TaskledgerStoragePaths


@dataclass(slots=True)
class CommandRuntime:
    """Cache project context and resolved paths for one CLI invocation.

    Effects:
    filesystem-read
    python-state
    """

    workspace_root: Path
    _contexts: dict[bool, TaskledgerProjectContext] = field(default_factory=dict)
    _paths: TaskledgerStoragePaths | None = None

    def project_context(
        self,
        *,
        require_initialized: bool = True,
    ) -> TaskledgerProjectContext:
        """Load and cache context for the requested initialization state.

        Effects:
        filesystem-read
        python-state
        """
        from taskledger.storage.project_context import load_project_context

        if require_initialized not in self._contexts:
            self._contexts[require_initialized] = load_project_context(
                self.workspace_root,
                require_initialized=require_initialized,
            )
        return self._contexts[require_initialized]

    def paths(self) -> TaskledgerStoragePaths:
        """Resolve and cache storage paths from the project context.

        Effects:
        filesystem-read
        python-state
        """
        from taskledger.storage.task_store import taskledger_paths_from_context

        if self._paths is None:
            context = self.project_context(require_initialized=False)
            self._paths = taskledger_paths_from_context(context)
        return self._paths

    def invalidate_layout(self) -> None:
        """Clear cached project context and storage paths after layout changes.

        Call this after operations that can change the manifest, tool marker,
        config location, storage mount, active ledger ref, migration state, or
        local overrides.

        Effects:
        python-state
        """
        self._contexts.clear()
        self._paths = None


@dataclass(slots=True, frozen=True)
class CLIState:
    """Carry root CLI options and invocation-scoped runtime state.

    Effects:
    pure
    """

    cwd: Path
    json_output: bool
    runtime: CommandRuntime | None = None
    command_cwd: Path | None = None

    @property
    def managed_command_cwd(self) -> Path:
        """Return the selected command working directory.

        Effects:
        pure
        """
        return self.command_cwd or self.cwd


TaskOption = Annotated[
    str | None,
    typer.Option("--task", help="Task ref. Defaults to the active task."),
]
TaskRefArgument = Annotated[
    str | None,
    typer.Argument(help="Task ref. Defaults to the active task."),
]
TextOption = Annotated[str | None, typer.Option("--text")]
MessageOption = Annotated[str | None, typer.Option("--message")]
SummaryOption = Annotated[str, typer.Option("--summary")]
ReasonOption = Annotated[str, typer.Option("--reason")]
EvidenceOption = Annotated[list[str] | None, typer.Option("--evidence")]


@dataclass(slots=True, frozen=True)
class ResolvedTaskTarget:
    """Pair a resolved task with the selector used to choose it.

    Effects:
    pure
    """

    task: TaskRecord
    selection: str


def resolve_workspace_root(cwd: Path | None) -> Path:
    """Resolve the workspace root from the selected working directory.

    Effects:
    filesystem-read
    """
    return discover_workspace_root((cwd or Path.cwd()).expanduser().resolve())


def cli_state_from_context(ctx: typer.Context) -> CLIState:
    """Require initialized CLI state from the Typer context.

    Effects:
    pure
    """
    state = ctx.obj
    if not isinstance(state, CLIState):
        raise LaunchError("Taskledger CLI state is not initialized.")
    return state


def resolve_cli_task(
    workspace_root: Path,
    task_ref: str | None,
    *,
    include_archived: bool = False,
) -> TaskRecord:
    """Resolve a task target and record it in agent activity logs.

    Effects:
    filesystem-read
    filesystem-write
    """
    task = resolve_task_or_active(
        workspace_root,
        task_ref,
        include_archived=include_archived,
    )
    from taskledger.services.agent_logging import note_task

    note_task(task.id)
    return task


def resolve_cli_actor_harness(
    *,
    actor: str | None,
    actor_name: str | None,
    actor_role: str | None,
    harness: str | None,
    session_id: str | None,
    workspace_root: Path | None = None,
) -> tuple[ActorRef, HarnessRef]:
    """Resolve the actor and harness from options, environment, and workspace.

    Effects:
    environment-read
    filesystem-read
    """
    from taskledger.services.actors import resolve_actor, resolve_harness

    resolved_harness = resolve_harness(
        name=harness,
        session_id=session_id,
        workspace_root=workspace_root,
    )
    resolved_actor = resolve_actor(
        actor_type=actor,
        actor_name=actor_name,
        role=actor_role,
        session_id=session_id or resolved_harness.session_id,
        harness_id=resolved_harness.harness_id,
        workspace_root=workspace_root,
    )
    return resolved_actor, resolved_harness


def resolve_task_target(
    workspace_root: Path,
    *,
    arg_ref: str | None,
    option_ref: str | None,
    command: str,
    require_explicit: bool = False,
    active: bool = False,
    include_archived: bool = False,
) -> ResolvedTaskTarget:
    """Resolve explicit or active task selectors using CLI targeting rules.

    Effects:
    filesystem-read
    filesystem-write
    """
    arg_value = arg_ref.strip() if isinstance(arg_ref, str) else ""
    option_value = option_ref.strip() if isinstance(option_ref, str) else ""
    arg_supplied = bool(arg_value)
    option_supplied = bool(option_value)

    if active and (arg_supplied or option_supplied):
        raise LaunchError(
            f"{command} received both a task ref and --active. Select one target: "
            f"`taskledger {command} TASK_REF`, `taskledger {command} --task "
            f"TASK_REF`, or `taskledger {command} --active`.",
            code="USAGE_ERROR",
            exit_code=2,
        )

    if arg_supplied and option_supplied:
        raise LaunchError(
            f"{command} received both TASK_REF and --task. Use only one.",
            code="USAGE_ERROR",
            exit_code=2,
        )

    if active:
        return ResolvedTaskTarget(
            task=resolve_cli_task(
                workspace_root,
                None,
                include_archived=include_archived,
            ),
            selection="active_explicit",
        )

    if arg_supplied:
        return ResolvedTaskTarget(
            task=resolve_cli_task(
                workspace_root,
                arg_value,
                include_archived=include_archived,
            ),
            selection="positional_arg",
        )

    if option_supplied:
        return ResolvedTaskTarget(
            task=resolve_cli_task(
                workspace_root,
                option_value,
                include_archived=include_archived,
            ),
            selection="task_option",
        )

    if require_explicit:
        raise LaunchError(
            f"{command} requires an explicit target. Use "
            f"`taskledger {command} TASK_REF ...` or "
            f"`taskledger {command} --task TASK_REF ...`. "
            f"To intentionally target the active task, pass --active.",
            code="USAGE_ERROR",
            exit_code=2,
            remediation=[
                f"Run `taskledger {command} TASK_REF ...`.",
                f"Run `taskledger {command} --task TASK_REF ...`.",
                f"Or run `taskledger {command} --active ...`.",
            ],
        )

    return ResolvedTaskTarget(
        task=resolve_cli_task(
            workspace_root,
            None,
            include_archived=include_archived,
        ),
        selection="active_default",
    )


def reject_workflow_positional_task_ref(command: str, task_ref: str) -> None:
    """Reject positional task refs for commands that require --task.

    Effects:
    pure
    """
    normalized = task_ref.strip()
    raise LaunchError(
        f"{command} does not accept positional task refs: {normalized}",
        code="USAGE_ERROR",
        exit_code=2,
        remediation=[f"Use `taskledger {command} --task {normalized}`."],
    )


def render_json(payload: Any) -> str:
    """Serialize a payload as stable, indented JSON with a trailing newline.

    Effects:
    pure
    """
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def emit_payload(
    ctx: typer.Context,
    payload: Any,
    *,
    human: str | None = None,
    result_type: str | None = None,
    warnings: list[str] | None = None,
) -> None:
    """Log and emit a success envelope or human-readable result.

    Effects:
    filesystem-write
    console-write
    """
    from taskledger.services.agent_logging import note_payload

    note_payload(payload, operation_name=_operation_log_name(ctx))
    state = cli_state_from_context(ctx)
    if state.json_output:
        typer.echo(
            render_json(
                _success_envelope(
                    ctx,
                    payload,
                    result_type=result_type,
                    warnings=warnings,
                )
            )
        )
        return
    if human is None:
        if isinstance(payload, dict):
            human = "\n".join(
                f"{key}: {value}" for key, value in payload.items() if value is not None
            )
        else:
            human = str(payload)
    typer.echo(human)


T = TypeVar("T")


def invoke(ctx: typer.Context, operation: Callable[[], T]) -> T:
    """Invoke an operation and render Taskledger errors consistently.

    Effects:
    callback-execution
    filesystem-write
    console-write
    """
    try:
        return operation()
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc


def invoke_and_emit(
    ctx: typer.Context,
    operation: Callable[[], T],
    *,
    result_type: str | None = None,
    human: str | Callable[[T], str | None] | None = None,
) -> T:
    """Invoke an operation and emit its stable CLI result.

    Effects:
    callback-execution
    filesystem-write
    console-write
    """
    result = invoke(ctx, operation)
    rendered = human(result) if callable(human) else human
    emit_payload(ctx, result, result_type=result_type, human=rendered)
    return result


def emit_managed_command_streams(
    ctx: typer.Context,
    payload: dict[str, object],
) -> None:
    """Replay managed command output to the human-mode terminal.

    Effects:
    console-write
    """
    state = cli_state_from_context(ctx)
    if state.json_output:
        return

    stdout = payload.get("stdout")
    stderr = payload.get("stderr")
    if isinstance(stdout, str) and stdout:
        typer.echo(stdout, nl=False)
        if not stdout.endswith("\n"):
            typer.echo()
    if isinstance(stderr, str) and stderr:
        typer.echo(stderr, err=True, nl=False)
        if not stderr.endswith("\n"):
            typer.echo(err=True)


def emit_error(
    ctx: typer.Context,
    error: Exception | str,
    *,
    data: dict[str, object] | None = None,
    remediation: list[str] | None = None,
    exit_code: int | None = None,
    error_type: str | None = None,
) -> None:
    """Log and render an error using the configured output envelope.

    Effects:
    filesystem-write
    console-write
    """
    from taskledger.services.agent_logging import note_error

    note_error(error, exit_code=exit_code or _error_exit_code(error))
    state = cli_state_from_context(ctx)
    if state.json_output:
        typer.echo(
            render_json(
                _error_envelope(
                    ctx,
                    error,
                    data=data,
                    remediation=remediation,
                    exit_code=exit_code,
                    error_type=error_type,
                )
            )
        )
    else:
        human_output = _format_human_error(error)
        typer.echo(human_output, err=True)


def _success_envelope(
    ctx: typer.Context,
    payload: Any,
    *,
    result_type: str | None,
    warnings: list[str] | None,
) -> dict[str, object]:
    """Create a success envelope using the Ledgerwerk CLI v1 schema."""
    extracted_warnings = warnings
    if extracted_warnings is None and isinstance(payload, dict):
        raw_warnings = payload.get("warnings")
        if isinstance(raw_warnings, list):
            extracted_warnings = [str(item) for item in raw_warnings]
    # Convert to tuple for CLIWarning compatibility
    warning_tuples = tuple(extracted_warnings or ())
    command = _operation_name(ctx)
    envelope = make_cli_success_envelope(
        command=command,
        result=payload if isinstance(payload, dict) else {"value": payload},
        events=_event_refs_as_tuples(payload),
        warnings=warning_tuples,
    )
    d = envelope.as_mapping()
    # Keep Taskledger's public envelope stable while Ledgercore supplies the
    # typed boundary implementation.
    d.pop("schema", None)
    d.pop("tool", None)
    d.pop("warnings", None)
    d["result"] = payload
    if extracted_warnings:
        d["warnings"] = extracted_warnings
    task_id = _task_id_from_value(payload)
    if task_id is not None:
        d["task_id"] = task_id
    if result_type is not None:
        d["result_type"] = result_type
    return d


def _operation_name(ctx: typer.Context) -> str:
    """Get the canonical dotted command path for the JSON contract."""
    parts = _command_parts(ctx)
    return ".".join(parts) if parts else "taskledger"


def _operation_log_name(ctx: typer.Context) -> str:
    """Get the readable space-separated command path for agent logs."""
    parts = _command_parts(ctx)
    return " ".join(parts) if parts else "taskledger"


def _command_parts(ctx: typer.Context) -> list[str]:
    root_name = ctx.find_root().info_name
    parts = ctx.command_path.split()
    if root_name:
        root_parts = root_name.split()
        if parts[: len(root_parts)] == root_parts:
            parts = parts[len(root_parts) :]
        elif parts and parts[0] == Path(root_name).name:
            parts = parts[1:]
    return parts


def _error_envelope(
    ctx: typer.Context,
    error: Exception | str,
    *,
    data: dict[str, object] | None,
    remediation: list[str] | None,
    exit_code: int | None,
    error_type: str | None,
) -> dict[str, object]:
    """Create an error envelope using the Ledgerwerk CLI v1 schema."""
    resolved_error = _error_payload(
        error,
        data=data,
        remediation=remediation,
        exit_code=exit_code,
        error_type=error_type,
    )
    command = _operation_name(ctx)
    envelope = make_cli_error_envelope(
        command=command,
        error=resolved_error,
        events=(),
        warnings=(),
    )
    d = envelope.as_mapping()
    d.pop("schema", None)
    d.pop("tool", None)
    d.pop("events", None)
    d.pop("warnings", None)
    task_id = resolved_error.get("task_id")
    if isinstance(task_id, str):
        d["task_id"] = task_id
    return d


def _error_data(error: Exception | str) -> dict[str, object]:
    if isinstance(error, Exception):
        payload = getattr(error, "taskledger_data", None)
        if isinstance(payload, dict):
            return dict(payload)
    return {}


def _error_remediation(error: Exception | str) -> list[str]:
    if isinstance(error, Exception):
        explicit = getattr(error, "taskledger_remediation", None)
        if isinstance(explicit, list) and explicit:
            return [str(item) for item in explicit]
    return _default_remediation(_error_exit_code(error))


def _error_payload(
    error: Exception | str,
    *,
    data: dict[str, object] | None,
    remediation: list[str] | None,
    exit_code: int | None,
    error_type: str | None,
) -> dict[str, object]:
    if isinstance(error, TaskledgerError):
        payload = error.to_error_payload()
    else:
        payload = {
            "code": _error_code(
                error, explicit_error_type=error_type, explicit_exit_code=exit_code
            ),
            "message": str(error),
        }
    payload["code"] = _error_code(
        error,
        explicit_error_type=error_type,
        explicit_exit_code=exit_code,
    )
    details = data or _error_details(error)
    if details:
        existing = payload.get("details")
        merged = dict(existing) if isinstance(existing, dict) else {}
        merged.update(details)
        payload["details"] = merged
    blocking_refs = _error_blocking_refs(error)
    if blocking_refs:
        payload["blocking_refs"] = blocking_refs
    task_id = _error_task_id(error)
    if task_id is not None:
        payload["task_id"] = task_id
    resolved_remediation = remediation or _error_remediation(error)
    if resolved_remediation:
        payload["remediation"] = resolved_remediation
    resolved_exit_code = exit_code or _error_exit_code(error)
    if resolved_exit_code:
        payload["exit_code"] = resolved_exit_code
    return payload


def _error_details(error: Exception | str) -> dict[str, object]:
    payload = _error_data(error)
    return {
        key: value
        for key, value in payload.items()
        if key not in {"code", "message", "task_id", "blocking_refs"}
    }


def _error_task_id(error: Exception | str) -> str | None:
    if isinstance(error, TaskledgerError) and error.task_id is not None:
        return error.task_id
    payload = _error_data(error)
    task_id = payload.get("task_id")
    if isinstance(task_id, str):
        return task_id
    return None


def _error_blocking_refs(error: Exception | str) -> list[str]:
    if isinstance(error, TaskledgerError) and error.blocking_refs:
        return [str(item) for item in error.blocking_refs]
    payload = _error_data(error)
    blocking_refs = payload.get("blocking_refs")
    if isinstance(blocking_refs, list):
        return [str(item) for item in blocking_refs]
    return []


def _default_remediation(exit_code: int) -> list[str]:
    """Default remediation messages by exit code."""
    return {
        2: ["Review the invalid input or command usage and retry."],
        3: [
            (
                "Check the requested resource or move through the required workflow "
                "gate before retrying."
            )
        ],
        4: ["Inspect the active lock or break it explicitly if it is stale."],
        5: ["Inspect the external command or service failure and retry."],
    }.get(exit_code, [])


def _format_human_error(error: Exception | str) -> str:
    """Format error for human-readable output
    with special handling for validation errors."""
    message = str(error)
    error_code = None
    error_data = {}

    if isinstance(error, Exception):
        error_code = getattr(error, "taskledger_error_code", None)
        payload = getattr(error, "taskledger_data", None)
        if isinstance(payload, dict):
            error_data = payload

    if error_code == "VALIDATION_INCOMPLETE":
        return _format_validation_incomplete(message, error_data)

    if error_code == "IMPLEMENTATION_SNAPSHOT_MISMATCH":
        return _format_snapshot_mismatch(message, error_data)

    if error_code == "APPROVAL_REQUIRED":
        details = error_data.get("details")
        if isinstance(details, dict):
            plan_lint = details.get("plan_lint")
            if isinstance(plan_lint, dict):
                lint_lines = _render_plan_lint_error_details(plan_lint)
                if lint_lines:
                    return "\n".join([message, *lint_lines])

    return message


def _format_snapshot_entry(entry: object) -> str:
    if not isinstance(entry, dict):
        return "absent"
    size = entry.get("size")
    content_hash = entry.get("content_hash")
    size_text = f"{size} bytes" if isinstance(size, int) else "size unknown"
    hash_text = str(content_hash) if content_hash else "hash unavailable"
    return f"{hash_text} ({size_text})"


def _format_validation_incomplete(
    message: str,
    error_data: dict[str, object],
) -> str:
    lines = [f"Error: {message}", ""]

    missing_criteria = error_data.get("missing_criteria", [])
    if missing_criteria and isinstance(missing_criteria, list):
        lines.append("Missing Mandatory Criteria:")
        for criterion in missing_criteria:
            lines.append(f"  • {criterion}")
        lines.append("")

    failing_criteria = error_data.get("failing_criteria", [])
    if failing_criteria and isinstance(failing_criteria, list):
        lines.append("Failing Mandatory Criteria:")
        for criterion in failing_criteria:
            lines.append(f"  ✗ {criterion}")
        lines.append("")

    open_mandatory_todos = error_data.get("open_mandatory_todos", [])
    if open_mandatory_todos and isinstance(open_mandatory_todos, list):
        lines.append("Open Mandatory Todos:")
        for todo_id in open_mandatory_todos:
            lines.append(f"  ☐ {todo_id}")
        lines.append("")

    dependency_blockers = error_data.get("dependency_blockers", [])
    if dependency_blockers and isinstance(dependency_blockers, list):
        lines.append("Dependency Blockers:")
        for blocker in dependency_blockers:
            lines.append(f"  - {blocker}")
        lines.append("")

    blockers = error_data.get("blockers", [])
    if blockers and isinstance(blockers, list):
        lines.append("Blocking Issues:")
        for blocker in blockers:
            if isinstance(blocker, dict):
                kind = blocker.get("kind", "unknown")
                msg = blocker.get("message", "")
                hint = blocker.get("command_hint", "")
                lines.append(f"  [{kind}] {msg}")
                if hint:
                    lines.append(f"    Command: {hint}")
        lines.append("")

    lines.append("Next Steps:")
    lines.append("  1. Review the blocking issues above")
    lines.append("  2. Address the validation gates")
    lines.append("  3. Run 'taskledger validate status' to check progress")
    return "\n".join(lines)


def _format_snapshot_mismatch(
    message: str,
    error_data: dict[str, object],
) -> str:
    lines = [message]
    details = error_data.get("details")
    if not isinstance(details, dict):
        return message

    invariant = details.get("invariant_violation")
    if invariant:
        lines.extend(["", f"Invariant: {invariant}"])

    changed_paths = details.get("changed_paths")
    if not isinstance(changed_paths, list) or not changed_paths:
        return "\n".join(lines)

    lines.extend(["", "Changed workspace paths:"])
    limit = 5
    for item in changed_paths[:limit]:
        if not isinstance(item, dict):
            continue
        path = item.get("path", "<unknown>")
        classification = item.get("classification")
        suffix = f" [{classification}]" if classification else ""
        lines.append(f"- {path}{suffix}")
        lines.append("  expected: " + _format_snapshot_entry(item.get("expected")))
        lines.append("  current:  " + _format_snapshot_entry(item.get("current")))
    if len(changed_paths) > limit:
        lines.append(f"- ... {len(changed_paths) - limit} more changed path(s)")
    return "\n".join(lines)


def _render_plan_lint_error_details(plan_lint: dict[str, object]) -> list[str]:
    raw_issues = plan_lint.get("issues")
    if not isinstance(raw_issues, list) or not raw_issues:
        return []
    issues = [item for item in raw_issues if isinstance(item, dict)]
    if not issues:
        return []

    lines: list[str] = [""]
    summary = plan_lint.get("summary")
    if isinstance(summary, dict):
        errors = int(summary.get("errors", 0))
        warnings = int(summary.get("warnings", 0))
        lines.append(f"Plan lint details: {errors} error(s), {warnings} warning(s)")
    else:
        lines.append("Plan lint details:")

    max_issues = 5
    for issue in issues[:max_issues]:
        severity = str(issue.get("severity", "warning")).upper()
        code = str(issue.get("code", "unknown"))
        location = str(issue.get("location", "plan"))
        issue_message = str(issue.get("message", ""))
        lines.append(f"- {severity} {code} at {location}: {issue_message}")
        hint = issue.get("hint")
        if isinstance(hint, str) and hint.strip():
            lines.append(f"  Hint: {hint}")
    if len(issues) > max_issues:
        lines.append(
            f"... {len(issues) - max_issues} more issue(s); run plan lint "
            "for full output."
        )
    plan_version = plan_lint.get("plan_version")
    if isinstance(plan_version, int):
        lines.append(f"Run: taskledger plan lint --version {plan_version}")
    else:
        lines.append("Run: taskledger plan lint --version N")
    return lines


def _event_refs_as_tuples(payload: Any) -> tuple[dict[str, object], ...]:
    """Extract events as a tuple of dicts for envelope compatibility."""
    if not isinstance(payload, dict):
        return ()
    events = payload.get("events")
    if isinstance(events, list):
        result = []
        for item in events:
            if isinstance(item, dict):
                result.append(item)
            else:
                result.append({"ref": str(item)})
        return tuple(result)
    return ()


def read_text_input(
    *,
    text: str | None,
    from_file: Path | None = None,
    text_label: str = "--text",
    file_label: str = "--from-file",
) -> str:
    """Read text from a command option or the selected file.

    Effects:
    filesystem-read
    """
    if text and from_file is not None:
        raise LaunchError(f"Use either {text_label} or {file_label}, not both.")
    if from_file is not None:
        try:
            return from_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise LaunchError(f"Failed to read {from_file}: {exc}") from exc
    if text is None:
        raise LaunchError(f"Provide {text_label} or {file_label}.")
    if not text.strip():
        raise LaunchError("Text input must not be empty.")
    return text


def write_text_output(path: Path, text: str) -> Path:
    """Write text to a path after creating its parent directory.

    Effects:
    filesystem-write
    """
    target = path.expanduser()
    parent = target.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise LaunchError(f"Failed to write {target}: {exc}") from exc
    return target


def human_kv(title: str, rows: list[tuple[str, object]]) -> str:
    """Render key-value rows as concise human-readable text.

    Effects:
    pure
    """
    lines = [title]
    for key, value in rows:
        if value is None:
            continue
        lines.append(f"{key}: {value}")
    return "\n".join(lines)


def render_events_human(events: list[dict[str, object]]) -> str:
    """Render event mappings as a fixed-column human-readable table.

    Effects:
    pure
    """
    if not events:
        return "EVENTS\n(empty)"
    header = f"{'TIMESTAMP':<21} {'EVENT':<25} {'ACTOR':<15} SUMMARY"
    lines = ["EVENTS", header]
    for evt in events:
        ts_raw = str(evt.get("ts", ""))
        ts = ts_raw[:19].replace("T", " ") if ts_raw else ""
        event_type = str(evt.get("event", ""))
        actor_ref = evt.get("actor")
        if isinstance(actor_ref, dict):
            actor = str(actor_ref.get("actor_name", ""))
        else:
            actor = ""
        summary = _event_summary(evt)
        lines.append(f"{ts:<21} {event_type:<25} {actor:<15} {summary}")
    return "\n".join(lines)


def _event_summary(evt: dict[str, object]) -> str:
    data = evt.get("data")
    if not isinstance(data, dict):
        return ""
    for key in (
        "summary",
        "message",
        "reason",
        "evidence",
        "command",
        "todo_id",
        "check_id",
        "criterion_id",
        "run_id",
        "lock_id",
        "status",
        "slug",
        "title",
    ):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    parts = [
        f"{k}={v}" for k, v in data.items() if isinstance(v, str | int | float | bool)
    ]
    return " ".join(parts[:3])
