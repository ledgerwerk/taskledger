from __future__ import annotations

from pathlib import Path
from typing import Annotated, cast

import typer

from taskledger.api.storage import sync_commit, sync_preflight, sync_status
from taskledger.api.sync import (
    sync_git_commit,
    sync_git_hooks_install,
    sync_git_hooks_status,
    sync_git_hooks_uninstall,
    sync_git_init,
    sync_git_paths,
    sync_git_pull,
    sync_git_push,
    sync_git_status,
)
from taskledger.cli_common import (
    cli_state_from_context,
    emit_error,
    emit_payload,
    launch_error_exit_code,
)
from taskledger.errors import LaunchError


def _sync_location_data_path(location: dict[str, object]) -> str:
    """Return the data path from a storage location, handling legacy and canonical."""
    legacy = location.get("taskledger_dir")
    if isinstance(legacy, str) and legacy:
        return legacy
    mounts = location.get("mounts")
    if isinstance(mounts, dict):
        data = mounts.get("data")
        if isinstance(data, dict):
            path = data.get("path")
            if isinstance(path, str) and path:
                return path
    return "<unresolved>"


def _render_sync_preflight(payload: dict[str, object]) -> str:
    location = payload["location"]
    assert isinstance(location, dict)
    lines = [
        f"Storage: {_sync_location_data_path(location)}",
        f"Exists: {'yes' if payload.get('taskledger_dir_exists') else 'no'}",
        f"Doctor: {'healthy' if payload.get('doctor_healthy') else 'issues found'}",
        f"Active locks: {location.get('active_lock_count', 0)}",
        (
            "Tracked in workspace Git: "
            f"{'yes' if payload.get('tracked_in_workspace_git') else 'no'}"
        ),
    ]
    git_status_lines = payload.get("git_status_lines", [])
    if isinstance(git_status_lines, list) and git_status_lines:
        lines.append("Git status:")
        lines.extend(str(item) for item in git_status_lines)
    warnings = payload.get("warnings", [])
    if isinstance(warnings, list) and warnings:
        lines.append("Warnings:")
        lines.extend(f"- {item}" for item in warnings if isinstance(item, str))
    return "\n".join(lines)


def _render_sync_status(payload: dict[str, object]) -> str:
    lines = [
        f"Storage: {payload['taskledger_dir']}",
        f"Git repo: {payload['git_root'] or 'no'}",
        f"Active locks: {payload['active_lock_count']}",
    ]
    status_lines = payload.get("status_lines", [])
    if isinstance(status_lines, list) and status_lines:
        lines.append("Git status:")
        lines.extend(str(item) for item in status_lines)
    else:
        lines.append("Git status: clean")
    warnings = payload.get("warnings", [])
    if isinstance(warnings, list) and warnings:
        lines.append("Warnings:")
        lines.extend(f"- {item}" for item in warnings if isinstance(item, str))
    return "\n".join(lines)


def _render_sync_commit(payload: dict[str, object]) -> str:
    lines = [
        f"Committed storage repo at {payload['git_root']}",
        f"Commit: {payload['commit']}",
        f"Path: {payload['relative_path']}",
    ]
    warnings = payload.get("warnings", [])
    if isinstance(warnings, list) and warnings:
        lines.append("Warnings:")
        lines.extend(f"- {item}" for item in warnings if isinstance(item, str))
    return "\n".join(lines)


def _extend_warnings(lines: list[str], payload: dict[str, object]) -> list[str]:
    warnings = payload.get("warnings", [])
    if isinstance(warnings, list) and warnings:
        lines.append("Warnings:")
        lines.extend(f"- {item}" for item in warnings if isinstance(item, str))
    return lines


def _render_git_sync_status(payload: dict[str, object]) -> str:
    outside_dirty_count = payload.get("outside_dirty_count", 0)
    lines = [
        "Git sync status:",
        f"  repo: {payload['repo_path']}",
        f"  project path: {payload['project_path']}",
        f"  storage: {payload['storage_path']}",
        (f"  current project dirty: {'yes' if payload.get('project_dirty') else 'no'}"),
        (
            "  outside dirty: "
            + (
                f"{outside_dirty_count} path(s)"
                if isinstance(outside_dirty_count, int) and outside_dirty_count
                else "no"
            )
        ),
        f"  ahead: {payload['ahead']}",
        f"  behind: {payload['behind']}",
        f"  active locks: {payload['active_lock_count']}",
    ]
    project_status_lines = payload.get("project_status_lines", [])
    if isinstance(project_status_lines, list) and project_status_lines:
        lines.append("")
        lines.append("Current project changes:")
        lines.extend(
            f"  {item}" for item in project_status_lines if isinstance(item, str)
        )
    outside_status_lines = payload.get("outside_status_lines", [])
    if isinstance(outside_status_lines, list) and outside_status_lines:
        lines.append("")
        lines.append("Other project changes:")
        lines.extend(
            f"  {item}" for item in outside_status_lines if isinstance(item, str)
        )
    return "\n".join(_extend_warnings(lines, payload))


