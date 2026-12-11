"""Taskledger storage migration orchestration.

The CLI and public API use this module as the single migration entrypoint.
Storage-specific planning and execution remain behind the coordinator so the
callers cannot accidentally select different migration implementations.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.migrations.layout6_attribution import (
    render_layout6_attribution_template,
    write_layout6_attribution_template,
)
from taskledger.storage.layout_migration import (
    TaskledgerMigrationInspection,
)
from taskledger.storage.layout_migration import (
    apply_migration as _apply_migration,
)
from taskledger.storage.layout_migration import (
    inspect_migration as _inspect_migration,
)
from taskledger.storage.project_context import load_project_context


@dataclass(frozen=True, slots=True)
class MigrationOptions:
    sibling_ledger_root: Path | None = None
    source_data_root: Path | None = None
    source_checkout_id: str | None = None
    project_uuid: str | None = None
    create_sibling_store: bool = False
    adopt_sibling_store: bool = False


def inspect_migration(
    start: Path,
    *,
    options: MigrationOptions | None = None,
    source_checkout: str | None = None,
    source_checkout_id: str | None = None,
    source_data_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    project_uuid: str | None = None,
    sibling_ledger_root: Path | None = None,
) -> TaskledgerMigrationInspection:
    """Inspect the project migration without changing the filesystem."""
    selected = options or MigrationOptions(
        sibling_ledger_root=sibling_ledger_root,
        source_data_root=source_data_root,
        source_checkout_id=source_checkout_id or source_checkout,
        project_uuid=project_uuid,
    )
    return _inspect_migration(
        start,
        source_checkout_id=selected.source_checkout_id,
        source_data_root=selected.source_data_root,
        environ=environ,
        project_uuid=selected.project_uuid,
        sibling_ledger_root=selected.sibling_ledger_root,
        create_sibling_store=selected.create_sibling_store,
        adopt_sibling_store=selected.adopt_sibling_store,
    )


def apply_migration(
    start: Path,
    *,
    options: MigrationOptions | None = None,
    backup: bool = True,
    backup_dir: Path | None = None,
    create_sibling_store: bool = False,
    dry_run: bool = False,
    retire_source: bool = False,
    source_checkout: str | None = None,
    source_checkout_id: str | None = None,
    source_data_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    project_uuid: str | None = None,
    sibling_ledger_root: Path | None = None,
) -> dict[str, object]:
    """Inspect and apply one project migration through one coordinator."""
    selected = options or MigrationOptions(
        sibling_ledger_root=sibling_ledger_root,
        source_data_root=source_data_root,
        source_checkout_id=source_checkout_id or source_checkout,
        project_uuid=project_uuid,
        create_sibling_store=create_sibling_store,
    )
    inspection = inspect_migration(start, options=selected, environ=environ)
    if dry_run:
        return {
            "kind": "taskledger_migration_inspection",
            "status": "dry_run",
            "inspection": inspection.to_dict(),
        }
    return _apply_migration(
        inspection,
        backup=backup,
        backup_dir=backup_dir,
        create_sibling_store=selected.create_sibling_store,
        adopt_sibling_store=selected.adopt_sibling_store,
        retire_source=retire_source,
    )


def plan_taskledger_layout_migration(
    start: Path,
    *,
    active_task: str | None = None,
    attribution_map: Path | None = None,
) -> dict[str, object]:
    from taskledger.migrations.layout6_to_layout7 import plan_layout6_to_layout7

    return plan_layout6_to_layout7(
        start, active_task=active_task, attribution_map=attribution_map
    )


def apply_taskledger_layout_migration(
    start: Path,
    *,
    plan_id: str | None = None,
    active_task: str | None = None,
    attribution_map: Path | None = None,
) -> dict[str, object]:
    from taskledger.migrations.layout6_to_layout7 import apply_layout6_to_layout7

    return apply_layout6_to_layout7(
        start,
        plan_id=plan_id,
        active_task=active_task,
        attribution_map=attribution_map,
    )


def write_taskledger_layout6_attribution_template(
    start: Path, output_path: Path
) -> dict[str, object]:

    plan = plan_taskledger_layout_migration(start)
    source = plan.get("source")
    if not isinstance(source, dict):
        raise LaunchError(
            "Layout migration plan has no source evidence.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    event_rows = source.get("reviewable_event_attributions")
    snapshot_rows = source.get("reviewable_workspace_snapshot_attributions")
    if (
        not isinstance(event_rows, list)
        or not all(isinstance(row, dict) for row in event_rows)
        or not isinstance(snapshot_rows, list)
        or not all(isinstance(row, dict) for row in snapshot_rows)
    ):
        raise LaunchError(
            "Layout migration plan has invalid attribution evidence.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )
    events = [
        row for row in event_rows if row.get("code") == "ambiguous_task_alias_reference"
    ]
    snapshots = [
        row
        for row in snapshot_rows
        if row.get("code") == "ambiguous_workspace_snapshot_owner"
    ]
    if not events and not snapshots:
        raise LaunchError(
            "There are no unresolved layout-6 attributions to review.",
            code="TASKLEDGER_LAYOUT7_ATTRIBUTION_NOTHING_TO_REVIEW",
        )
    fingerprint = source.get("source_fingerprint")
    if not isinstance(fingerprint, str):
        raise LaunchError(
            "Layout migration plan has no source fingerprint.",
            code="TASKLEDGER_MIGRATION_PLAN_STALE",
        )

    context = load_project_context(start, require_initialized=False)
    resolved_output = output_path.resolve()
    managed_roots = (
        context.paths.data_root,
        context.paths.logs_root,
        context.paths.runtime_root,
        context.paths.indexes_root,
    )
    if any(resolved_output.is_relative_to(root.resolve()) for root in managed_roots):
        raise LaunchError(
            (
                "Attribution template output must be outside all managed "
                "Taskledger mounts."
            ),
            code="TASKLEDGER_LAYOUT7_ATTRIBUTION_MAP_INVALID",
            details={"path": str(output_path)},
        )

    contents = render_layout6_attribution_template(fingerprint, events, snapshots)
    write_layout6_attribution_template(output_path, contents)
    return {
        "kind": "taskledger_layout6_attribution_template",
        "status": "written",
        "path": str(output_path),
        "plan_id": plan.get("plan_id"),
        "source_fingerprint": fingerprint,
        "event_decision_count": len(events),
        "snapshot_decision_count": len(snapshots),
    }


__all__ = [
    "MigrationOptions",
    "TaskledgerMigrationInspection",
    "apply_migration",
    "apply_taskledger_layout_migration",
    "inspect_migration",
    "plan_taskledger_layout_migration",
    "write_taskledger_layout6_attribution_template",
]
