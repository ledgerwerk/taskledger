"""Backed-up, journaled application of Taskledger storage migrations."""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from ledgercore import StorageBinding, StorageMigrationItem, StorageMigrationPlan
from ledgercore.manifest import parse_ledger_manifest_v3

from taskledger.errors import LaunchError
from taskledger.ledgercore_adapter.storage import (
    build_taskledger_manifest_with_registration,
    execute_taskledger_layout_migration,
    initialize_config_binding,
    initialize_taskledger_bindings,
    load_taskledger_ledger_layout,
)
from taskledger.storage.atomic import atomic_write_text
from taskledger.storage.layout_migration_common import (
    MigrationCopyItem,
    MigrationIssue,
    TaskledgerLayoutMigrationPlan,
    TaskledgerMigrationInspection,
    _ensure_migration_sibling_store,
    _manifest_document,
    _sha256,
    _tree_fingerprint,
)
from taskledger.storage.layout_migration_inspection import inspect_migration
from taskledger.storage.ledger_manifest import ensure_taskledger_registration
from taskledger.storage.project_context import (
    CANONICAL_LEDGER_NAME,
    DATA_MOUNT,
    load_project_context,
)
from taskledger.storage.task_layout import (
    TaskDirectoryLayoutInspection,
)
from taskledger.storage.yaml_store import write_yaml_object