def _render_git_sync_commit(
    payload: dict[str, object],
    *,
    label: str = "Git sync commit",
) -> str:
    lines = [
        f"{label}:",
        f"  repo: {payload['repo_path']}",
        f"  project path: {payload['project_path']}",
        f"  committed: {'yes' if payload['committed'] else 'no'}",
        f"  commit: {payload['commit_hash'] or '-'}",
    ]
    return "\n".join(_extend_warnings(lines, payload))


def _render_git_sync_network(payload: dict[str, object], *, label: str) -> str:
    lines = [
        f"{label}:",
        f"  repo: {payload['repo_path']}",
        f"  project path: {payload['project_path']}",
    ]
    if "pulled" in payload:
        lines.append(f"  pulled: {'yes' if payload['pulled'] else 'no'}")
    if "committed" in payload:
        lines.append(f"  committed: {'yes' if payload['committed'] else 'no'}")
    if "commit_hash" in payload:
        lines.append(f"  commit: {payload['commit_hash'] or '-'}")
    if "pushed" in payload:
        lines.append(f"  pushed: {'yes' if payload['pushed'] else 'no'}")
    if "doctor_healthy" in payload:
        lines.append(
            f"  doctor: {'healthy' if payload['doctor_healthy'] else 'issues'}"
        )
    if payload.get("include_outside_project"):
        outside_dirty_count = payload.get("outside_dirty_count", 0)
        if isinstance(outside_dirty_count, int):
            lines.append(f"  outside dirty included: {outside_dirty_count} path(s)")
    return "\n".join(_extend_warnings(lines, payload))


def _select_sync_git_path(payload: dict[str, object], kind: str) -> str:
    mapping = {
        "repo": "repo_path",
        "project": "project_path",
        "storage": "storage_path",
    }
    selected = payload[mapping[kind]]
    assert isinstance(selected, str)
    return selected


