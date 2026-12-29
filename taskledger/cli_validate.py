from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, cast

import typer

from taskledger.api.task_runs import (
    add_validation_check,
    finish_validation,
    resume_validation,
    run_validation_command,
    show_task_run,
    start_validation,
    validation_status,
    waive_criterion,
)
from taskledger.cli_common import (
    TaskOption,
    TaskRefArgument,
    cli_state_from_context,
    emit_error,
    emit_managed_command_streams,
    emit_payload,
    invoke,
    launch_error_exit_code,
    reject_workflow_positional_task_ref,
    resolve_cli_actor_harness,
    resolve_cli_task,
)
from taskledger.errors import LaunchError


def _render_validation_status(payload: dict[str, Any]) -> str:
    """Render validation gate report to human-readable text."""
    lines = []

    task_id = payload.get("task_id", "?")
    task_slug = payload.get("task_slug", "?")
    lines.append(f"Validation status for {task_slug} ({task_id})")
    lines.append("")

    run_id = payload.get("run_id", "?")
    lines.append(f"Run: {run_id}")
    lines.append("")

    accepted_plan = payload.get("accepted_plan", {})
    plan_version = accepted_plan.get("version", "none")
    plan_status = accepted_plan.get("status", "none")
    lines.append(f"Accepted plan: v{plan_version} {plan_status}")

    implementation = payload.get("implementation", {})
    impl_run_id = implementation.get("run_id", "none")
    impl_status = implementation.get("status", "none")
    lines.append(f"Implementation: {impl_run_id} {impl_status}")
    lines.append("")

    lines.append("Criteria:")
    criteria = payload.get("criteria", [])
    for crit in criteria:
        crit_id = crit.get("id", "?")
        mandatory = "[mandatory]" if crit.get("mandatory") else ""
        latest_status = crit.get("latest_status", "not_run")
        satisfied = crit.get("satisfied", False)
        checkbox = "[x]" if satisfied else "[ ]"
        text = crit.get("text", "")
        lines.append(f"  {checkbox} {crit_id} {mandatory} {latest_status}")
        if text:
            lines.append(f"      {text}")
        evidence = crit.get("evidence", [])
        if evidence:
            lines.append(f"      evidence: {', '.join(evidence)}")
    lines.append("")

    behavior_evidence = payload.get("behavior_evidence", {})
    if behavior_evidence:
        lines.append("Behavior evidence:")
        states = behavior_evidence.get("states", {})
        if isinstance(states, dict) and states:
            for example_id, state in states.items():
                lines.append(f"  - {example_id}: {state}")
        else:
            lines.append("  none linked")
        lines.append("")

    todos = payload.get("todos", {})
    open_todos = todos.get("open_mandatory", [])
    if open_todos:
        lines.append("Mandatory todos:")
        for todo_id in open_todos:
            lines.append(f"  [ ] {todo_id}")
        lines.append("")

    dependencies = payload.get("dependencies", {})
    dep_blockers = dependencies.get("blockers", [])
    if dep_blockers:
        lines.append("Dependencies:")
        for blocker in dep_blockers:
            lines.append(f"  - {blocker}")
        lines.append("")

    implementation_snapshot = payload.get("implementation_snapshot")
    if isinstance(implementation_snapshot, dict):
        lines.append("Implementation snapshot:")
        status = "ok" if implementation_snapshot.get("ok") else "mismatch"
        lines.append(f"  status: {status}")
        lines.append(
            f"  reason: {implementation_snapshot.get('reason_code', 'unknown')}"
        )
        command = implementation_snapshot.get("command_hint")
        if command:
            lines.append(f"  command: {command}")
        lines.append("")
    can_finish = payload.get("can_finish_passed", False)
    lines.append(f"Can finish passed: {'yes' if can_finish else 'no'}")

    blockers = payload.get("blockers", [])
    if blockers:
        lines.append("")
        lines.append("Blockers:")
        for blocker in blockers:
            kind = blocker.get("kind", "?")
            ref = blocker.get("ref", "")
            message = blocker.get("message", "")
            hint = blocker.get("command_hint", "")
            ref_str = f" {ref}" if ref else ""
            lines.append(f"  - {kind}{ref_str}: {message}")
            if hint:
                lines.append(f"    {hint}")

    return "\n".join(lines)


