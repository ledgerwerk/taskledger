"""Migration framework for taskledger storage layout and record schema changes."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from shlex import quote
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths
    from taskledger.storage.project_context import TaskledgerProjectContext

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError
from taskledger.storage.ledger_config import load_ledger_config
from taskledger.storage.meta import StorageMeta
from taskledger.storage.task_layout import (
    TaskDirectoryLayoutInspection,
    inspect_task_directory_layout,
)

Record = dict[str, Any]
LAST_AUTOMATIC_LAYOUT_VERSION = 6
MigrationFunc = Callable[[Path], None]
RecordMigrationFunc = Callable[[Record], Record]


@dataclass(frozen=True)
class LayoutMigration:
    """One versioned filesystem-layout migration step.

    Effects:
    pure
    """

    from_version: int
    to_version: int
    name: str
    apply: MigrationFunc


@dataclass(frozen=True)
class RecordMigration:
    """One versioned migration for a persisted record schema.

    Effects:
    pure
    """

    object_type: str
    from_schema_version: int
    to_schema_version: int
    name: str
    apply: RecordMigrationFunc


@dataclass(frozen=True)
class MigrationNeeded:
    """Record whose persisted schema needs a migration.

    Effects:
    pure
    """

    path: Path
    object_type: str
    current_version: int
    target_version: int


@dataclass(frozen=True)
class MigrationScanIssue:
    """Malformed durable record found during a migration scan.

    Effects:
    pure
    """

    path: Path
    object_type: str
    message: str


@dataclass(frozen=True, slots=True)
class StorageLayoutReconciliation:
    """Before-and-after evidence for storage layout reconciliation.

    Effects:
    pure
    """

    changed: bool
    declared_version_before: int | None
    declared_version_after: int | None
    applied: tuple[str, ...]
    repaired_drift: bool
    inspection_before: TaskDirectoryLayoutInspection
    inspection_after: TaskDirectoryLayoutInspection

    def to_dict(self) -> dict[str, object]:
        """Serialize reconciliation state and both layout inspections.

        Effects:
        filesystem-read
        """
        return {
            "changed": self.changed,
            "declared_version_before": self.declared_version_before,
            "declared_version_after": self.declared_version_after,
            "applied": list(self.applied),
            "repaired_drift": self.repaired_drift,
            "inspection_before": self.inspection_before.to_dict(),
            "inspection_after": self.inspection_after.to_dict(),
        }


LAYOUT_MIGRATIONS: tuple[LayoutMigration, ...] = (
    LayoutMigration(
        from_version=2,
        to_version=3,
        name="branch-scoped-ledgers",
        apply=lambda workspace_root: _migrate_unscoped_state_to_branch_scoped_ledgers(
            workspace_root
        ),
    ),
    LayoutMigration(
        from_version=3,
        to_version=4,
        name="canonical-storage-metadata",
        apply=lambda workspace_root: _migrate_v3_storage_metadata(workspace_root),
    ),
    LayoutMigration(
        from_version=4,
        to_version=5,
        name="canonical-storage-topology",
        apply=lambda workspace_root: None,
    ),
    LayoutMigration(
        from_version=5,
        to_version=6,
        name="uuidv7-task-directories",
        apply=lambda workspace_root: _migrate_v5_task_directories_to_uuidv7(
            workspace_root
        ),
    ),
    LayoutMigration(
        from_version=6,
        to_version=7,
        name="project-scoped-taskledger",
        apply=lambda workspace_root: _require_layout7_migration_handoff(workspace_root),
    ),
)


def layout7_migration_handoff(workspace_root: Path) -> LaunchError:
    """Build the explicit external migration handoff error for layout 6.

    Effects:
    filesystem-read
    """
    project_root = workspace_root.resolve()
    project_arg = quote(str(project_root))
    plan_path = "/tmp/taskledger-migration.json"
    remediation = [
        f"ledgermigrate inspect --tool taskledger --project {project_arg}",
        (
            f"ledgermigrate plan --tool taskledger --project {project_arg} "
            f"--output {plan_path}"
        ),
        f"ledgermigrate apply --plan {plan_path}",
        "taskledger doctor",
    ]
    message = (
        "TASKLEDGER_MIGRATION_REQUIRED: Old storage layout 6 detected. "
        "This Taskledger version detects but does not migrate it. Install or "
        "upgrade ledgermigrate and run:\n"
        + "\n".join(f"  {command}" for command in remediation)
    )
    return LaunchError(
        message,
        code="TASKLEDGER_MIGRATION_REQUIRED",
        details={
            "project_root": str(project_root),
            "storage_layout_version": 6,
            "target_version": TASKLEDGER_STORAGE_LAYOUT_VERSION,
            "remediation": remediation,
        },
    )


def _require_layout7_migration_handoff(workspace_root: Path) -> None:
    raise layout7_migration_handoff(workspace_root)


RECORD_MIGRATIONS: tuple[RecordMigration, ...] = ()


def required_layout_migrations(current: int, target: int) -> list[LayoutMigration]:
    """Return the ordered migration path between layout versions.

    Effects:
    pure
    """
    migrations: list[LayoutMigration] = []
    version = current
    while version < target:
        match = next(
            (
                migration
                for migration in LAYOUT_MIGRATIONS
                if migration.from_version == version
            ),
            None,
        )
        if match is None:
            raise LaunchError(
                f"No migration path from storage layout {version} to {version + 1}."
            )
        migrations.append(match)
        version = match.to_version
    return migrations


def inspect_storage_layout(workspace_root: Path) -> TaskDirectoryLayoutInspection:
    """Return read-only physical layout inspection for every canonical ledger.

    Effects:
    filesystem-read
    """
    return inspect_task_directory_layout(workspace_root)


def _task_directory_recovery_context(
    workspace_root: Path, ledger_ref: str | None
) -> tuple[TaskledgerStoragePaths, int | None]:
    from taskledger.migrations.layout6_branch_layout import (
        discover_layout6_source_for_context,
        taskledger_paths_for_layout6_ref,
    )
    from taskledger.storage.meta import read_storage_meta
    from taskledger.storage.project_context import load_project_context

    context = load_project_context(workspace_root, require_initialized=False)
    selected_ref = (
        ledger_ref or discover_layout6_source_for_context(context).selected_ref
    )
    paths = taskledger_paths_for_layout6_ref(context, selected_ref)
    metadata = read_storage_meta(context.project_root)
    declared_version = metadata.storage_layout_version if metadata is not None else None
    return paths, declared_version


def plan_task_directory_recovery(
    workspace_root: Path,
    *,
    ledger_ref: str | None = None,
    event_map: Path | None = None,
    active_task: str | None = None,
    active_task_rebind_uuid: str | None = None,
) -> dict[str, object]:
    """Return the read-only recovery plan for one canonical ledger.

    Effects:
    filesystem-read
    """
    from taskledger.storage.task_layout import inspect_ledger_task_directory_layout

    paths, declared_version = _task_directory_recovery_context(
        workspace_root, ledger_ref
    )
    inspection = inspect_ledger_task_directory_layout(
        paths,
        declared_version=declared_version,
        event_map_path=event_map,
        active_task=active_task,
        active_task_rebind_uuid=active_task_rebind_uuid,
    )
    plan = inspection.recovery_plan
    if event_map is not None and (
        plan is None or plan.get("recovery_mode") != "completed_receipt_reallocation"
    ):
        raise LaunchError(
            "--event-map is supported only for completed-receipt mixed recovery.",
            code="TASKLEDGER_EVENT_MAP_INVALID",
        )
    if (active_task is not None or active_task_rebind_uuid is not None) and (
        plan is None or plan.get("recovery_mode") != "completed_receipt_reallocation"
    ):
        raise LaunchError(
            "Active-task decisions are supported only for completed-receipt "
            "mixed recovery.",
            code="TASKLEDGER_ACTIVE_TASK_DECISION_INVALID",
        )
    if plan is None:
        return {
            "kind": "task_directory_recovery_plan",
            "status": "up_to_date" if inspection.is_current else "blocked",
            "ledger_ref": paths.source_ledger_ref,
            "apply_safe": False,
            "plan_id": None,
            "actions": [],
            "blockers": list(inspection.diagnostics)
            or [
                {
                    "code": "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                    "message": message,
                }
                for message in inspection.invalid_entries
            ],
            "internal_layout": inspection.to_dict(),
        }
    return {
        "kind": "task_directory_recovery_plan",
        "status": "ready" if plan.get("apply_safe") is True else "blocked",
        **plan,
        "internal_layout": inspection.to_dict(),
    }


def write_task_directory_event_map_template(
    workspace_root: Path,
    output_path: Path,
    *,
    ledger_ref: str | None = None,
) -> dict[str, object]:
    """Render and write an event-map template outside the selected ledger.

    Effects:
    filesystem-read
    filesystem-write
    """
    from taskledger.storage.event_map import (
        render_event_map_template,
        write_event_map_template,
    )

    paths, _declared_version = _task_directory_recovery_context(
        workspace_root, ledger_ref
    )
    plan = plan_task_directory_recovery(
        workspace_root, ledger_ref=paths.source_ledger_ref
    )
    if plan.get("recovery_mode") != "completed_receipt_reallocation":
        raise LaunchError(
            "An event-map template requires completed-receipt mixed recovery.",
            code="TASKLEDGER_EVENT_MAP_INVALID",
        )
    unresolved = plan.get("unresolved_event_attributions")
    groups = plan.get("unresolved_event_groups")
    if not isinstance(groups, list) or not all(
        isinstance(item, dict) for item in groups
    ):
        raise LaunchError("Recovery plan has invalid unresolved event groups.")
    if not isinstance(unresolved, list) or not all(
        isinstance(item, dict) for item in unresolved
    ):
        raise LaunchError("Recovery plan has invalid unresolved event details.")
    ledger_root = paths.ledger_dir.resolve()
    template_path = output_path.resolve(strict=False)
    if template_path == ledger_root or ledger_root in template_path.parents:
        raise LaunchError(
            "Event-map templates must be written outside the selected ledger data."
        )
    contents = render_event_map_template(
        paths.source_ledger_ref or "project",
        [item for item in unresolved if isinstance(item, dict)],
        [item for item in groups if isinstance(item, dict)],
    )
    write_event_map_template(output_path, contents)
    return {
        "kind": "task_event_map_template",
        "ledger_ref": paths.source_ledger_ref,
        "plan_id": plan.get("plan_id"),
        "path": str(output_path),
        "event_ids": [
            str(item["event_id"])
            for item in unresolved
            if isinstance(item, dict) and item.get("event_id") is not None
        ],
        "event_group_ids": [
            str(item["group_id"])
            for item in groups
            if isinstance(item, dict) and item.get("group_id") is not None
        ],
    }


def recover_task_directory_layout(
    workspace_root: Path,
    *,
    action: str,
    plan_id: str,
    reason: str,
    ledger_ref: str | None = None,
    event_map: Path | None = None,
    active_task: str | None = None,
    active_task_rebind_uuid: str | None = None,
) -> dict[str, object]:
    """Apply, resume, or roll back one reviewed task-directory recovery plan.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    if action not in {"apply", "resume", "rollback"}:
        raise LaunchError(f"Unsupported task-directory recovery action: {action}.")
    if not reason.strip():
        raise LaunchError("Task-directory recovery requires a non-empty reason.")
    if event_map is not None and action != "apply":
        raise LaunchError(
            "--event-map may only be used while planning or applying recovery.",
            code="TASKLEDGER_EVENT_MAP_INVALID",
        )
    if (active_task is not None or active_task_rebind_uuid is not None) and (
        action != "apply"
    ):
        raise LaunchError(
            "Active-task decisions may only be used while planning or applying "
            "recovery.",
            code="TASKLEDGER_ACTIVE_TASK_DECISION_INVALID",
        )

    paths, _declared_version = _task_directory_recovery_context(
        workspace_root, ledger_ref
    )
    plan = plan_task_directory_recovery(
        workspace_root,
        ledger_ref=paths.source_ledger_ref,
        event_map=event_map,
        active_task=active_task,
        active_task_rebind_uuid=active_task_rebind_uuid,
    )
    current_plan_id = plan.get("plan_id")
    if current_plan_id != plan_id:
        raise LaunchError(
            "Task-directory recovery plan changed after review.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            details={"reviewed_plan_id": plan_id, "current_plan_id": current_plan_id},
        )
    available_actions = plan.get("available_actions")
    if isinstance(available_actions, list):
        if action not in available_actions:
            raise LaunchError(
                f"Recovery action {action} is not available for this journal.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                details={"available_actions": available_actions},
            )
    elif action != "apply":
        raise LaunchError(
            f"Recovery action {action} requires an active mixed-recovery journal."
        )
    if action == "apply" and plan.get("apply_safe") is not True:
        raise LaunchError(
            "Task-directory recovery proof is blocked.",
            code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            details={"blockers": plan.get("blockers", [])},
        )

    recovery_kind = plan.get("recovery_kind")
    if recovery_kind == "mixed_journal_synthesis":
        from taskledger.storage.mixed_layout_journal import (
            apply_mixed_layout_recovery,
            resume_mixed_layout_recovery,
            rollback_mixed_layout_recovery,
        )

        if action == "apply":
            result = apply_mixed_layout_recovery(
                paths,
                plan_id=plan_id,
                reason=reason,
                event_map_path=event_map,
                active_task=active_task,
                active_task_rebind_uuid=active_task_rebind_uuid,
            )
        else:
            recover = {
                "resume": resume_mixed_layout_recovery,
                "rollback": rollback_mixed_layout_recovery,
            }[action]
            result = recover(paths, plan_id=plan_id, reason=reason)
    elif recovery_kind == "legacy_tombstone_canonicalization" and action == "apply":
        from taskledger.storage.task_identity import canonicalize_legacy_tombstones

        conversions = canonicalize_legacy_tombstones(paths, apply=True, plan_id=plan_id)
        result = {"status": "applied", "conversions": list(conversions)}
    else:
        raise LaunchError(
            f"Recovery action {action} is not supported for {recovery_kind}."
        )
    return {
        "kind": "task_directory_recovery",
        "ledger_ref": paths.source_ledger_ref,
        "action": action,
        "plan_id": plan_id,
        "reason": reason.strip(),
        "result": result,
    }