def register_sync_commands(app: typer.Typer) -> None:
    """Register Git synchronization commands on the supplied Typer app.

    Effects:
    process-state
    """
    sync_git_app = typer.Typer(
        add_completion=False,
        help="Sync taskledger state through a Git repository.",
    )
    sync_git_hooks_app = typer.Typer(
        add_completion=False,
        help="Manage taskledger-managed Git hooks.",
    )
    app.add_typer(sync_git_app, name="git")
    sync_git_app.add_typer(sync_git_hooks_app, name="hooks")

    _register_git_commands(sync_git_app)
    _register_git_hook_commands(sync_git_hooks_app)

    @app.command("preflight")
    def preflight_command(ctx: typer.Context) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_preflight(state.cwd)
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(
            ctx,
            payload,
            result_type="sync_preflight",
            human=_render_sync_preflight(payload),
        )

    @app.command("status")
    def status_command(ctx: typer.Context) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_status(state.cwd)
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(
            ctx,
            payload,
            result_type="sync_status",
            human=_render_sync_status(payload),
        )

    @app.command("commit")
    def commit_command(
        ctx: typer.Context,
        message: Annotated[
            str,
            typer.Option(
                "--message",
                help="Commit message for storage state.",
            ),
        ],
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_commit(state.cwd, message=message)
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(
            ctx,
            payload,
            result_type="sync_commit",
            human=_render_sync_commit(payload),
        )


def _register_git_commands(sync_git_app: typer.Typer) -> None:
    @sync_git_app.command("init")
    def git_init_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        remote_url: Annotated[str | None, typer.Option("--remote-url")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        adopt_existing: Annotated[bool, typer.Option("--adopt-existing")] = False,
        mode: Annotated[str, typer.Option("--mode", help="move or copy")] = "move",
        hooks: Annotated[bool, typer.Option("--hooks/--no-hooks")] = False,
        force_hooks: Annotated[bool, typer.Option("--force-hooks")] = False,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_init(
                state.cwd,
                repo=repo,
                remote_url=remote_url,
                remote=remote,
                branch=branch,
                project_path=project_path,
                adopt_existing=adopt_existing,
                mode=mode,
                install_hooks=hooks,
                force_hooks=force_hooks,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        human = (
            "Git sync repository initialized:\n"
            f"  repo: {payload['repo_path']}\n"
            f"  project path: {payload['project_path']}\n"
            f"  storage: {payload['storage_path']}\n"
            f"  branch: {payload['branch']}\n"
            f"  remote: {payload['remote']}\n"
            "  taskledger_dir updated: "
            f"{'yes' if payload['taskledger_dir_updated'] else 'no'}"
        )
        emit_payload(ctx, payload, result_type="sync_git_init", human=human)

    @sync_git_app.command("status")
    def git_status_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_status(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(
            ctx,
            payload,
            result_type="sync_git_status",
            human=_render_git_sync_status(payload),
        )

    @sync_git_app.command("cd")
    def git_cd_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_paths(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        repo_path = payload["repo_path"]
        assert isinstance(repo_path, str)
        emit_payload(ctx, payload, result_type="sync_git_paths", human=repo_path)

    @sync_git_app.command("path")
    def git_path_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
        kind: Annotated[
            str,
            typer.Option(
                "--kind",
                help="Which sync path to print: repo, project, storage.",
            ),
        ] = "repo",
    ) -> None:
        if kind not in {"repo", "project", "storage"}:
            emit_error(
                ctx,
                LaunchError("sync git path --kind must be repo, project, or storage."),
            )
            raise typer.Exit(code=2)
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_paths(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        selected_path = _select_sync_git_path(payload, kind)
        emit_payload(
            ctx,
            {
                **payload,
                "selected_kind": kind,
                "selected_path": selected_path,
            },
            result_type="sync_git_paths",
            human=selected_path,
        )

    @sync_git_app.command("commit")
    def git_commit_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
        message: Annotated[str | None, typer.Option("--message")] = None,
        allow_active_locks: Annotated[
            bool, typer.Option("--allow-active-locks")
        ] = False,
        quiet: Annotated[bool, typer.Option("--quiet")] = False,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_commit(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
                message=message,
                allow_active_locks=allow_active_locks,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(
            ctx,
            payload,
            result_type="sync_git_commit",
            human="" if quiet else _render_git_sync_commit(payload),
        )

    @sync_git_app.command(
        "pull",
        help=(
            "Pull the shared sibling repository; canonical pulls require a clean "
            "working tree."
        ),
    )
    def git_pull_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
        allow_dirty: Annotated[bool, typer.Option("--allow-dirty")] = False,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_pull(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
                allow_dirty=allow_dirty,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(
            ctx,
            payload,
            result_type="sync_git_pull",
            human=_render_git_sync_network(payload, label="Git sync pull"),
        )

    @sync_git_app.command(
        "push",
        help="Commit Taskledger state only, then push the shared repository.",
    )
    def git_push_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
        message: Annotated[str | None, typer.Option("--message")] = None,
        allow_dirty: Annotated[bool, typer.Option("--allow-dirty")] = False,
        allow_active_locks: Annotated[
            bool, typer.Option("--allow-active-locks")
        ] = False,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_push(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
                message=message,
                allow_dirty=allow_dirty,
                allow_active_locks=allow_active_locks,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        emit_payload(
            ctx,
            payload,
            result_type="sync_git_push",
            human=_render_git_sync_network(payload, label="Git sync push"),
        )


def _register_git_hook_commands(sync_git_hooks_app: typer.Typer) -> None:
    @sync_git_hooks_app.command("install")
    def hooks_install_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
        force: Annotated[bool, typer.Option("--force")] = False,
        quiet: Annotated[bool, typer.Option("--quiet")] = True,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_hooks_install(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
                force=force,
                quiet=quiet,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        human = (
            "Installed hooks: "
            + ", ".join(cast(list[str], payload["installed"]) or ["none"])
            + "\nSkipped hooks: "
            + ", ".join(cast(list[str], payload["skipped"]) or ["none"])
        )
        emit_payload(ctx, payload, result_type="sync_git_hooks_install", human=human)

    @sync_git_hooks_app.command("status")
    def hooks_status_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_hooks_status(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        human = "\n".join(
            f"{item['hook']}: {item['status']}"
            for item in cast(list[dict[str, str]], payload["hooks"])
        )
        emit_payload(ctx, payload, result_type="sync_git_hooks_status", human=human)

    @sync_git_hooks_app.command("uninstall")
    def hooks_uninstall_command(
        ctx: typer.Context,
        repo: Annotated[Path | None, typer.Option("--repo")] = None,
        project_path: Annotated[str | None, typer.Option("--project-path")] = None,
        remote: Annotated[str | None, typer.Option("--remote")] = None,
        branch: Annotated[str | None, typer.Option("--branch")] = None,
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = sync_git_hooks_uninstall(
                state.cwd,
                repo=repo,
                project_path=project_path,
                remote=remote,
                branch=branch,
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        human = (
            "Removed hooks: "
            + ", ".join(cast(list[str], payload["removed"]) or ["none"])
            + "\nSkipped hooks: "
            + ", ".join(cast(list[str], payload["skipped"]) or ["none"])
        )
        emit_payload(ctx, payload, result_type="sync_git_hooks_uninstall", human=human)
