from __future__ import annotations

import typer

from taskledger.api.work_history import list_work_history
from taskledger.cli_common import (
    cli_state_from_context,
    emit_error,
    emit_payload,
    launch_error_exit_code,
)
from taskledger.errors import LaunchError


def register_history_commands(app: typer.Typer) -> None:
    """Register the read-only project work-history command.

    Effects:
    process-state
    """

    @app.command("history")
    def history_command(ctx: typer.Context) -> None:
        """Show local completed tasks and independent external-work records."""
        state = cli_state_from_context(ctx)
        try:
            payload = list_work_history(state.cwd)
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(ctx, payload, human=_render_history(payload))


def _render_history(payload: dict[str, object]) -> str:
    project = payload.get("project")
    counts = payload.get("counts")
    items = payload.get("items")
    project_name = (
        project.get("name", "project") if isinstance(project, dict) else "project"
    )
    total = counts.get("total", 0) if isinstance(counts, dict) else 0
    lines = [f"Work history: {project_name} ({total} items)"]
    if not isinstance(items, list) or not items:
        lines.append("No completed tasks or external work records.")
        return "\n".join(lines)
    for item in items:
        if not isinstance(item, dict):
            continue
        status = item.get("status", "unknown")
        lines.append(
            f"- [{item.get('kind', 'work')}] {item.get('title', '?')} ({status})"
        )
        origin = item.get("origin")
        if isinstance(origin, dict):
            lines.append(
                f"  origin: {origin.get('project_name', '?')} / "
                f"{origin.get('task_ref', '?')}"
            )
        validation = item.get("validation_outcome", "not_run")
        lines.append(f"  validation: {validation}")
    return "\n".join(lines)