def require_current_storage_layout(
    workspace_root: Path,
) -> TaskDirectoryLayoutInspection:
    """Require all canonical ledgers to satisfy the current physical layout.

    Effects:
    filesystem-read
    """
    inspection = inspect_storage_layout(workspace_root)
    if not inspection.current:
        code = (
            "TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE"
            if inspection.repairable
            else "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
        )
        raise LaunchError(
            "Taskledger physical storage layout is not current.",
            code=code,
            details={"internal_layout": inspection.to_dict()},
        )
    return inspection


def _write_migration_metadata(
    workspace_root: Path, meta: StorageMeta, version: int
) -> StorageMeta:
    from taskledger.storage.meta import write_storage_meta

    try:
        from taskledger._version import __version__ as tl_version
    except ImportError:
        tl_version = "unknown"
    from taskledger.timeutils import utc_now_iso

    updated = type(meta)(
        storage_layout_version=version,
        record_schema_version=meta.record_schema_version,
        created_with_taskledger=meta.created_with_taskledger,
        created_at=meta.created_at,
        last_migrated_with_taskledger=tl_version,
        last_migrated_at=utc_now_iso(),
    )
    write_storage_meta(workspace_root, updated)
    return updated


def reconcile_storage_layout_for_mutation(context: TaskledgerProjectContext) -> bool:
    """Reconcile global upgrades or the selected current-layout ledger.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    from taskledger.storage.meta import read_storage_meta

    meta = read_storage_meta(context.project_root)
    if meta is None:
        raise LaunchError(
            "Missing storage metadata; cannot reconcile Taskledger layout.",
            code="TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE",
        )
    if meta.storage_layout_version != TASKLEDGER_STORAGE_LAYOUT_VERSION:
        if meta.storage_layout_version == 6:
            raise layout7_migration_handoff(context.project_root)
        raise LaunchError(
            "TASKLEDGER_MIGRATION_REQUIRED: Storage layout migration must be reviewed "
            "and applied explicitly with `taskledger migrate plan` and "
            "`taskledger migrate apply`.",
            code="TASKLEDGER_MIGRATION_REQUIRED",
            details={
                "storage_layout_version": meta.storage_layout_version,
                "target_version": TASKLEDGER_STORAGE_LAYOUT_VERSION,
            },
        )
    from taskledger.storage.task_layout import inspect_ledger_task_directory_layout
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    paths = taskledger_paths_from_context(context)
    before = inspect_ledger_task_directory_layout(
        paths, declared_version=meta.storage_layout_version
    )
    if not before.repairable:
        raise LaunchError(
            f"Taskledger storage layout for selected ledger "
            f"{paths.source_ledger_ref!r} "
            "requires explicit recovery.",
            code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            details={
                "ledger_ref": paths.source_ledger_ref,
                "internal_layout": before.to_dict(),
            },
        )
    if before.is_current:
        return False

    if before.kind == "mixed":
        recovery_plan = before.recovery_plan
        if (
            not isinstance(recovery_plan, dict)
            or recovery_plan.get("apply_safe") is not True
        ):
            raise LaunchError(
                f"Taskledger storage layout for selected ledger "
                f"{paths.source_ledger_ref!r} "
                "requires explicit recovery.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                details={
                    "ledger_ref": paths.source_ledger_ref,
                    "internal_layout": before.to_dict(),
                },
            )
        if recovery_plan.get("recovery_mode") == "completed_receipt_reallocation":
            raise LaunchError(
                "Completed-receipt identity reallocation requires explicit reviewed "
                "recovery.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                details={
                    "ledger_ref": paths.source_ledger_ref,
                    "plan_id": recovery_plan.get("plan_id"),
                    "internal_layout": before.to_dict(),
                },
                remediation=[
                    "Run `taskledger migrate recover` and review the plan",
                    "Apply only the reviewed plan ID with an explicit reason",
                ],
            )
        plan_id = recovery_plan.get("plan_id")
        if not isinstance(plan_id, str):
            raise LaunchError(
                f"Taskledger storage layout for selected ledger "
                f"{paths.source_ledger_ref!r} "
                "has no valid recovery plan.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                details={"ledger_ref": paths.source_ledger_ref},
            )
        from taskledger.storage.mixed_layout_journal import (
            apply_mixed_layout_recovery,
        )

        apply_mixed_layout_recovery(
            paths,
            plan_id=plan_id,
            reason="Automatic selected-ledger storage layout reconciliation.",
        )
    else:
        from taskledger.storage.task_directory_migration import (
            _migrate_v5_task_directories_for_paths,
        )

        _migrate_v5_task_directories_for_paths(paths)

    after = inspect_ledger_task_directory_layout(
        paths, declared_version=meta.storage_layout_version
    )
    if not after.is_current:
        code = (
            "TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE"
            if after.repairable
            else "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
        )
        raise LaunchError(
            f"Storage layout reconciliation did not converge for selected ledger "
            f"{paths.source_ledger_ref!r}.",
            code=code,
            details={
                "ledger_ref": paths.source_ledger_ref,
                "internal_layout": after.to_dict(),
            },
        )
    _write_migration_metadata(context.project_root, meta, meta.storage_layout_version)
    return True


def reconcile_storage_layout(
    workspace_root: Path, *, dry_run: bool = False
) -> StorageLayoutReconciliation:
    """Apply safe layout migrations and repair known physical metadata drift.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    from taskledger.storage.meta import read_storage_meta

    meta = read_storage_meta(workspace_root)
    if meta is None:
        raise LaunchError(
            "Missing storage metadata; cannot reconcile Taskledger layout.",
            code="TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE",
        )
    declared_version = meta.storage_layout_version
    if declared_version > TASKLEDGER_STORAGE_LAYOUT_VERSION:
        raise LaunchError(
            f"Storage layout {declared_version} is newer than supported "
            f"{TASKLEDGER_STORAGE_LAYOUT_VERSION}.",
            code="TASKLEDGER_STORAGE_LAYOUT_OLD",
        )

    before = inspect_storage_layout(workspace_root)
    if not before.repairable:
        raise LaunchError(
            "Taskledger storage layout requires explicit recovery.",
            code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            details={"internal_layout": before.to_dict()},
        )

    if dry_run:
        if declared_version < TASKLEDGER_STORAGE_LAYOUT_VERSION:
            applied = tuple(
                migration.name
                for migration in required_layout_migrations(
                    declared_version, TASKLEDGER_STORAGE_LAYOUT_VERSION
                )
            )
        elif not before.current:
            applied = ("uuidv7-task-directories-reconcile",)
        else:
            applied = ()
        return StorageLayoutReconciliation(
            changed=False,
            declared_version_before=declared_version,
            declared_version_after=declared_version,
            applied=applied,
            repaired_drift=False,
            inspection_before=before,
            inspection_after=before,
        )

    applied_names: list[str] = []
    repaired_drift = False
    if declared_version == 6:
        _require_layout7_migration_handoff(workspace_root)
    elif declared_version < LAST_AUTOMATIC_LAYOUT_VERSION:
        applied_names.extend(apply_layout_migrations(workspace_root, declared_version))
    elif not before.current:
        from taskledger.storage.task_directory_migration import (
            migrate_v5_task_directories_to_uuidv7,
        )

        migrate_v5_task_directories_to_uuidv7(workspace_root)
        repaired_drift = True
        applied_names.append("uuidv7-task-directories-reconcile")

    after = inspect_storage_layout(workspace_root)
    if not after.current:
        code = (
            "TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE"
            if after.repairable
            else "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
        )
        raise LaunchError(
            "Storage layout reconciliation did not converge.",
            code=code,
            details={"internal_layout": after.to_dict()},
        )
    if repaired_drift:
        _write_migration_metadata(workspace_root, meta, declared_version)
    final_meta = read_storage_meta(workspace_root)
    return StorageLayoutReconciliation(
        changed=bool(applied_names),
        declared_version_before=declared_version,
        declared_version_after=(
            final_meta.storage_layout_version if final_meta is not None else None
        ),
        applied=tuple(applied_names),
        repaired_drift=repaired_drift,
        inspection_before=before,
        inspection_after=after,
    )


