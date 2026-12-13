from __future__ import annotations

from typing import Annotated, cast

import typer

from taskledger.api.repair import repair_non_implementation_changes
from taskledger.api.tasks import repair_planning_command_changes
from taskledger.cli_common import (
    CLIState,
    emit_error,
    emit_payload,
    launch_error_exit_code,
    resolve_cli_task,
)
from taskledger.errors import LaunchError


def repair_change_runs_command(
    ctx: typer.Context,
    apply: Annotated[
        bool, typer.Option("--apply", help="Apply the reviewed reconciliation plan.")
    ] = False,
    plan_id: Annotated[str | None, typer.Option("--plan-id")] = None,
    reason: Annotated[str, typer.Option("--reason")] = "",
    task_ref: Annotated[
        str | None,
        typer.Option("--task", help="Task ref. Defaults to the active task."),
    ] = None,
) -> None:
    """Review or apply change records missing implementation provenance.

    Effects:
    filesystem-read
    filesystem-write
    process-io
    system-time
    """
    state = ctx.obj
    assert isinstance(state, CLIState)
    try:
        task = resolve_cli_task(state.cwd, task_ref)
        payload = repair_non_implementation_changes(
            state.cwd,
            task.id,
            apply=apply,
            plan_id=plan_id,
            reason=reason,
        )
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc

    status = str(payload.get("status", "unknown"))
    changes = cast(list[dict[str, object]], payload.get("changes", []))
    if status == "dry_run":
        human_lines = [
            f"change-run reconciliation dry run for {payload['task_id']}",
            f"plan_id: {payload['plan_id']}",
        ]
        for change in changes:
            human_lines.append(
                f"  - {change['change_id']}: {change['kind']} {change['path']} "
                f"(run {change['implementation_run']}, type {change['run_type']})"
            )
    elif status == "reconciled":
        reconciled = cast(list[str], payload.get("reconciled_changes", []))
        human_lines = [
            f"reconciled {len(reconciled)} change records for {payload['task_id']}",
            f"audit_event_id: {payload['audit_event_id']}",
        ]
    else:
        human_lines = [f"no change-run reconciliation needed for {payload['task_id']}"]
    emit_payload(ctx, payload, human="\n".join(human_lines))


def repair_planning_command_changes_command(
    ctx: typer.Context,
    reason: Annotated[str, typer.Option("--reason")],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Show what would be repaired without making changes.",
        ),
    ] = False,
    task_ref: Annotated[
        str | None,
        typer.Option("--task", help="Task ref. Defaults to the active task."),
    ] = None,
) -> None:
    """Move planning command records to their run worklog when requested.

    Effects:
    filesystem-read
    filesystem-write
    process-io
    system-time
    """
    state = ctx.obj
    assert isinstance(state, CLIState)
    try:
        task = resolve_cli_task(state.cwd, task_ref)
        payload = repair_planning_command_changes(
            state.cwd,
            task.id,
            reason=reason,
            dry_run=dry_run,
        )
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    repaired = cast(list[str], payload.get("repaired_changes", []))
    dry_run_str = " (dry run)" if payload.get("dry_run") else ""
    if repaired:
        human_lines = [
            f"repaired {len(repaired)} planning command changes{dry_run_str}:",
        ]
        for change_id in repaired:
            human_lines.append(f"  - {change_id}")
        human = "\n".join(human_lines)
    else:
        human = f"no planning command changes to repair{dry_run_str}"
    emit_payload(ctx, payload, human=human)
