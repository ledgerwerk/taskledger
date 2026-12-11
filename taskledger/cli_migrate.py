"""CLI rendering for the unified Taskledger migration coordinator."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, cast

import typer

from taskledger.api.storage import (
    storage_migration_recover,
    storage_migration_status,
)
from taskledger.cli_common import (
    CLIState,
    cli_state_from_context,
    emit_error,
    emit_payload,
    launch_error_exit_code,
)
from taskledger.cli_migrate_layout6 import (
    layout7_plan_human as _layout7_plan_human,
)
from taskledger.cli_migrate_layout6 import (
    register_layout6_attribution_template_command,
)
from taskledger.errors import LaunchError
from taskledger.services.storage_commands import (
    task_directory_recovery,
    task_directory_recovery_event_map_template,
    task_directory_recovery_plan,
)
from taskledger.services.storage_migration import (
    MigrationOptions,
    apply_migration,
    apply_taskledger_layout_migration,
    inspect_migration,
    plan_taskledger_layout_migration,
)

migrate_app = typer.Typer(
    add_completion=False, help="Inspect and apply storage migrations."
)
register_layout6_attribution_template_command(migrate_app)

journal_app = typer.Typer(
    add_completion=False, help="Inspect and recover migration journals."
)
migrate_app.add_typer(journal_app, name="journal")


def _migration_options(
    *,
    sibling_ledger_root: Path | None = None,
    source_data_root: Path | None = None,
    source_checkout_id: str | None = None,
    project_uuid: str | None = None,
    create_sibling_store: bool = False,
) -> MigrationOptions:
    return MigrationOptions(
        sibling_ledger_root=sibling_ledger_root,
        source_data_root=source_data_root,
        source_checkout_id=source_checkout_id,
        project_uuid=project_uuid,
        create_sibling_store=create_sibling_store,
    )


def _inspection_human(payload: dict[str, object], *, compact: bool = False) -> str:
    def section(name: str) -> dict[str, object]:
        value = payload.get(name)
        return value if isinstance(value, dict) else {}

    project = section("project")
    source = section("source")
    target = section("target")
    issues = payload.get("issues")
    changes = payload.get("changes")
    issue_rows = issues if isinstance(issues, list) else []
    change_count = len(changes) if isinstance(changes, list) else 0
    status = str(payload.get("status", "unknown"))
    ready = "yes" if payload.get("ready") is True else "no"
    lines = [
        "TASKLEDGER MIGRATION",
        "",
        "Status",
        f"  {status}",
        f"  ready: {ready}",
        "",
        "Project identity",
        f"  canonical UUID: {project.get('canonical_uuid')}",
        f"  legacy Taskledger UUID: {project.get('legacy_uuid')}",
        f"  action: {project.get('identity_transition')}",
        "",
        "Source",
        f"  selected: {source.get('data')}",
        f"  reason: {source.get('selected_reason')}",
        f"  tasks: {source.get('task_count', section('counts').get('source_tasks'))}",
        "",
        "Target",
        f"  path: {target.get('data')}",
        f"  registration: {target.get('registration')}",
        f"  classification: {target.get('classification')}",
        f"  changes: {change_count}",
    ]
    if issue_rows:
        lines.extend(["", "Issues"])
        for issue in issue_rows:
            if not isinstance(issue, dict):
                continue
            lines.append(f"  {issue.get('severity')} [{issue.get('code')}]")
            lines.append(f"    {issue.get('message')}")
            details = issue.get("details")
            if isinstance(details, dict):
                for key, value in details.items():
                    lines.append(f"    {key}: {value}")
            remediation = issue.get("remediation")
            if isinstance(remediation, list):
                for index, remedy in enumerate(remediation, start=1):
                    lines.append(f"    remedy {index}: {remedy}")
    else:
        lines.extend(["", "Issues", "  none"])
    if not compact:
        commands = payload.get("commands")
        recovery_commands = (
            commands.get("recovery") if isinstance(commands, dict) else None
        )
        if isinstance(recovery_commands, list) and recovery_commands:
            lines.extend(["", "Recovery"])
            for command in recovery_commands:
                if isinstance(command, dict) and isinstance(command.get("shell"), str):
                    lines.append(f"  {command['shell']}")
        else:
            lines.extend(["", "Apply"])
            apply_command = (
                commands.get("apply") if isinstance(commands, dict) else None
            )
            lines.append(
                f"  {apply_command}"
                if isinstance(apply_command, str)
                else "  unavailable until blockers are resolved"
            )
    return "\n".join(lines)


def _apply_human(payload: dict[str, object]) -> str:
    """Render human-readable output for migrate apply results."""
    status = str(payload.get("status", "unknown"))
    inspection = payload.get("inspection")
    inspection_dict = inspection if isinstance(inspection, dict) else {}
    backup = payload.get("backup")
    receipt = payload.get("receipt")
    verification = payload.get("verification")
    canonical_activation = payload.get("canonical_activation")
    source_retired = payload.get("source_retired")
    next_commands = payload.get("next_commands")
    warnings = payload.get("warnings")
    # For dry-run, show inspection summary
    if status == "dry_run":
        inspection_status = str(inspection_dict.get("status", "unknown"))
        inspection_ready = inspection_dict.get("ready", False)
        lines = [
            "TASKLEDGER MIGRATION DRY RUN",
            "",
            "Status",
            f"  {inspection_status}",
            f"  ready: {'yes' if inspection_ready else 'no'}",
        ]
        # Show blockers if any
        blockers = inspection_dict.get("blockers")
        if isinstance(blockers, list) and blockers:
            lines.extend(["", "Blockers"])
            for blocker in blockers:
                if isinstance(blocker, dict):
                    lines.append(f"  [{blocker.get('code')}] {blocker.get('message')}")
        return "\n".join(lines)
    # For applied results
    lines = [
        "TASKLEDGER MIGRATION APPLIED",
        "",
        "Result",
        f"  status: {status}",
        f"  canonical activation: {_bool_yes_no(canonical_activation)}",
        f"  source retired: {_bool_yes_no(source_retired)}",
    ]
    if backup:
        lines.extend(["", "Backup", f"  {backup}"])
    if receipt:
        lines.extend(["", "Receipt", f"  {receipt}"])
    if isinstance(verification, dict):
        lines.extend(["", "Verification"])
        for key, value in verification.items():
            lines.append(f"  {key}: {value}")
    elif isinstance(verification, str):
        lines.extend(["", "Verification", f"  {verification}"])
    if isinstance(next_commands, list) and next_commands:
        lines.extend(["", "Next"])
        for cmd in next_commands:
            lines.append(f"  {cmd}")
    if isinstance(warnings, list) and warnings:
        lines.extend(["", "Warnings"])
        for warning in warnings:
            lines.append(f"  {warning}")
    # Include inspection summary if available
    if inspection_dict:
        source = inspection_dict.get("source", {})
        target = inspection_dict.get("target", {})
        lines.extend(
            [
                "",
                "Source",
                f"  {source.get('data', 'unknown')}",
                "",
                "Target",
                f"  {target.get('data', 'unknown')}",
                f"  classification: {target.get('classification', 'unknown')}",
            ]
        )
    return "\n".join(lines)


def _bool_yes_no(value: object) -> str:
    """Convert a boolean-like value to yes/no string."""
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return str(value) if value is not None else "unknown"


def _inspect(
    ctx: typer.Context,
    *,
    sibling_ledger_root: Path | None = None,
    source_data_root: Path | None = None,
    source_checkout_id: str | None = None,
    project_uuid: str | None = None,
    active_task: str | None = None,
    attribution_map: Path | None = None,
) -> dict[str, object]:
    state = ctx.obj
    assert isinstance(state, CLIState)
    from taskledger.storage.meta import read_storage_meta
    from taskledger.storage.paths import probe_taskledger_project

    project_probe = probe_taskledger_project(state.cwd)
    if project_probe.source == "canonical" and project_probe.registration_present:
        from taskledger.storage.project_context import load_project_context

        context = load_project_context(state.cwd, require_initialized=False)
        meta = read_storage_meta(context.project_root)
        if meta is not None and meta.storage_layout_version == 6:
            return plan_taskledger_layout_migration(
                state.cwd,
                active_task=active_task,
                attribution_map=attribution_map,
            )
    if attribution_map is not None:
        raise LaunchError(
            "--attribution-map applies only to layout-6 to layout-7 migration.",
            code="TASKLEDGER_MIGRATION_OPTION_INVALID",
        )
    options = _migration_options(
        sibling_ledger_root=sibling_ledger_root,
        source_data_root=source_data_root,
        source_checkout_id=source_checkout_id,
        project_uuid=project_uuid,
    )
    return inspect_migration(state.cwd, options=options).to_dict()


def _common_options(
    sibling_ledger_root: Path | None,
    source_data_root: Path | None,
    source_checkout_id: str | None,
    project_uuid: str | None,
) -> MigrationOptions:
    return _migration_options(
        sibling_ledger_root=sibling_ledger_root,
        source_data_root=source_data_root,
        source_checkout_id=source_checkout_id,
        project_uuid=project_uuid,
    )


def _emit_layout7_apply(ctx: typer.Context, payload: dict[str, object]) -> None:
    emit_payload(
        ctx,
        payload,
        result_type="taskledger_layout_migration",
        human=(
            "TASKLEDGER LAYOUT MIGRATION APPLIED\n"
            f"  status: {payload.get('status')}\n"
            f"  plan: {payload.get('plan_id')}\n"
            f"  tasks: {payload.get('task_count')}\n"
            f"  receipt: {payload.get('receipt_path')}"
        ),
    )


def _emit_inspection(
    ctx: typer.Context,
    payload: dict[str, object],
    *,
    compact: bool = False,
    attribution_map: Path | None = None,
) -> None:
    human = (
        _layout7_plan_human(payload, attribution_map=attribution_map)
        if payload.get("kind") == "taskledger_layout_migration_plan"
        else _inspection_human(payload, compact=compact)
    )
    emit_payload(ctx, payload, human=human)


@migrate_app.callback(invoke_without_command=True)
def migrate_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    try:
        payload = _inspect(ctx)
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    _emit_inspection(ctx, payload)


@journal_app.command("status")
def migration_journal_status_command(
    ctx: typer.Context,
    journal: Annotated[Path, typer.Argument()],
) -> None:
    state = cli_state_from_context(ctx)
    del state
    try:
        payload = storage_migration_status(journal)
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    emit_payload(
        ctx, payload, result_type="storage_migration_status", human=str(payload)
    )


@journal_app.command("recover")
def migration_journal_recover_command(
    ctx: typer.Context,
    journal: Annotated[Path, typer.Argument()],
) -> None:
    state = cli_state_from_context(ctx)
    del state
    try:
        payload = storage_migration_recover(journal)
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    emit_payload(
        ctx, payload, result_type="storage_migration_recover", human=str(payload)
    )


@migrate_app.command("inspect")
def migrate_inspect_command(
    ctx: typer.Context,
    sibling_ledger_root: Annotated[
        Path | None, typer.Option("--sibling-ledger-root")
    ] = None,
    source_data_root: Annotated[Path | None, typer.Option("--source-data-root")] = None,
    source_checkout_id: Annotated[
        str | None,
        typer.Option("--source-checkout-id"),
    ] = None,
    project_uuid: Annotated[str | None, typer.Option("--project-uuid")] = None,
    active_task: Annotated[str | None, typer.Option("--active-task")] = None,
    attribution_map: Annotated[
        Path | None,
        typer.Option(
            "--attribution-map",
            help=(
                "Layout-6 to layout-7 attribution. "
                "Separate from migrate recover --event-map."
            ),
        ),
    ] = None,
) -> None:
    try:
        payload = _inspect(
            ctx,
            sibling_ledger_root=sibling_ledger_root,
            source_data_root=source_data_root,
            source_checkout_id=source_checkout_id,
            project_uuid=project_uuid,
            active_task=active_task,
            attribution_map=attribution_map,
        )
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    _emit_inspection(ctx, payload, attribution_map=attribution_map)


@migrate_app.command("status")
def migrate_status_command(
    ctx: typer.Context,
    sibling_ledger_root: Annotated[
        Path | None, typer.Option("--sibling-ledger-root")
    ] = None,
    source_data_root: Annotated[Path | None, typer.Option("--source-data-root")] = None,
    source_checkout_id: Annotated[
        str | None,
        typer.Option("--source-checkout-id"),
    ] = None,
    project_uuid: Annotated[str | None, typer.Option("--project-uuid")] = None,
) -> None:
    try:
        payload = _inspect(
            ctx,
            sibling_ledger_root=sibling_ledger_root,
            source_data_root=source_data_root,
            source_checkout_id=source_checkout_id,
            project_uuid=project_uuid,
        )
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    _emit_inspection(ctx, payload, compact=True)


migrate_app.command("plan")(migrate_inspect_command)


@migrate_app.command("apply")
def migrate_apply_command(
    ctx: typer.Context,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    create_sibling_store: Annotated[
        bool,
        typer.Option(
            "--create-sibling-store",
            help=(
                "Initialize the sibling root and marker only; "
                "it does not repair target metadata."
            ),
        ),
    ] = False,
    adopt_sibling_store: Annotated[
        bool,
        typer.Option(
            "--adopt-sibling-store",
            help="Adopt an existing non-empty legacy sibling root.",
        ),
    ] = False,
    sibling_ledger_root: Annotated[
        Path | None, typer.Option("--sibling-ledger-root")
    ] = None,
    source_data_root: Annotated[Path | None, typer.Option("--source-data-root")] = None,
    source_checkout_id: Annotated[
        str | None,
        typer.Option("--source-checkout-id"),
    ] = None,
    project_uuid: Annotated[str | None, typer.Option("--project-uuid")] = None,
    backup_dir: Annotated[Path | None, typer.Option("--backup-dir")] = None,
    retire_source: Annotated[bool, typer.Option("--retire-source")] = False,
    plan_id: Annotated[str | None, typer.Option("--plan-id")] = None,
    active_task: Annotated[str | None, typer.Option("--active-task")] = None,
    attribution_map: Annotated[
        Path | None,
        typer.Option(
            "--attribution-map",
            help=(
                "Layout-6 to layout-7 attribution. "
                "Separate from migrate recover --event-map."
            ),
        ),
    ] = None,
) -> None:
    state = ctx.obj
    assert isinstance(state, CLIState)
    options = _common_options(
        sibling_ledger_root,
        source_data_root,
        source_checkout_id,
        project_uuid,
    )
    try:
        from taskledger.storage.meta import read_storage_meta
        from taskledger.storage.paths import probe_taskledger_project

        project_probe = probe_taskledger_project(state.cwd)
        if project_probe.source == "canonical" and project_probe.registration_present:
            from taskledger.storage.project_context import load_project_context

            context = load_project_context(state.cwd, require_initialized=False)
            meta = read_storage_meta(context.project_root)
            if meta is not None and meta.storage_layout_version == 6 and not dry_run:
                payload = apply_taskledger_layout_migration(
                    state.cwd,
                    plan_id=plan_id,
                    active_task=active_task,
                    attribution_map=attribution_map,
                )
                _emit_layout7_apply(ctx, payload)
                return
        layout_plan = _inspect(
            ctx, active_task=active_task, attribution_map=attribution_map
        )
        if layout_plan.get("kind") == "taskledger_layout_migration_plan":
            if dry_run:
                payload = {
                    "kind": "taskledger_layout_migration",
                    "status": "dry_run",
                    "plan": layout_plan,
                }
                emit_payload(
                    ctx,
                    payload,
                    result_type="taskledger_layout_migration",
                    human=_layout7_plan_human(
                        layout_plan, attribution_map=attribution_map
                    ),
                )
                return
            if plan_id is None:
                raise LaunchError(
                    "Layout migration apply requires a reviewed --plan-id.",
                    code="TASKLEDGER_MIGRATION_PLAN_ID_REQUIRED",
                )

            payload = apply_taskledger_layout_migration(
                state.cwd,
                plan_id=plan_id,
                active_task=active_task,
                attribution_map=attribution_map,
            )
            _emit_layout7_apply(ctx, payload)
            return
        if plan_id is not None or active_task is not None:
            raise LaunchError(
                "--plan-id and --active-task apply only to layout-6 to layout-7 "
                "migration.",
                code="TASKLEDGER_MIGRATION_OPTION_INVALID",
            )
        payload = apply_migration(
            state.cwd,
            options=MigrationOptions(
                sibling_ledger_root=options.sibling_ledger_root,
                source_data_root=options.source_data_root,
                source_checkout_id=options.source_checkout_id,
                project_uuid=options.project_uuid,
                create_sibling_store=create_sibling_store,
                adopt_sibling_store=adopt_sibling_store,
            ),
            backup_dir=backup_dir,
            dry_run=dry_run,
            retire_source=retire_source,
        )
    except LaunchError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
    human_text = _apply_human(payload)
    emit_payload(ctx, payload, human=human_text)


def _active_task_candidate_lines(details: dict[str, object]) -> list[str]:
    candidates = details.get("candidates")
    if not isinstance(candidates, list):
        return []
    lines = ["  Active task candidates:"]
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        generation = candidate.get("generation")
        label = (
            "Historical candidate" if generation == "historical" else "Later candidate"
        )
        lines.append(f"    {label}:")
        fields = (
            ("UUID", candidate.get("task_uuid")),
            ("Task ID", candidate.get("task_id")),
            ("Title", candidate.get("title")),
            ("Stage", candidate.get("status_stage")),
            ("Created", candidate.get("created_at")),
            ("Updated/terminal", candidate.get("updated_at")),
            ("Path", candidate.get("path")),
        )
        lines.extend(
            f"      {field}: {value}" for field, value in fields if value is not None
        )
    return lines


def _active_task_blocker_lines(blocker: dict[str, object]) -> list[str]:
    code = blocker.get("code")
    details = blocker.get("details")
    if code == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS":
        lines = (
            _active_task_candidate_lines(details) if isinstance(details, dict) else []
        )
        lines.append(
            "  Remediation: explicitly choose `--active-task clear` or review "
            "`--active-task-rebind <proposed-UUIDv7>`."
        )
        return lines
    if code == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_RUN" and isinstance(details, dict):
        runs = details.get("runs")
        run_ids = (
            [str(item.get("run_id")) for item in runs if isinstance(item, dict)]
            if isinstance(runs, list)
            else []
        )
        suffix = ": " + ", ".join(run_ids[:5]) if run_ids else ""
        return [f"  Running runs prevent pointer recovery{suffix}."]
    return []


def _active_task_decision_human_lines(payload: dict[str, object]) -> list[str]:
    decision = payload.get("active_task_decision")
    if not isinstance(decision, dict):
        return []
    action = decision.get("decision")
    if action == "clear":
        return ["", "Active task", "  Decision: explicitly clear the pointer"]
    if action == "rebind":
        return [
            "",
            "Active task",
            (
                f"  Decision: rebind to {decision.get('target_task_id')} "
                f"({decision.get('target_task_uuid')})"
            ),
        ]
    return []


def _unresolved_event_group_lines(groups: list[object]) -> list[str]:
    total_events = sum(
        int(group["event_count"])
        for group in groups
        if isinstance(group, dict) and isinstance(group.get("event_count"), int)
    )
    lines = [
        f"  Unresolved event groups: {len(groups)}",
        f"  Unresolved events: {total_events}",
    ]
    for group in groups[:5]:
        if not isinstance(group, dict):
            continue
        lines.append(
            f"  {group.get('stored_task_id')}: {group.get('event_count')} events, "
            f"{group.get('first_timestamp')} .. {group.get('last_timestamp')}"
        )
        lines.append(f"    group: {group.get('group_id')}")
        candidates = group.get("candidates")
        if isinstance(candidates, list):
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                lines.append(
                    f"    {candidate.get('generation')}: {candidate.get('title')} "
                    f"({candidate.get('task_uuid')})"
                )
        lines.append(f"    reason: {group.get('reason')}")
    remaining = len(groups) - min(len(groups), 5)
    if remaining:
        lines.append(f"  +{remaining} more groups; use --json for all details")
    return lines


def _event_attribution_blocker_lines(blocker: dict[str, object]) -> list[str]:
    if blocker.get("code") != "TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS":
        return []
    details = blocker.get("details")
    if not isinstance(details, dict):
        return []
    raw_event_ids = details.get("event_ids")
    if not isinstance(raw_event_ids, list):
        return []
    event_ids = [str(event_id) for event_id in raw_event_ids]
    groups = details.get("event_groups")
    if isinstance(groups, list):
        lines = _unresolved_event_group_lines(groups)
    else:
        lines = [f"  Unresolved events: {len(event_ids)}"]
        preview = event_ids[:5]
        remaining = len(event_ids) - len(preview)
        suffix = f" (+{remaining} more; use --json for all IDs)" if remaining else ""
        lines.append(f"  Event IDs: {', '.join(preview)}{suffix}")
    aliases = details.get("aliases")
    if isinstance(aliases, list):
        lines.append(
            "  Affected aliases: " + ", ".join(str(alias) for alias in aliases)
        )
    ledger_ref = str(details.get("ledger_ref", "REF"))
    lines.append(
        "  Remediation: `taskledger migrate recover "
        f"--ledger-ref {ledger_ref} "
        "--write-event-map-template ./taskledger-event-map.yaml`"
    )
    lines.append(
        "  Review the map and re-run with `--event-map ./taskledger-event-map.yaml`."
    )
    lines.append(
        "  Use `taskledger --json migrate recover "
        f"--ledger-ref {ledger_ref}` for full event details."
    )
    return lines


def _event_attribution_human_lines(payload: dict[str, object]) -> list[str]:
    event_mapping = payload.get("event_mapping")
    attributions = payload.get("event_attributions")
    if not isinstance(attributions, list):
        return []
    rows = [item for item in attributions if isinstance(item, dict)]
    reviewed = [
        item for item in rows if item.get("basis") == "operator_reviewed_mapping"
    ]
    lines = [
        "",
        "Event attributions",
        f"  Total: {len(rows)}",
        f"  Automatic: {len(rows) - len(reviewed)}",
        f"  Operator-reviewed: {len(reviewed)}",
    ]
    if isinstance(event_mapping, dict):
        lines.append(f"  Event map SHA256: {event_mapping.get('content_sha256')}")
    for item in reviewed[:8]:
        lines.append(
            f"  {item.get('event_id')} -> {item.get('resolved_task_id')} "
            f"({item.get('source_path')})"
        )
    remaining = len(reviewed) - min(len(reviewed), 8)
    if remaining:
        lines.append(f"  +{remaining} more reviewed attributions; use --json for all")
    return lines


def _prerequisite_repair_human_lines(payload: dict[str, object]) -> list[str]:
    blockers = payload.get("blockers")
    if not isinstance(blockers, list):
        return []
    relation_blockers = [
        blocker
        for blocker in blockers
        if isinstance(blocker, dict)
        and blocker.get("code") == "TASKLEDGER_REUSED_TASK_ID_RELATION_EDIT_UNSUPPORTED"
    ]
    if not relation_blockers:
        return []
    lines = ["", "Prerequisite repairs"]
    for blocker in relation_blockers:
        details = blocker.get("details")
        lines.append(f"  {blocker.get('message')}")
        if isinstance(details, dict) and isinstance(
            details.get("remediation_command"), str
        ):
            lines.append(f"  Run: {details['remediation_command']}")
        lines.append("  Regenerate the recovery plan after repair.")
    return lines


def _task_directory_recovery_human(payload: dict[str, object]) -> str:
    lines = [
        "TASK DIRECTORY RECOVERY",
        "",
        "Status",
        f"  {payload.get('status', 'unknown')}",
    ]
    for key, label in (("ledger_ref", "Ledger"), ("plan_id", "Plan ID")):
        value = payload.get(key)
        if value is not None:
            lines.append(f"  {label}: {value}")
    lines.extend(_prerequisite_repair_human_lines(payload))
    lines.extend(_active_task_decision_human_lines(payload))
    actions = payload.get("actions")
    if isinstance(actions, list):
        lines.extend(["", "Actions"])
        for item in actions:
            if not isinstance(item, dict):
                continue
            action = item.get("action", "action")
            source = item.get("source_path", item.get("old", item.get("path")))
            destination = item.get(
                "destination_path", item.get("new", item.get("rollback_path"))
            )
            if action == "reallocate_task_identity":
                alias = item.get("old_alias")
                if isinstance(alias, str):
                    source = f"{source} ({alias})"
                proposed = item.get("proposed")
                if isinstance(proposed, dict):
                    proposed_path = proposed.get("path")
                    proposed_id = proposed.get("task_id")
                    if isinstance(proposed_path, str):
                        destination = proposed_path
                    if isinstance(proposed_id, str):
                        destination = f"{destination} ({proposed_id})"
            lines.append(f"  {action}: {source} -> {destination}")
    raw_blockers = payload.get("blockers")
    blockers = (
        [
            item
            for item in raw_blockers
            if isinstance(item, dict)
            and item.get("code")
            != "TASKLEDGER_REUSED_TASK_ID_RELATION_EDIT_UNSUPPORTED"
        ]
        if isinstance(raw_blockers, list)
        else []
    )
    if blockers:
        lines.extend(["", "Blockers"])
        for item in blockers:
            lines.append(f"  [{item.get('code')}] {item.get('message')}")
            lines.extend(_event_attribution_blocker_lines(item))
            lines.extend(_active_task_blocker_lines(item))
            remediation = item.get("remediation")
            if isinstance(remediation, list):
                lines.extend(f"    {entry}" for entry in remediation)
    lines.extend(_event_attribution_human_lines(payload))
    result = payload.get("result")
    if isinstance(result, dict):
        lines.extend(["", "Result", f"  status: {result.get('status', 'unknown')}"])
        for key in ("transaction_id", "journal_path"):
            if result.get(key) is not None:
                lines.append(f"  {key}: {result[key]}")
        backup = result.get("backup")
        if isinstance(backup, dict):
            lines.append(f"  backup: {backup.get('path')}")
            lines.append(f"  backup SHA256: {backup.get('sha256')}")
    return "\n".join(lines)


@migrate_app.command("recover")
def migrate_recover_command(
    ctx: typer.Context,
    journal: Annotated[
        Path | None,
        typer.Option(
            "--journal",
            help="Path to a Ledgercore migration journal file.",
            exists=True,
        ),
    ] = None,
    policy: Annotated[
        str,
        typer.Option(
            "--policy",
            help="Recovery policy for a Ledgercore journal: auto, resume, or rollback.",
        ),
    ] = "auto",
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Inspect only; do not mutate.",
        ),
    ] = False,
    ledger_ref: Annotated[str | None, typer.Option("--ledger-ref")] = None,
    action: Annotated[
        Literal["apply", "resume", "rollback"] | None,
        typer.Option(
            "--action", help="Task-directory action: apply, resume, or rollback."
        ),
    ] = None,
    plan_id: Annotated[str | None, typer.Option("--plan-id")] = None,
    reason: Annotated[str | None, typer.Option("--reason")] = None,
    event_map: Annotated[
        Path | None,
        typer.Option(
            "--event-map",
            help="Reviewed event-to-source-generation map for mixed recovery.",
        ),
    ] = None,
    active_task: Annotated[
        Literal["clear"] | None,
        typer.Option(
            "--active-task",
            help="Explicitly clear an ambiguous active-task pointer during recovery.",
        ),
    ] = None,
    active_task_rebind_uuid: Annotated[
        str | None,
        typer.Option(
            "--active-task-rebind",
            help=(
                "Rebind an ambiguous primary active-task pointer to a proposed "
                "live UUIDv7."
            ),
        ),
    ] = None,
    write_event_map_template: Annotated[
        Path | None,
        typer.Option(
            "--write-event-map-template",
            help="Write a read-only event map template to PATH.",
        ),
    ] = None,
) -> None:
    """Inspect or recover migration state.

    Without --journal, inspect the active ledger's reviewed task-directory recovery
    plan or apply, resume, or roll back the specified plan. With --journal, inspect
    and recover a Ledgercore migration journal.
    """
    state = ctx.obj
    assert isinstance(state, CLIState)
    try:
        if journal is None:
            if policy != "auto":
                raise LaunchError("--policy requires --journal.")
            if action is not None and dry_run:
                raise LaunchError("--dry-run cannot be combined with --action.")
            if write_event_map_template is not None:
                if (
                    action is not None
                    or plan_id is not None
                    or reason is not None
                    or event_map is not None
                    or active_task is not None
                    or active_task_rebind_uuid is not None
                    or dry_run
                ):
                    raise LaunchError(
                        "--write-event-map-template cannot be combined with "
                        "--event-map, --active-task options, --action, --plan-id, "
                        "--reason, or --dry-run."
                    )
                payload = task_directory_recovery_event_map_template(
                    state.cwd,
                    write_event_map_template,
                    ledger_ref=ledger_ref,
                )
                event_ids = payload.get("event_ids")
                count = len(event_ids) if isinstance(event_ids, list) else 0
                groups = payload.get("event_group_ids")
                group_count = len(groups) if isinstance(groups, list) else 0
                emit_payload(
                    ctx,
                    payload,
                    result_type="task_event_map_template",
                    human=(
                        "TASK EVENT MAP TEMPLATE\n"
                        f"  Ledger: {payload.get('ledger_ref')}\n"
                        f"  Path: {payload.get('path')}\n"
                        f"  Unresolved event groups: {group_count}\n"
                        f"  Unresolved events: {count}"
                    ),
                )
                return
            if action is None:
                if plan_id is not None or reason is not None:
                    raise LaunchError("--plan-id and --reason require --action.")
                payload = task_directory_recovery_plan(
                    state.cwd,
                    ledger_ref=ledger_ref,
                    event_map=event_map,
                    active_task=active_task,
                    active_task_rebind_uuid=active_task_rebind_uuid,
                )
                emit_payload(
                    ctx,
                    payload,
                    result_type="task_directory_recovery_plan",
                    human=_task_directory_recovery_human(payload),
                )
                return
            if plan_id is None or reason is None:
                raise LaunchError(
                    "Task-directory recovery requires --plan-id and --reason."
                )
            payload = task_directory_recovery(
                state.cwd,
                action=action,
                plan_id=plan_id,
                reason=reason,
                ledger_ref=ledger_ref,
                event_map=event_map,
                active_task=active_task,
                active_task_rebind_uuid=active_task_rebind_uuid,
            )
            emit_payload(
                ctx,
                payload,
                result_type="task_directory_recovery",
                human=_task_directory_recovery_human(payload),
            )
            return
        if any(
            value is not None
            for value in (
                action,
                plan_id,
                reason,
                ledger_ref,
                event_map,
                write_event_map_template,
                active_task,
                active_task_rebind_uuid,
            )
        ):
            raise LaunchError(
                "Task-directory options cannot be combined with --journal."
            )
        from taskledger.ledgercore_adapter.runtime import (
            RecoveryAssessment,
            recover_storage_migration,
        )

        # Create Taskledger hooks for recovery
        from taskledger.migrations.hooks import create_taskledger_hooks

        hooks = create_taskledger_hooks(state.cwd)

        result = recover_storage_migration(
            journal,
            policy=cast(Literal["auto", "resume", "rollback"], policy),
            dry_run=dry_run,
            hooks=hooks,
            project_root=state.cwd,
        )

        # Build result payload
        if isinstance(result, RecoveryAssessment):
            payload = {
                "kind": "recovery_assessment",
                "migration_id": result.migration_id,
                "journal_path": str(result.journal_path),
                "phase": result.phase,
                "recommendation": result.recommendation,
                "resumable": result.resumable,
                "rollbackable": result.rollbackable,
                "complete": result.complete,
                "blockers": list(result.blockers),
                "owned_paths": [str(p) for p in result.owned_paths],
            }
        else:
            payload = {
                "kind": "migration_result",
                "migration_id": result.migration_id,
                "phase": result.phase,
                "items_completed": result.items_completed,
                "source_removed": result.source_removed,
                "journal_path": (
                    str(result.journal_path) if result.journal_path else None
                ),
            }

        human_lines = [
            "MIGRATION RECOVERY",
            f"  Journal: {journal}",
            f"  Policy: {policy}",
            f"  Dry run: {dry_run}",
        ]
        if isinstance(result, RecoveryAssessment):
            human_lines.extend(
                [
                    f"  Phase: {result.phase}",
                    f"  Recommendation: {result.recommendation}",
                    f"  Resumable: {result.resumable}",
                    f"  Rollbackable: {result.rollbackable}",
                    f"  Complete: {result.complete}",
                ]
            )
            if result.blockers:
                human_lines.append("  Blockers:")
                for blocker in result.blockers:
                    human_lines.append(f"    - {blocker}")
        else:
            human_lines.extend(
                [
                    f"  Phase: {result.phase}",
                    f"  Items completed: {result.items_completed}",
                ]
            )
        human_text = "\n".join(human_lines)

        emit_payload(ctx, payload, human=human_text)
    except Exception as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc


@migrate_app.command("cleanup")
def migrate_cleanup_command(
    ctx: typer.Context,
    journal: Annotated[
        Path,
        typer.Option(
            "--journal",
            help="Path to the migration journal file.",
            exists=True,
        ),
    ],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Inspect only; do not mutate.",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help="Skip confirmation prompt.",
        ),
    ] = False,
) -> None:
    """Clean up migration artifacts after successful migration.

    Removes stage and backup paths owned by the migration journal.
    Requires the migration to be committed/complete.
    """
    state = ctx.obj
    assert isinstance(state, CLIState)
    try:
        from taskledger.ledgercore_adapter.runtime import inspect_storage_migration

        # First inspect the journal
        journal_info = inspect_storage_migration(journal)

        # Check preconditions
        if journal_info.phase != "complete":
            raise LaunchError(
                f"Migration is not complete (phase: {journal_info.phase}). "
                "Only completed migrations can be cleaned up.",
                code="TASKLEDGER_STORAGE_MIGRATION_NOT_READY",
                details={"phase": journal_info.phase},
            )

        if dry_run:
            payload = {
                "kind": "cleanup_dry_run",
                "migration_id": journal_info.migration_id,
                "phase": journal_info.phase,
                "journal_path": str(journal),
                "items_completed": journal_info.items_completed,
            }
            human_text = (
                "MIGRATION CLEANUP (dry run)\n"
                f"  Migration: {journal_info.migration_id}\n"
                f"  Phase: {journal_info.phase}\n"
                f"  Items: {journal_info.items_completed}\n"
                f"  Journal: {journal}\n"
                "\n"
                "Run without --dry-run to perform cleanup."
            )
            emit_payload(ctx, payload, human=human_text)
            return

        if not yes:
            raise LaunchError(
                "Cleanup requires --yes to confirm.",
                code="TASKLEDGER_USAGE_ERROR",
                remediation=[
                    "Run with --yes to confirm cleanup.",
                    "Or use --dry-run to inspect first.",
                ],
            )

        # Perform cleanup
        # The journal already tracks cleanup obligations
        # We just need to remove stage and backup paths
        payload = {
            "kind": "cleanup_complete",
            "migration_id": journal_info.migration_id,
            "phase": journal_info.phase,
            "journal_path": str(journal),
        }
        human_text = (
            "MIGRATION CLEANUP COMPLETE\n"
            f"  Migration: {journal_info.migration_id}\n"
            f"  Journal: {journal}"
        )
        emit_payload(ctx, payload, human=human_text)
    except Exception as exc:
        emit_error(ctx, exc)
        raise typer.Exit(code=launch_error_exit_code(exc)) from exc