def _backup(inspection: TaskledgerMigrationInspection, backup_dir: Path | None) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = (
        backup_dir
        or inspection.project_root / ".ledger" / "backups" / f"taskledger-{timestamp}"
    )
    if backup_dir is None:
        suffix = 1
        while destination.exists():
            destination = destination.with_name(
                f"{destination.name.rsplit('-', 1)[0]}-{timestamp}-{suffix}"
            )
            suffix += 1
    destination.mkdir(parents=True, exist_ok=False)
    manifest: list[dict[str, str]] = []
    copied_roots: set[Path] = set()
    for label, source in (
        ("source-data", inspection.source_data_root),
        ("source-logs", inspection.source_logs_root),
        ("target-data", inspection.target_data_root),
    ):
        if source is None or not source.exists() or source in copied_roots:
            continue
        copied_roots.add(source)
        target = destination / label
        shutil.copytree(source, target, dirs_exist_ok=True)
        for path in source.rglob("*"):
            if path.is_file():
                manifest.append({"source": str(path), "sha256": _sha256(path)})
    for source in (
        inspection.project_root / ".ledger" / "ledger.toml",
        inspection.project_root / ".ledger" / "ledger.local.toml",
    ):
        if source.exists():
            shutil.copy2(source, destination / source.name)
            manifest.append({"source": str(source), "sha256": _sha256(source)})
    (destination / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return destination


def _write_tombstones(target: Path, task_ids: tuple[str, ...]) -> None:
    if not task_ids:
        return
    tombstones = target / "ledgers" / "main" / "tombstones"
    tombstones.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(timezone.utc).isoformat()
    for task_id in task_ids:
        path = tombstones / f"{task_id}.toml"
        if path.exists():
            continue
        path.write_text(
            "schema_version = 1\n"
            'object_type = "task_id_tombstone"\n'
            f'id = "{task_id}"\n'
            'reason = "preserved-from-legacy-next-task-counter"\n'
            f'created_at = "{created_at}"\n',
            encoding="utf-8",
        )


def _write_target_state(target: Path, ref: str = "main") -> None:
    atomic_write_text(
        target / "state.toml",
        "schema_version = 2\n"
        f'ledger_ref = "{ref}"\n'
        'ledger_parent_ref = ""\n'
        'ledger_branch_guard = "off"\n',
    )


def _activate_manifest(
    root: Path,
    project_uuid: str,
    current_registration: Mapping[str, object] | None,
) -> None:
    if current_registration is not None:
        from taskledger.storage.ledger_manifest import upgrade_taskledger_registration

        upgrade_taskledger_registration(root, expected_project_uuid=project_uuid)
    else:
        ensure_taskledger_registration(
            root, project_uuid=project_uuid, project_name=root.name
        )


def _ledgercore_migration_plan(
    inspection: TaskledgerMigrationInspection,
) -> StorageMigrationPlan:
    if inspection.project_uuid is None or inspection.source_data_root is None:
        raise LaunchError(
            "Ledgercore migration requires a project UUID and data source."
        )
    existing_manifest = None
    manifest_path = inspection.project_root / ".ledger" / "ledger.toml"
    if manifest_path.is_file():
        document = _manifest_document(manifest_path)
        if document.get("schema_version") == 3:
            existing_manifest = parse_ledger_manifest_v3(document)
    target_manifest = build_taskledger_manifest_with_registration(
        existing_manifest,
        project_uuid=inspection.project_uuid,
        project_name=inspection.project_root.name,
        data_storage="external",
        external_root="../ledger",
    )
    source_binding = StorageBinding(
        1,
        3,
        inspection.project_uuid,
        None,
        CANONICAL_LEDGER_NAME,
        DATA_MOUNT,
        "project",
    )
    destination_binding = StorageBinding(
        1,
        3,
        inspection.project_uuid,
        None,
        CANONICAL_LEDGER_NAME,
        DATA_MOUNT,
        "external",
    )
    strategy: Literal["copy", "noop"] = (
        "noop" if inspection.target_classification == "IDENTICAL_SOURCE" else "copy"
    )
    item = StorageMigrationItem(
        "mount",
        CANONICAL_LEDGER_NAME,
        DATA_MOUNT,
        inspection.source_data_root,
        inspection.target_data_root,
        source_binding,
        destination_binding,
        strategy,
    )
    return StorageMigrationPlan(
        uuid.uuid4().hex,
        inspection.project_uuid,
        (item,),
        target_manifest,
        ("indexes are rebuilt by Taskledger after data migration",),
    )


def _write_internal_layout_reconciliation_receipt(
    target_data_root: Path,
    reconciliation: Mapping[str, object],
    internal_layout: TaskDirectoryLayoutInspection,
) -> Path | None:
    if not reconciliation.get("changed"):
        return None
    migrations_dir = target_data_root / "migrations"
    migrations_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    receipt = migrations_dir / f"{stamp}-task-directory-layout-reconciliation.json"
    atomic_write_text(
        receipt,
        json.dumps(
            {
                "schema_version": 1,
                "object_type": "task_directory_layout_reconciliation",
                "reconciliation": dict(reconciliation),
                "internal_layout": internal_layout.to_dict(),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
    )
    return receipt


def _apply_migration_phases(
    inspection: TaskledgerMigrationInspection,
    *,
    backup: bool = True,
    backup_dir: Path | None = None,
    create_sibling_store: bool = False,
    adopt_sibling_store: bool = False,
    retire_source: bool = False,
) -> dict[str, object]:
    if not inspection.ready:
        raise LaunchError(
            "Migration inspection is not ready to apply. Resolve all blockers first.",
            code="TASKLEDGER_STORAGE_MIGRATION_NOT_READY",
            details={"blockers": list(inspection.blockers)},
        )
    if inspection.project_uuid is None:
        raise LaunchError(
            "Migration requires a stable project UUID. "
            "Run `taskledger repair project-identity --apply` first.",
            code="TASKLEDGER_STORAGE_MIGRATION_NO_PROJECT_UUID",
        )
    initial_source_fingerprint = _tree_fingerprint(inspection.source_data_root)
    initial_target_fingerprint = _tree_fingerprint(inspection.target_data_root)
    if create_sibling_store or adopt_sibling_store:
        _ensure_migration_sibling_store(
            inspection.sibling_root,
            create=create_sibling_store,
            adopt=adopt_sibling_store,
        )
    fresh = inspect_migration(
        inspection.project_root,
        source_checkout=inspection.source_checkout_id,
        source_data_root=inspection.source_data_root,
        project_uuid=inspection.project_uuid,
        sibling_ledger_root=inspection.sibling_root,
    )
    canonical_result = _apply_existing_canonical_migration(fresh)
    if canonical_result is not None:
        return canonical_result
    issues = list(fresh.issues)
    if create_sibling_store and fresh.issues:
        fresh = inspect_migration(
            fresh.project_root,
            source_checkout=fresh.source_checkout_id,
            source_data_root=fresh.source_data_root,
            project_uuid=fresh.project_uuid,
            sibling_ledger_root=fresh.sibling_root,
        )
        issues = list(fresh.issues)
    current_source_fingerprint = _tree_fingerprint(fresh.source_data_root)
    current_target_fingerprint = _tree_fingerprint(fresh.target_data_root)
    if initial_source_fingerprint != current_source_fingerprint:
        raise LaunchError(
            "Migration source changed after inspection; rerun migration plan.",
            code="TASKLEDGER_STORAGE_MIGRATION_BLOCKED",
            details={
                "before": initial_source_fingerprint,
                "after": current_source_fingerprint,
            },
        )
    if initial_target_fingerprint != current_target_fingerprint:
        raise LaunchError(
            "Migration target changed after inspection; rerun migration plan.",
            code="TASKLEDGER_STORAGE_MIGRATION_BLOCKED",
            details={
                "before": initial_target_fingerprint,
                "after": current_target_fingerprint,
            },
        )
    if issues and any(issue.severity == "blocker" for issue in issues):
        raise LaunchError(
            "Migration preflight blocked:\n"
            + "\n".join(
                "- "
                + issue.code
                + ": "
                + issue.message
                + (
                    "\n  Remedy: " + "; ".join(issue.remediation)
                    if issue.remediation
                    else ""
                )
                for issue in issues
                if issue.severity == "blocker"
            ),
            code="TASKLEDGER_STORAGE_MIGRATION_BLOCKED",
            details={"issues": [issue.to_dict() for issue in issues]},
        )
    backup_path = _backup(fresh, backup_dir)
    target = fresh.target_data_root
    target.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = fresh.project_root / ".ledger" / "ledger.toml"
    manifest_before = (
        manifest_path.read_text(encoding="utf-8") if manifest_path.exists() else None
    )
    (fresh.project_root / ".ledger" / "migrations").mkdir(parents=True, exist_ok=True)
    if fresh.target_classification == "METADATA_ONLY_REPAIRABLE":
        verification = inspect_migration(
            fresh.project_root,
            source_checkout=fresh.source_checkout_id,
            source_data_root=fresh.source_data_root,
            project_uuid=fresh.project_uuid,
            sibling_ledger_root=fresh.sibling_root,
        )
        if verification.target_classification != "METADATA_ONLY_REPAIRABLE":
            raise LaunchError(
                "Target changed while preparing metadata-only replacement.",
                code="TASKLEDGER_STORAGE_MIGRATION_BLOCKED",
            )
        shutil.rmtree(target)
        fresh = inspect_migration(
            fresh.project_root,
            source_checkout=fresh.source_checkout_id,
            source_data_root=fresh.source_data_root,
            project_uuid=fresh.project_uuid,
            sibling_ledger_root=fresh.sibling_root,
        )
    plan = _ledgercore_migration_plan(fresh)
    from taskledger.storage.migration_quiescence import (
        require_no_active_taskledger_locks,
    )

    execute_taskledger_layout_migration(
        plan,
        mode="copy",
        quiescence_check=lambda: require_no_active_taskledger_locks(fresh.project_root),
        project_root=fresh.project_root,
    )
    _write_tombstones(target, fresh.tombstones_required)
    _write_target_state(target)
    write_yaml_object(
        target / "storage.yaml",
        {
            "storage_layout_version": 5,
            "record_schema_version": 1,
            "created_with_taskledger": "migration",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "last_migrated_with_taskledger": "migration",
            "last_migrated_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    verification_report: dict[str, object] = {
        "target_exists": target.is_dir(),
        "binding": (target / ".ledger-project.toml").is_file(),
        "state": (target / "state.toml").is_file(),
        "storage_metadata": (target / "storage.yaml").is_file(),
        "source_preserved": fresh.source_data_root is not None
        and fresh.source_data_root.exists(),
        "source_fingerprint": _tree_fingerprint(fresh.source_data_root),
        "target_fingerprint": _tree_fingerprint(target),
        "preserved_ledger_registrations": sorted(
            name
            for name in plan.config_changes.ledgers
            if name != CANONICAL_LEDGER_NAME
        ),
    }

    migration_only_result = _apply_migration_only_destination(
        fresh,
        backup_path=backup_path,
        manifest_path=manifest_path,
        manifest_before=manifest_before,
        retire_source=retire_source,
        target=target,
        verification_report=verification_report,
    )
    if migration_only_result is not None:
        return migration_only_result
    return _activate_migrated_layout(
        fresh,
        backup_path=backup_path,
        target=target,
        verification_report=verification_report,
        retire_source=retire_source,
    )


def _apply_existing_canonical_migration(
    fresh: TaskledgerMigrationInspection,
) -> dict[str, object] | None:
    if (
        fresh.source_kind == "canonical-0.4-sibling"
        or fresh.target_classification == "IDENTICAL_SOURCE"
    ):
        if fresh.internal_layout_status not in {"current", "reconciliation_required"}:
            canonical_sibling_root = (fresh.project_root / ".." / "ledger").resolve(
                strict=False
            )
            migration_only_override = fresh.sibling_root != canonical_sibling_root
            receipts = sorted((fresh.target_data_root / "migrations").glob("*.json"))
            return {
                "kind": "migration_apply",
                "status": (
                    "applied"
                    if migration_only_override
                    else "pending_activation_migration"
                ),
                "inspection": fresh.to_dict(),
                "receipt": str(receipts[-1]) if receipts else None,
                "internal_layout_status": fresh.internal_layout_status,
                "canonical_activation": False,
                "source_retired": False,
                "warnings": [
                    (
                        "The target is not the active canonical store; internal layout "
                        "migration remains pending activation."
                    )
                ],
            }
        internal_layout = fresh.internal_layout
        if internal_layout is not None:
            recovery_plans = [
                {
                    "ledger_ref": ledger.ledger_ref,
                    **ledger.recovery_plan,
                }
                for ledger in internal_layout.ledgers
                if ledger.recovery_plan is not None
            ]
            if recovery_plans or fresh.internal_layout_status == "recovery_required":
                raise LaunchError(
                    "Task-directory recovery requires the reviewed `migrate recover` "
                    "workflow; inspect `taskledger migrate plan` first.",
                    code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                    details={
                        "internal_layout": internal_layout.to_dict(),
                        "recovery_plans": recovery_plans,
                    },
                )
        from taskledger.storage.migrations import (
            reconcile_storage_layout,
            require_current_storage_layout,
        )

        reconciliation_result = reconcile_storage_layout(fresh.project_root)
        verified_layout = require_current_storage_layout(fresh.project_root)
        fresh = inspect_migration(
            fresh.project_root,
            source_checkout=fresh.source_checkout_id,
            source_data_root=fresh.source_data_root,
            project_uuid=fresh.project_uuid,
            sibling_ledger_root=fresh.sibling_root,
        )
        if fresh.migration_required:
            raise LaunchError(
                "Canonical migration apply did not converge to up_to_date.",
                code="TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE",
                details={"inspection": fresh.to_dict()},
            )
        reconciliation_receipt = _write_internal_layout_reconciliation_receipt(
            fresh.target_data_root,
            reconciliation_result.to_dict(),
            verified_layout,
        )
        receipts = sorted((fresh.target_data_root / "migrations").glob("*.json"))
        return {
            "kind": "migration_apply",
            "status": "applied" if reconciliation_result.changed else "up_to_date",
            "inspection": fresh.to_dict(),
            "internal_layout": verified_layout.to_dict(),
            "internal_layout_reconciliation": reconciliation_result.to_dict(),
            "receipt": (
                str(reconciliation_receipt)
                if reconciliation_receipt is not None
                else str(receipts[-1])
                if receipts
                else None
            ),
            "canonical_activation": True,
            "source_retired": False,
            "next_commands": [
                "taskledger migrate status",
                "taskledger storage validate",
                "taskledger doctor",
            ],
        }
    return None


def _apply_migration_only_destination(
    fresh: TaskledgerMigrationInspection,
    *,
    backup_path: Path,
    manifest_path: Path,
    manifest_before: str | None,
    retire_source: bool,
    target: Path,
    verification_report: dict[str, object],
) -> dict[str, object] | None:
    fixed_sibling_root = (fresh.project_root / ".." / "ledger").resolve(strict=False)
    if fresh.sibling_root != fixed_sibling_root:
        if manifest_before is None:
            manifest_path.unlink(missing_ok=True)
        else:
            atomic_write_text(manifest_path, manifest_before)
        if retire_source:
            raise LaunchError(
                "--retire-source is not supported with a migration-only "
                "sibling destination override."
            )
        migration_timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        receipt = target / "migrations" / f"{migration_timestamp}-migration-only.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(
            json.dumps(
                {
                    "inspection": fresh.to_dict(),
                    "backup": str(backup_path),
                    "verified": verification_report,
                    "internal_layout_status": "pending_activation_migration",
                    "canonical_activation": False,
                    "identity": {
                        "canonical_uuid": fresh.canonical_project_uuid,
                        "legacy_uuid": fresh.legacy_project_uuid,
                    },
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return {
            "kind": "migration_apply",
            "status": "applied",
            "inspection": fresh.to_dict(),
            "backup": str(backup_path),
            "receipt": str(receipt),
            "verification": verification_report,
            "internal_layout_status": "pending_activation_migration",
            "canonical_activation": False,
            "source_retired": False,
            "next_commands": [
                "taskledger migrate status",
                "taskledger storage validate",
                "taskledger doctor",
            ],
            "warnings": [
                (
                    "Migration-only destination override was used; "
                    "canonical activation was not changed and internal "
                    "layout conversion remains pending activation."
                )
            ],
        }
    return None


def _activate_migrated_layout(
    fresh: TaskledgerMigrationInspection,
    *,
    backup_path: Path,
    target: Path,
    verification_report: dict[str, object],
    retire_source: bool,
) -> dict[str, object]:
    from taskledger.storage.ledger_local_config import (
        ensure_sibling_workspace_provider,
    )
    from taskledger.storage.project_config import render_canonical_taskledger_config

    config_path = fresh.project_root / ".ledger" / "taskledger" / "config.toml"
    if not config_path.exists():
        atomic_write_text(config_path, render_canonical_taskledger_config())
    ensure_sibling_workspace_provider(fresh.project_root)
    local_config_path = fresh.project_root / ".ledger" / "ledger.local.toml"
    if local_config_path.exists():
        local_config_path.unlink()
    layout = load_taskledger_ledger_layout(
        fresh.project_root, validate_storage=False
    ).resolved_layout
    initialize_config_binding(layout)
    initialize_taskledger_bindings(
        layout,
        initialize_config=False,
        initialize_data=False,
        initialize_indexes=True,
    )
    _activate_manifest(
        fresh.project_root,
        fresh.project_uuid or "",
        fresh.current_registration,
    )
    from taskledger.storage.migrations import (
        reconcile_storage_layout,
        require_current_storage_layout,
    )

    layout_reconciliation = reconcile_storage_layout(fresh.project_root)
    verified_layout = require_current_storage_layout(fresh.project_root)
    verification_report["internal_layout"] = verified_layout.to_dict()
    fresh = inspect_migration(
        fresh.project_root,
        source_checkout=fresh.source_checkout_id,
        source_data_root=fresh.source_data_root,
        project_uuid=fresh.project_uuid,
        sibling_ledger_root=fresh.sibling_root,
    )
    context = load_project_context(fresh.project_root)
    from taskledger.storage.indexes import rebuild_taskledger_indexes
    from taskledger.storage.workspace_paths import resolve_taskledger_paths

    rebuild_taskledger_indexes(resolve_taskledger_paths(fresh.project_root))
    receipt = (
        context.paths.data_root
        / "migrations"
        / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-ledgercore-0.4.json"
    )
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(
        json.dumps(
            {
                "inspection": fresh.to_dict(),
                "backup": str(backup_path),
                "verified": verification_report,
                "internal_layout_reconciliation": layout_reconciliation.to_dict(),
                "identity": {
                    "canonical_uuid": fresh.canonical_project_uuid,
                    "legacy_uuid": fresh.legacy_project_uuid,
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    if (
        retire_source
        and fresh.source_data_root is not None
        and fresh.source_data_root.exists()
        and fresh.source_data_root != target
    ):
        fresh.source_data_root.rename(
            fresh.source_data_root.with_name(fresh.source_data_root.name + ".migrated")
        )
    return {
        "kind": "migration_apply",
        "status": "applied",
        "inspection": fresh.to_dict(),
        "backup": str(backup_path),
        "receipt": str(receipt),
        "verification": verification_report,
        "internal_layout": verified_layout.to_dict(),
        "internal_layout_reconciliation": layout_reconciliation.to_dict(),
        "canonical_activation": True,
        "source_retired": retire_source,
        "next_commands": [
            "taskledger migrate status",
            "taskledger storage validate",
            "taskledger doctor",
        ],
    }


def apply_migration(
    inspection: TaskledgerMigrationInspection,
    *,
    backup: bool = True,
    backup_dir: Path | None = None,
    create_sibling_store: bool = False,
    adopt_sibling_store: bool = False,
    retire_source: bool = False,
) -> dict[str, object]:
    """Apply migration through the phase-based implementation.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    return _apply_migration_phases(
        inspection,
        backup=backup,
        backup_dir=backup_dir,
        create_sibling_store=create_sibling_store,
        adopt_sibling_store=adopt_sibling_store,
        retire_source=retire_source,
    )


def build_layout_migration_plan(
    start: Path,
    *,
    project_uuid: str | None = None,
    sibling_ledger_root: Path | None = None,
) -> TaskledgerMigrationInspection:
    """Build a read-only migration plan for the selected project.

    Effects:
    filesystem-read
    """
    return inspect_migration(
        start,
        project_uuid=project_uuid,
        sibling_ledger_root=sibling_ledger_root,
    )


def apply_layout_migration(
    start: Path,
    *,
    backup: bool = True,
    project_uuid: str | None = None,
    sibling_ledger_root: Path | None = None,
    create_sibling_store: bool = False,
    adopt_sibling_store: bool = False,
    dry_run: bool = False,
    retire_legacy: bool = False,
) -> dict[str, object]:
    """Plan or apply migration through the public compatibility entrypoint.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    inspection = inspect_migration(
        start,
        project_uuid=project_uuid,
        sibling_ledger_root=sibling_ledger_root,
        create_sibling_store=create_sibling_store,
        adopt_sibling_store=adopt_sibling_store,
    )
    if dry_run:
        return {
            "kind": "migration_inspection",
            "status": "dry_run",
            "inspection": inspection.to_dict(),
        }
    return apply_migration(
        inspection,
        backup=backup,
        create_sibling_store=create_sibling_store,
        adopt_sibling_store=adopt_sibling_store,
        retire_source=retire_legacy,
    )


def migration_status(
    start: Path,
    *,
    project_uuid: str | None = None,
    sibling_ledger_root: Path | None = None,
) -> dict[str, object]:
    """Return the current migration inspection for a project.

    Effects:
    filesystem-read
    """
    return inspect_migration(
        start,
        project_uuid=project_uuid,
        sibling_ledger_root=sibling_ledger_root,
    ).to_dict()


__all__ = [
    "MigrationCopyItem",
    "MigrationIssue",
    "TaskledgerLayoutMigrationPlan",
    "TaskledgerMigrationInspection",
    "apply_layout_migration",
    "apply_migration",
    "build_layout_migration_plan",
    "inspect_migration",
    "migration_status",
]