def scan_records_for_migration(
    workspace_root: Path,
) -> list[MigrationNeeded]:
    """List records with schemas below the current migration target.

    Effects:
    filesystem-read
    """
    needed, _issues = inspect_records_for_migration(workspace_root)
    return needed


def _migration_taskledger_paths(workspace_root: Path) -> Any:
    from taskledger.storage.paths import probe_taskledger_project

    probe = probe_taskledger_project(workspace_root)
    if probe.source == "legacy":
        from taskledger.migrations.legacy_project_context import (
            legacy_taskledger_paths,
            load_legacy_project_context,
        )

        return legacy_taskledger_paths(load_legacy_project_context(workspace_root))

    from taskledger.storage.project_context import load_project_context
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    context = load_project_context(workspace_root, require_initialized=False)
    return taskledger_paths_from_context(context)


def inspect_records_for_migration(
    workspace_root: Path,
) -> tuple[list[MigrationNeeded], list[MigrationScanIssue]]:
    """Scan durable records for pending schema migrations and malformed files.

    Returns records below the current target schema and issues encountered while
    reading Markdown and front matter.

    Effects:
    filesystem-read
    """
    paths = _migration_taskledger_paths(workspace_root)
    needed: list[MigrationNeeded] = []
    issues: list[MigrationScanIssue] = []
    if not paths.tasks_dir.exists():
        return needed, issues

    for task_dir in sorted(paths.tasks_dir.glob("task-*")):
        if not task_dir.is_dir():
            continue
        _scan_dir(task_dir / "plans", "plan", needed, issues)
        _scan_dir(task_dir / "questions", "question", needed, issues)
        _scan_dir(task_dir / "runs", "run", needed, issues)
        _scan_dir(task_dir / "changes", "change", needed, issues)
        _scan_dir(task_dir / "todos", "todo", needed, issues)
        _scan_dir(task_dir / "links", "link", needed, issues)
        _scan_dir(task_dir / "requirements", "requirement", needed, issues)
        _scan_dir(task_dir / "handoffs", "handoff", needed, issues)

        task_md = task_dir / "task.md"
        if task_md.exists():
            _scan_file(task_md, "task", needed, issues)

    return needed, issues