def validation_command_command(
    ctx: typer.Context,
    cwd: Annotated[
        Path | None,
        typer.Option(
            "--cwd", help="Command working directory, including an external project."
        ),
    ] = None,
    allow_failure: Annotated[bool, typer.Option("--allow-failure")] = False,
    task_ref: TaskOption = None,
) -> None:
    """Execute and record a validation command.

    Effects:
    filesystem-read
    filesystem-write
    process-io
    system-time
    """
    state = cli_state_from_context(ctx)
    argv = tuple(ctx.args)
    payload = invoke(
        ctx,
        lambda: run_validation_command(
            state.cwd,
            resolve_cli_task(state.cwd, task_ref).id,
            argv=argv,
            command_cwd=cwd or state.managed_command_cwd,
        ),
    )
    emit_managed_command_streams(ctx, payload)
    emit_payload(
        ctx,
        payload,
        human=f"ran validation command exit={payload['exit_code']}",
    )
    raw_exit_code = payload.get("exit_code", 0)
    if isinstance(raw_exit_code, int):
        exit_code = raw_exit_code
    elif isinstance(raw_exit_code, str) and raw_exit_code.isdigit():
        exit_code = int(raw_exit_code)
    else:
        exit_code = 0
    if exit_code != 0 and not allow_failure:
        from taskledger.services.agent_logging import note_error

        note_error("validation command failed", exit_code=exit_code)
        raise typer.Exit(code=exit_code)


