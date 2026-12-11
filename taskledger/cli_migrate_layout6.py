"""CLI support for project-wide layout-6 to layout-7 migration."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from taskledger.cli_common import (
    cli_state_from_context,
    emit_error,
    emit_payload,
    launch_error_exit_code,
)
from taskledger.errors import LaunchError
from taskledger.services.storage_migration import (
    write_taskledger_layout6_attribution_template,
)


def layout7_plan_human(
    payload: dict[str, object], *, attribution_map: Path | None = None
) -> str:
    source = payload.get("source")
    source = source if isinstance(source, dict) else {}
    target = payload.get("target")
    target = target if isinstance(target, dict) else {}
    blockers = payload.get("blockers")
    blockers = blockers if isinstance(blockers, list) else []
    refs = source.get("ledger_refs")
    ref_text = ", ".join(str(item) for item in refs) if isinstance(refs, list) else "?"
    locks = source.get("locks")
    locks = locks if isinstance(locks, dict) else {}
    lines = [
        "TASKLEDGER LAYOUT MIGRATION PLAN",
        "",
        f"Status: {'blocked' if blockers else 'ready'}",
        f"Plan ID: {payload.get('plan_id')}",
        f"Layout: {source.get('layout_version')} -> {target.get('layout_version')}",
        f"Selected source: {source.get('selected_ledger_ref')}",
        f"Source namespaces: {ref_text}",
        f"Task UUIDs: {source.get('task_uuid_count')}",
        f"Tombstones/reservations: {source.get('tombstone_reserved_count')}",
        f"Active locks: {locks.get('active_count', '?')}",
        f"Malformed locks: {locks.get('malformed_count', '?')}",
    ]
    if blockers:
        lines.extend(["", "Blockers"])
        for blocker in blockers:
            if isinstance(blocker, dict):
                lines.append(f"  [{blocker.get('code')}] {blocker}")
        remediation = source.get("attribution_remediation")
        if isinstance(remediation, dict):
            event_count = remediation.get("event_count", 0)
            snapshot_count = remediation.get("workspace_snapshot_count", 0)
            lines.extend(
                [
                    "",
                    (
                        "Reviewable historical attribution is required for "
                        f"{event_count} events and "
                        f"{snapshot_count} workspace snapshots."
                    ),
                ]
            )
            if attribution_map is None:
                template_path = "./taskledger-layout7-attribution.yaml"
                lines.append(
                    "Generate a template: taskledger migrate attribution-template "
                    f"{template_path}"
                )
                lines.append(
                    "Review it and re-run: taskledger migrate plan --attribution-map "
                    f"{template_path}"
                )
            else:
                lines.append(
                    "Complete the remaining decisions in "
                    f"{attribution_map} and re-run migrate plan with --attribution-map."
                )
    else:
        apply_command = f"taskledger migrate apply --plan-id {payload.get('plan_id')}"
        if attribution_map is not None:
            apply_command += f" --attribution-map {attribution_map}"
        lines.extend(["", f"Apply: {apply_command}"])
    return "\n".join(lines).rstrip()


def register_layout6_attribution_template_command(migrate_app: typer.Typer) -> None:
    @migrate_app.command("attribution-template")
    def migrate_layout6_attribution_template_command(
        ctx: typer.Context,
        output_path: Annotated[
            Path, typer.Argument(help="Output path outside managed Taskledger mounts.")
        ],
    ) -> None:
        state = cli_state_from_context(ctx)
        try:
            payload = write_taskledger_layout6_attribution_template(
                state.cwd, output_path
            )
        except LaunchError as exc:
            emit_error(ctx, exc)
            raise typer.Exit(code=launch_error_exit_code(exc)) from exc
        human = (
            "TASKLEDGER LAYOUT-6 ATTRIBUTION TEMPLATE WRITTEN\n"
            f"  path: {payload.get('path')}\n"
            f"  plan: {payload.get('plan_id')}\n"
            f"  source fingerprint: {payload.get('source_fingerprint')}\n"
            f"  events: {payload.get('event_decision_count')}\n"
            f"  snapshots: {payload.get('snapshot_decision_count')}\n"
            "Review the decisions, then run migrate plan "
            "--attribution-map with this file."
        )
        emit_payload(
            ctx,
            payload,
            result_type="taskledger_layout6_attribution_template",
            human=human,
        )
