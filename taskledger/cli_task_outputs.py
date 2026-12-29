from __future__ import annotations

from pathlib import Path
from typing import Annotated, cast

import typer

from taskledger.cli_common import (
    TaskOption,
    TaskRefArgument,
    cli_state_from_context,
    emit_error,
    emit_payload,
    launch_error_exit_code,
    resolve_task_target,
)
from taskledger.errors import LaunchError
from taskledger.services.task_export import TaskMarkdownExportOptions
from taskledger.services.task_export import (
    export_task_markdown as _export_task_markdown,
)
from taskledger.services.task_reports import ReportPreset, TaskReportOptions
from taskledger.services.task_reports import render_task_report as _render_task_report


def _report_command(
    ctx: typer.Context,
    task_arg: TaskRefArgument = None,
    task_ref: TaskOption = None,
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="Write report to file."),
    ] = None,
    format_name: Annotated[str, typer.Option("--format")] = "markdown",
    preset: Annotated[str, typer.Option("--preset")] = "full",
    section: Annotated[
        list[str] | None,
        typer.Option("--section", help="Render only this section. Repeatable."),
    ] = None,
    include: Annotated[
        list[str] | None,
        typer.Option("--include", help="Add a section. Repeatable."),
    ] = None,
    without: Annotated[
        list[str] | None,
        typer.Option("--without", help="Remove a section. Repeatable."),
    ] = None,
    events_limit: Annotated[int, typer.Option("--events-limit")] = 50,
    command_log_limit: Annotated[
        int,
        typer.Option("--command-log-limit"),
    ] = 100,
    include_command_output: Annotated[
        bool,
        typer.Option("--include-command-output/--no-include-command-output"),
    ] = False,
    include_empty: Annotated[
        bool,
        typer.Option(
            "--include-empty/--no-include-empty",
        ),
    ] = True,
) -> None:
    """Render a task report and optionally write it to a file.

    Effects:
    filesystem-read
    filesystem-write
    process-io
    """
    state = cli_state_from_context(ctx)
    try:
        target = resolve_task_target(
            state.cwd,
            arg_ref=task_arg,
            option_ref=task_ref,
            command="task report",
        )
        task = target.task
        payload = _render_task_report(
            state.cwd,
            task.id,
            options=TaskReportOptions(
                sections=tuple(section or ()),
                include_sections=tuple(include or ()),
                exclude_sections=tuple(without or ()),
                events_limit=events_limit,
                command_log_limit=command_log_limit,
                include_command_output=include_command_output,
                include_empty=include_empty,
                preset=cast(ReportPreset, preset),
            ),
            format_name=format_name,
        )
        content = payload.get("content")
        if output is not None:
            if not isinstance(content, str):
                raise LaunchError("Task report content was not rendered as text.")
            from taskledger.cli_common import write_text_output

            written = write_text_output(output, content)
            payload = dict(payload)
            payload["output_path"] = str(written)
            human = f"wrote task report {task.id} to {written}"
        else:
            if isinstance(content, str) and format_name == "markdown":
                human = content
            else:
                human = None
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    emit_payload(ctx, payload, human=human)


def _export_command(
    ctx: typer.Context,
    task_arg: TaskRefArgument = None,
    task_ref: TaskOption = None,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    include_source_files: Annotated[
        bool,
        typer.Option("--include-source-files/--no-source-files"),
    ] = True,
    source_file: Annotated[
        list[str] | None,
        typer.Option(
            "--source-file",
            help="Extra workspace source file to include. Repeatable.",
        ),
    ] = None,
    include_command_output: Annotated[
        bool,
        typer.Option("--include-command-output/--no-command-output"),
    ] = False,
    command_log_limit: Annotated[int, typer.Option("--command-log-limit")] = 200,
    events_limit: Annotated[int, typer.Option("--events-limit")] = 200,
    max_source_file_bytes: Annotated[
        int, typer.Option("--max-source-file-bytes")
    ] = 128_000,
    max_total_source_bytes: Annotated[
        int, typer.Option("--max-total-source-bytes")
    ] = 1_000_000,
) -> None:
    """Export a task record and selected source artifacts.

    Effects:
    filesystem-read
    filesystem-write
    process-io
    """
    state = cli_state_from_context(ctx)
    try:
        target = resolve_task_target(
            state.cwd,
            arg_ref=task_arg,
            option_ref=task_ref,
            command="task export",
        )
        payload = _export_task_markdown(
            state.cwd,
            target.task.id,
            options=TaskMarkdownExportOptions(
                include_source_files=include_source_files,
                extra_source_files=tuple(source_file or ()),
                include_command_output=include_command_output,
                command_log_limit=command_log_limit,
                events_limit=events_limit,
                max_source_file_bytes=max_source_file_bytes,
                max_total_source_bytes=max_total_source_bytes,
            ),
        )
        content = payload.get("content")
        if not isinstance(content, str):
            raise LaunchError("Task export content was not rendered as text.")
        if output is not None:
            from taskledger.cli_common import write_text_output

            written = write_text_output(output, content)
            payload = dict(payload)
            payload.pop("content", None)
            payload["output_path"] = str(written)
            human = f"wrote task export {target.task.id} to {written}"
        else:
            human = content
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    emit_payload(ctx, payload, human=human)


def _register_task_output_commands(app: typer.Typer) -> None:
    """Register task report and export commands.

    Effects:
    process-state
    """
    app.command("report")(_report_command)
    app.command("export")(_export_command)