def _register_validate_resume_command(app: typer.Typer) -> None:
    @app.command("resume")
    def resume_command(
        ctx: typer.Context,
        reason: Annotated[str, typer.Option("--reason")],
        run_id: Annotated[
            str | None,
            typer.Option("--run", help="Existing validation run to resume."),
        ] = None,
        task_ref: TaskOption = None,
        actor: Annotated[
            str | None,
            typer.Option("--actor", help="Actor type: user, agent, or system."),
        ] = None,
        actor_name: Annotated[str | None, typer.Option("--actor-name")] = None,
        actor_role: Annotated[str | None, typer.Option("--actor-role")] = None,
        harness: Annotated[str | None, typer.Option("--harness")] = None,
        session_id: Annotated[str | None, typer.Option("--session-id")] = None,
        repair_expired_lock: Annotated[
            bool,
            typer.Option(
                "--repair-expired-lock",
                help="Release the matching expired validating lock and reacquire it.",
            ),
        ] = False,
    ) -> None:
        """Resume an existing validation run by reacquiring its validating lock."""
        state = cli_state_from_context(ctx)
        try:
            task = resolve_cli_task(state.cwd, task_ref)
            resolved_actor, resolved_harness = resolve_cli_actor_harness(
                actor=actor,
                actor_name=actor_name,
                actor_role=actor_role,
                harness=harness,
                session_id=session_id,
                workspace_root=state.cwd,
            )
            payload = resume_validation(
                state.cwd,
                task.id,
                run_id=run_id,
                reason=reason,
                actor=resolved_actor,
                harness=resolved_harness,
                repair_expired_lock=repair_expired_lock,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        if payload.get("already_active"):
            lock_payload = payload.get("lock")
            lock_id = (
                lock_payload.get("lock_id", "unknown")
                if isinstance(lock_payload, dict)
                else "unknown"
            )
            human = (
                f"validation run {payload['run_id']} is already active "
                "in this execution "
                f"and owns lock {lock_id}. No resume or lock repair is required."
            )
        else:
            human = f"resumed validation {payload['run_id']}"
        emit_payload(ctx, payload, human=human)


def register_validate_commands(app: typer.Typer) -> None:
    """Register validation-run commands on the supplied Typer app.

    Effects:
    process-state
    """
    _register_validate_resume_command(app)
    app.command(
        "command",
        context_settings={
            "allow_extra_args": True,
            "ignore_unknown_options": True,
        },
    )(validation_command_command)

    @app.command("start")
    def start_command(
        ctx: typer.Context,
        task_arg: TaskRefArgument = None,
        task_ref: TaskOption = None,
        actor: Annotated[
            str | None,
            typer.Option("--actor", help="Actor type: user, agent, or system."),
        ] = None,
        actor_name: Annotated[
            str | None,
            typer.Option("--actor-name", help="Actor name."),
        ] = None,
        actor_role: Annotated[
            str | None,
            typer.Option("--actor-role", help="Actor role in task lifecycle."),
        ] = None,
        harness: Annotated[
            str | None,
            typer.Option("--harness", help="Harness name."),
        ] = None,
        session_id: Annotated[
            str | None,
            typer.Option("--session-id", help="Session identifier."),
        ] = None,
        refresh_implementation_snapshot_flag: Annotated[
            bool,
            typer.Option(
                "--refresh-implementation-snapshot",
                help="Refresh implementation snapshot before starting validation.",
            ),
        ] = False,
        reason: Annotated[
            str | None,
            typer.Option("--reason", help="Reason for snapshot refresh."),
        ] = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            if task_arg:
                reject_workflow_positional_task_ref("validate start", task_arg)
            task = resolve_cli_task(state.cwd, task_ref)
            resolved_actor, resolved_harness = resolve_cli_actor_harness(
                actor=actor,
                actor_name=actor_name,
                actor_role=actor_role,
                harness=harness,
                session_id=session_id,
                workspace_root=state.cwd,
            )
            payload = start_validation(
                state.cwd,
                task.id,
                actor=resolved_actor,
                harness=resolved_harness,
                refresh_implementation_snapshot_first=refresh_implementation_snapshot_flag,
                refresh_reason=reason,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(ctx, payload, human=f"started validation {payload['run_id']}")

    def _emit_check(
        ctx: typer.Context,
        *,
        name: str | None,
        criterion: str | None,
        status: str,
        details: str | None,
        evidence: list[str] | None,
        task_ref: str | None,
        implementation_check_refs: list[str] | None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            task = resolve_cli_task(state.cwd, task_ref)
            run = add_validation_check(
                state.cwd,
                task.id,
                name=name,
                criterion_id=criterion,
                status=status,
                details=details,
                evidence=tuple(evidence or ()),
                implementation_check_refs=tuple(implementation_check_refs or ()),
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(ctx, run.to_dict(), human=f"added check to {run.run_id}")

    @app.command("check")
    def check_command(
        ctx: typer.Context,
        criterion: Annotated[str, typer.Option("--criterion")],
        status: Annotated[str, typer.Option("--status")] = "pass",
        evidence: Annotated[list[str] | None, typer.Option("--evidence")] = None,
        implementation_check_refs: Annotated[
            list[str] | None,
            typer.Option(
                "--from-implementation-check",
                help="Explicitly adopt reusable implementation check evidence.",
            ),
        ] = None,
        name: Annotated[str | None, typer.Option("--name")] = None,
        details: Annotated[str | None, typer.Option("--details")] = None,
        task_ref: TaskOption = None,
    ) -> None:
        _emit_check(
            ctx,
            name=name,
            criterion=criterion,
            status=status,
            details=details,
            evidence=evidence,
            task_ref=task_ref,
            implementation_check_refs=implementation_check_refs,
        )

    @app.command("finish")
    def finish_command(
        ctx: typer.Context,
        result: Annotated[str, typer.Option("--result")],
        summary: Annotated[str, typer.Option("--summary")],
        recommendation: Annotated[str | None, typer.Option("--recommendation")] = None,
        task_ref: TaskOption = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            task = resolve_cli_task(state.cwd, task_ref)
            payload = finish_validation(
                state.cwd,
                task.id,
                result=result,
                summary=summary,
                recommendation=recommendation,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(ctx, payload, human=f"finished validation {payload['run_id']}")

    @app.command("show")
    def show_command(
        ctx: typer.Context,
        run_id: Annotated[str | None, typer.Option("--run")] = None,
        task_ref: TaskOption = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            task = resolve_cli_task(state.cwd, task_ref)
            payload = show_task_run(
                state.cwd,
                task.id,
                run_id=run_id,
                run_type="validation",
            )
            status_payload = validation_status(state.cwd, task.id, run_id=run_id)
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        run = payload["run"]
        assert isinstance(run, dict)
        status_result = cast(dict[str, Any], status_payload.get("result", {}))
        human_output = _render_validation_status(status_result)
        emit_payload(ctx, payload, human=human_output)

    @app.command("status")
    def status_command(
        ctx: typer.Context,
        task_ref: TaskOption = None,
        run: Annotated[str | None, typer.Option("--run")] = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            task = resolve_cli_task(state.cwd, task_ref)
            payload = validation_status(state.cwd, task.id, run_id=run)
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        result = cast(dict[str, Any], payload.get("result", {}))
        human_output = _render_validation_status(result)
        emit_payload(ctx, payload, human=human_output)

    @app.command("waive")
    def waive_command(
        ctx: typer.Context,
        criterion: Annotated[str, typer.Option("--criterion")],
        reason: Annotated[str, typer.Option("--reason")],
        actor: Annotated[str, typer.Option("--actor")] = "user",
        task_ref: TaskOption = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            if actor != "user":
                raise LaunchError("Only user actors can waive criteria.")
            task = resolve_cli_task(state.cwd, task_ref)
            run = waive_criterion(
                state.cwd,
                task.id,
                criterion_id=criterion,
                reason=reason,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(ctx, run.to_dict(), human=f"waived criterion {criterion}")