def apply_layout_migrations(
    workspace_root: Path,
    current_version: int,
    dry_run: bool = False,
    *,
    target_version: int = LAST_AUTOMATIC_LAYOUT_VERSION,
) -> list[str]:
    """Apply layout migrations up to the last automatic storage layout.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    from taskledger.storage.meta import read_storage_meta

    migrations = required_layout_migrations(current_version, target_version)
    applied: list[str] = []
    for migration in migrations:
        if not dry_run:
            migration.apply(workspace_root)
        applied.append(migration.name)

    if not dry_run and applied:
        meta = read_storage_meta(workspace_root)
        if meta is not None:
            if any(
                migration.name == "uuidv7-task-directories" for migration in migrations
            ):
                from taskledger.storage.paths import probe_taskledger_project

                if probe_taskledger_project(workspace_root).source == "canonical":
                    from taskledger.storage.project_context import load_project_context

                    load_project_context(workspace_root, require_initialized=False)
                    physical = inspect_storage_layout(workspace_root)
                    if not physical.current:
                        raise LaunchError(
                            "Task-directory migration completed without satisfying "
                            "the all-ledger physical layout invariant.",
                            code="TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE",
                            details={"internal_layout": physical.to_dict()},
                        )
            _write_migration_metadata(workspace_root, meta, target_version)
    return applied


def _scan_dir(
    directory: Path,
    object_type: str,
    needed: list[MigrationNeeded],
    issues: list[MigrationScanIssue],
) -> None:
    if not directory.exists():
        return
    for md_file in sorted(directory.glob("*.md")):
        _scan_file(md_file, object_type, needed, issues)


def _merge_tree_without_overwrite(source: Path, target: Path) -> None:
    """Recursively merge source into target, raising on conflicts.

    Rules:
    1. If target does not exist, move source to target.
    2. If both are directories, recursively merge children.
    3. If both are .ndjson files, append lines from source to target.
    4. If both are active-task.yaml files, keep more recent activation.
    5. If both are other files and byte-identical, delete source.
    6. If both are other files and differ, raise LaunchError.
    7. If file-vs-directory conflict, raise LaunchError.
    8. Only remove source directory if empty after merge.
    """
    if not source.exists():
        return

    if source.is_file():
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            source.replace(target)
            return
        if target.is_file():
            # Special handling for ndjson files: merge by appending
            if source.suffix == ".ndjson" and target.suffix == ".ndjson":
                _merge_ndjson_files(source, target)
                return
            # Special handling for active-task.yaml: keep more recent
            if source.name == "active-task.yaml" and target.name == "active-task.yaml":
                _merge_active_task_files(source, target)
                return
            # For other files, check if identical
            if source.read_bytes() == target.read_bytes():
                source.unlink()
                return
            raise LaunchError(
                f"Migration conflict: cannot merge {source} -> {target} (files differ)"
            )
        raise LaunchError(
            f"Migration conflict: cannot merge {source} -> {target} "
            "(target is directory)"
        )

    if target.exists() and not target.is_dir():
        raise LaunchError(
            f"Migration conflict: cannot merge {source} -> {target} (target is file)"
        )

    target.mkdir(parents=True, exist_ok=True)

    for child in sorted(source.iterdir()):
        _merge_tree_without_overwrite(child, target / child.name)

    if not any(source.iterdir()):
        source.rmdir()


def _max_numeric_task_number(tasks_dir: Path) -> int | None:
    """Find the maximum numeric task ID in format task-NNNN."""
    if not tasks_dir.exists():
        return None

    max_number: int | None = None
    for child in tasks_dir.glob("task-*"):
        if not child.is_dir():
            continue
        match = re.fullmatch(r"task-(\d+)", child.name)
        if match is None:
            continue
        number = int(match.group(1))
        max_number = number if max_number is None else max(max_number, number)
    return max_number


def _get_task_created_at(task_dir: Path) -> Any | None:
    """Extract created_at timestamp from task.md."""
    task_md = task_dir / "task.md"
    if not task_md.exists():
        return None
    try:
        from taskledger.storage.frontmatter import read_markdown_front_matter

        metadata, _ = read_markdown_front_matter(task_md)
        return metadata.get("created_at")
    except Exception:  # noqa: BLE001
        return None


def _find_task_conflicts(
    root_tasks_dir: Path, ledger_tasks_dir: Path
) -> dict[str, tuple[Path, Path]]:
    """Find task IDs that exist in both root and ledger directories.

    Returns mapping of task_id -> (root_path, ledger_path) for all conflicting tasks.
    """
    conflicts: dict[str, tuple[Path, Path]] = {}
    if not root_tasks_dir.exists() or not ledger_tasks_dir.exists():
        return conflicts

    root_ids = {d.name for d in root_tasks_dir.glob("task-*") if d.is_dir()}
    ledger_ids = {d.name for d in ledger_tasks_dir.glob("task-*") if d.is_dir()}

    for task_id in root_ids & ledger_ids:
        conflicts[task_id] = (root_tasks_dir / task_id, ledger_tasks_dir / task_id)
    return conflicts


def _merge_ndjson_files(source: Path, target: Path) -> None:
    """Merge ndjson files by appending lines from source to target.

    Preserves event order: lines from source are appended to target.
    """
    if not source.exists() or not target.exists():
        return

    if source.is_dir() or target.is_dir():
        return

    # Read lines from both files
    source_lines = source.read_text(encoding="utf-8").splitlines(keepends=True)
    target_lines = target.read_text(encoding="utf-8").splitlines(keepends=True)

    # Append source lines to target (avoiding duplicates)
    target_set = {line.rstrip() for line in target_lines}
    for line in source_lines:
        if line.rstrip() not in target_set:
            target_lines.append(line if line.endswith("\n") else line + "\n")

    # Write merged content back to target
    target.write_text("".join(target_lines), encoding="utf-8")


def _merge_active_task_files(source: Path, target: Path) -> None:
    """Merge active-task.yaml files by keeping the more recent activation.

    Compares activated_at timestamps and keeps the state with the later timestamp.
    """
    if not source.exists() or not target.exists():
        return

    if source.is_dir() or target.is_dir():
        return

    try:
        import yaml

        from taskledger.domain.models import ActiveTaskState

        # Read both YAML files as pure YAML
        source_data = yaml.safe_load(source.read_text(encoding="utf-8"))
        target_data = yaml.safe_load(target.read_text(encoding="utf-8"))

        # Parse as ActiveTaskState objects
        source_state = ActiveTaskState.from_dict(source_data)
        target_state = ActiveTaskState.from_dict(target_data)

        # Compare timestamps (ISO format strings are comparable)
        if source_state.activated_at > target_state.activated_at:
            # Source is newer, use source state and write to target
            metadata = source_state.to_dict()
            yaml_content = yaml.dump(
                metadata, default_flow_style=False, sort_keys=False
            )
            target.write_text(yaml_content, encoding="utf-8")
        # Otherwise keep target (it's newer or equal)

        source.unlink()
    except Exception as e:
        raise LaunchError(f"Failed to merge active-task.yaml files: {e}") from e


def _renumber_root_task(old_task_dir: Path, new_task_id: str) -> None:
    """Renumber a task directory and update all task_id references within it.

    Args:
        old_task_dir: Current path to the task directory
        new_task_id: New task ID (e.g., 'task-0005')
    """

    old_task_id = old_task_dir.name
    if old_task_id == new_task_id:
        return  # Already correct

    # Rename directory
    new_task_dir = old_task_dir.parent / new_task_id
    old_task_dir.rename(new_task_dir)

    from taskledger.storage.task_records import rewrite_task_refs

    rewrite_task_refs(new_task_dir, old_task_id, new_task_id)


def _renumber_ledger_task(old_task_dir: Path, new_task_id: str) -> None:
    """Renumber a ledger task (newer task gets higher ID).

    Uses same logic as root task renumbering.
    """
    _renumber_root_task(old_task_dir, new_task_id)


def _migrate_unscoped_state_to_branch_scoped_ledgers(workspace_root: Path) -> None:
    """Migrate legacy root-level task state into branch-scoped ledgers (layout v2→v3).

    This migration:
    - Detects task ID conflicts between root and ledger tasks
    - Renumbers older root tasks to next available IDs
    - Moves/merges legacy root tasks/events/intros/releases into ledger namespace
    - Moves active-task.yaml with conflict detection
    - Removes and rebuilds indexes
    - Rebuilds derived indexes after the move
    """
    from taskledger.storage.indexes import rebuild_taskledger_indexes
    from taskledger.storage.paths import load_project_locator

    locator = load_project_locator(workspace_root)
    root = locator.taskledger_dir
    config = load_ledger_config(locator.config_path)
    ledger_dir = root / "ledgers" / config.ref

    # Ensure target ledger structure exists
    for subdir in ("tasks", "events", "indexes", "intros", "releases"):
        (ledger_dir / subdir).mkdir(parents=True, exist_ok=True)

    # Handle task ID conflicts: keep older root tasks at lower IDs,
    # renumber newer ledger tasks
    root_tasks_dir = root / "tasks"
    ledger_tasks_dir = ledger_dir / "tasks"
    conflicts = _find_task_conflicts(root_tasks_dir, ledger_tasks_dir)

    if conflicts:
        # Get current max task number to determine renumbering for newer ledger tasks
        root_max = _max_numeric_task_number(root_tasks_dir) or 0
        next_available_id = root_max + 1

        # Sort conflicts by task ID number (ascending) so renumbering is predictable
        sorted_conflicts = sorted(
            conflicts.items(), key=lambda x: int(x[0].split("-")[1])
        )

        for _task_id, (root_task_path, ledger_task_path) in sorted_conflicts:
            # Compare timestamps to identify which is older
            root_created_at = _get_task_created_at(root_task_path)
            ledger_created_at = _get_task_created_at(ledger_task_path)

            # If ledger task is newer, renumber it to higher ID
            # (keep older root tasks at lower IDs)
            if (
                root_created_at is not None
                and ledger_created_at is not None
                and ledger_created_at > root_created_at
            ):
                new_task_id = f"task-{next_available_id:04d}"
                # Renumber the newer ledger task
                _renumber_ledger_task(ledger_task_path, new_task_id)
                next_available_id += 1

    # Move/merge canonical legacy directories
    for name in ("tasks", "events", "intros", "releases"):
        source = root / name
        target = ledger_dir / name
        if source.exists():
            _merge_tree_without_overwrite(source, target)

    # Move active task state
    source_active = root / "active-task.yaml"
    target_active = ledger_dir / "active-task.yaml"
    if source_active.exists():
        _merge_tree_without_overwrite(source_active, target_active)

    # Root indexes are derived cache. Remove them after canonical data is moved.
    root_indexes = root / "indexes"
    if root_indexes.exists():
        shutil.rmtree(root_indexes)

    # Rebuild target ledger indexes from canonical records
    rebuild_taskledger_indexes(_migration_taskledger_paths(workspace_root))


def _scan_file(
    path: Path,
    default_object_type: str,
    needed: list[MigrationNeeded],
    issues: list[MigrationScanIssue],
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter

    try:
        metadata, _ = read_markdown_front_matter(path)
    except Exception as exc:  # noqa: BLE001
        issues.append(
            MigrationScanIssue(
                path=path,
                object_type=default_object_type,
                message=f"Cannot parse {default_object_type} record {path}: {exc}",
            )
        )
        return
    version = metadata.get("schema_version")
    if not isinstance(version, int):
        return
    if version < 1:
        return  # Legacy/unversioned, not a migration candidate
    from taskledger.domain.states import TASKLEDGER_SCHEMA_VERSION

    if version < TASKLEDGER_SCHEMA_VERSION:
        needed.append(
            MigrationNeeded(
                path=path,
                object_type=str(metadata.get("object_type", default_object_type)),
                current_version=version,
                target_version=TASKLEDGER_SCHEMA_VERSION,
            )
        )


def _migrate_v3_storage_metadata(workspace_root: Path) -> None:
    from taskledger.storage.meta import read_storage_meta, write_storage_meta

    meta = read_storage_meta(workspace_root)
    if meta is None:
        return
    write_storage_meta(
        workspace_root,
        type(meta)(
            storage_layout_version=4,
            record_schema_version=meta.record_schema_version,
            created_with_taskledger=meta.created_with_taskledger,
            created_at=meta.created_at,
            last_migrated_with_taskledger=meta.last_migrated_with_taskledger,
            last_migrated_at=meta.last_migrated_at,
        ),
    )


def _migrate_v5_task_directories_to_uuidv7(workspace_root: Path) -> None:
    from taskledger.storage.task_directory_migration import (
        migrate_v5_task_directories_to_uuidv7,
    )

    migrate_v5_task_directories_to_uuidv7(workspace_root)
