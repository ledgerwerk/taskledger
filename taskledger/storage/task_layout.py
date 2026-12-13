"""Read-only inspection of canonical task-directory storage layouts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths
    from taskledger.storage.project_context import TaskledgerProjectContext

TaskDirectoryLayoutKind = Literal["empty", "legacy", "uuid", "mixed", "invalid"]


@dataclass(frozen=True, slots=True)
class LedgerTaskDirectoryLayout:
    """Inspection results for one ledger's task-directory layout.

    Effects:
    pure
    """

    ledger_ref: str | None
    tasks_dir: Path
    kind: TaskDirectoryLayoutKind
    legacy_dirs: tuple[str, ...] = ()
    legacy_tombstones: tuple[str, ...] = ()
    uuid_dirs: tuple[str, ...] = ()
    invalid_entries: tuple[str, ...] = ()
    journal_path: Path | None = None
    journal_status: str | None = None
    recovery_plan: dict[str, object] | None = None
    diagnostics: tuple[dict[str, object], ...] = ()

    @property
    def needs_v5_to_v6(self) -> bool:
        """Report whether legacy task directories need the v5-to-v6 migration.

        Effects:
        pure
        """
        return bool(self.legacy_dirs)

    @property
    def is_current(self) -> bool:
        """Report whether the directory layout is canonical and valid.

        Effects:
        pure
        """
        return (
            self.kind in {"empty", "uuid"}
            and not self.invalid_entries
            and not self.legacy_tombstones
        )

    @property
    def repairable(self) -> bool:
        """Report whether the inspected layout has a safe repair plan.

        Effects:
        pure
        """
        if self.kind == "invalid":
            return False
        if self.kind == "mixed":
            if self.journal_status in {
                "prepared",
                "rollback_incomplete",
                "rollback_in_progress",
            }:
                return True
            return (
                self.recovery_plan is not None
                and self.recovery_plan.get("apply_safe") is True
            )
        return True

    def to_dict(self) -> dict[str, object]:
        """Serialize layout details and derived current-state flags.

        Effects:
        pure
        """
        payload: dict[str, object] = {
            "tasks_dir": str(self.tasks_dir),
            "kind": self.kind,
            "legacy_dirs": list(self.legacy_dirs),
            "legacy_tombstones": list(self.legacy_tombstones),
            "uuid_dirs": list(self.uuid_dirs),
            "invalid_entries": list(self.invalid_entries),
            "journal_path": str(self.journal_path) if self.journal_path else None,
            "journal_status": self.journal_status,
            "recovery_plan": self.recovery_plan,
            "diagnostics": list(self.diagnostics),
            "current": self.is_current,
            "repairable": self.repairable,
        }
        if self.ledger_ref is not None:
            payload["source_ledger_ref"] = self.ledger_ref
        return payload


@dataclass(frozen=True, slots=True)
class TaskDirectoryLayoutInspection:
    """Project-level inspection results for task-directory storage.

    Effects:
    pure
    """

    declared_version: int | None
    target_version: int
    ledgers: tuple[LedgerTaskDirectoryLayout, ...]
    legacy_ledgers: tuple[str, ...]
    mixed_ledgers: tuple[str, ...]
    invalid_ledgers: tuple[str, ...]
    current: bool
    repairable: bool

    @property
    def needs_reconciliation(self) -> bool:
        """Report whether reconciliation is required.

        Effects:
        pure
        """
        return not self.current

    def to_dict(self) -> dict[str, object]:
        """Serialize project inspection results.

        Effects:
        pure
        """
        payload: dict[str, object] = {
            "declared_version": self.declared_version,
            "expected_version": self.target_version,
            "task_directories": [layout.to_dict() for layout in self.ledgers],
            "current": self.current,
            "repairable": self.repairable,
            "requires_reconciliation": self.needs_reconciliation,
        }
        if any(layout.ledger_ref is not None for layout in self.ledgers):
            payload["source_namespaces"] = [layout.to_dict() for layout in self.ledgers]
        return payload


def discover_canonical_ledger_refs(
    context: TaskledgerProjectContext,
) -> tuple[str, ...]:
    """Return every layout-6 namespace in deterministic order.

    Effects:
    filesystem-read
    """
    from taskledger.migrations.layout6_branch_layout import (
        discover_layout6_source_for_context,
    )

    return discover_layout6_source_for_context(context).refs


def _inspect_task_directories(
    tasks_dir: Path,
) -> tuple[list[str], list[str], list[str]]:
    from taskledger.storage.task_directory_migration import (
        _is_uuid_directory_name,
        _parse_legacy_id,
    )

    legacy_dirs: list[str] = []
    uuid_dirs: list[str] = []
    invalid_entries: list[str] = []
    if tasks_dir.is_symlink():
        invalid_entries.append(f"symlink: {tasks_dir}")
    elif tasks_dir.exists() and not tasks_dir.is_dir():
        invalid_entries.append(f"not a directory: {tasks_dir}")
    elif tasks_dir.is_dir():
        for entry in sorted(tasks_dir.iterdir(), key=lambda path: path.name):
            if entry.is_symlink():
                invalid_entries.append(f"symlink: {entry}")
                continue
            if not entry.is_dir():
                invalid_entries.append(f"not a task directory: {entry}")
                continue
            invalid_entries.extend(
                f"nested symlink: {nested}"
                for nested in entry.rglob("*")
                if nested.is_symlink()
            )
            if entry.name.startswith("task-"):
                try:
                    _parse_legacy_id(entry.name, entry)
                except LaunchError as exc:
                    invalid_entries.append(str(exc))
                else:
                    legacy_dirs.append(entry.name)
            elif _is_uuid_directory_name(entry.name):
                uuid_dirs.append(entry.name)
            else:
                invalid_entries.append(f"unknown task directory: {entry}")
    return legacy_dirs, uuid_dirs, invalid_entries


def _inspect_migration_journal(
    paths: TaskledgerStoragePaths,
) -> tuple[str | None, Path | None, list[str], dict[str, object] | None]:
    from taskledger.storage.task_directory_migration import (
        _JOURNAL_NAME,
        _read_journal,
        _validate_completed_migration,
        inspect_completed_migration_provenance,
    )

    journal_path = paths.ledger_dir / _JOURNAL_NAME
    invalid_entries: list[str] = []
    if journal_path.is_symlink():
        return (
            None,
            None,
            [f"migration journal is a symlink: {journal_path}"],
            None,
        )
    try:
        journal = _read_journal(journal_path)
    except LaunchError as exc:
        return None, None, [str(exc)], None
    if journal is None:
        return None, None, invalid_entries, None
    journal_status = str(journal["status"])
    if journal_status == "complete":
        try:
            _validate_completed_migration(paths, journal)
        except LaunchError as strict_error:
            if journal.get("schema_version") == 1:
                try:
                    inspect_completed_migration_provenance(paths, journal)
                except LaunchError as provenance_error:
                    invalid_entries.append(str(provenance_error))
            else:
                invalid_entries.append(str(strict_error))
    return journal_status, journal_path, invalid_entries, journal


def _inspect_legacy_tombstones(
    paths: TaskledgerStoragePaths,
) -> tuple[
    tuple[str, ...],
    list[str],
    list[dict[str, object]],
    dict[str, object] | None,
]:
    tombstones_dir = paths.ledger_dir / "tombstones"
    if tombstones_dir.is_symlink():
        return (
            (),
            [f"symlink: {tombstones_dir}"],
            [
                {
                    "severity": "error",
                    "code": "TASK_DIRECTORY_LEGACY_TOMBSTONE_INVALID",
                    "message": f"Tombstones directory is a symlink: {tombstones_dir}.",
                    "details": {"path": str(tombstones_dir)},
                }
            ],
            None,
        )
    if not tombstones_dir.exists():
        return (), [], [], None
    if not tombstones_dir.is_dir():
        message = f"not a directory: {tombstones_dir}"
        return (
            (),
            [message],
            [
                {
                    "severity": "error",
                    "code": "TASK_DIRECTORY_LEGACY_TOMBSTONE_INVALID",
                    "message": message,
                    "details": {"path": str(tombstones_dir)},
                }
            ],
            None,
        )
    legacy_names = tuple(
        entry.stem
        for entry in sorted(tombstones_dir.iterdir(), key=lambda path: path.name)
        if entry.name.startswith("task-")
    )
    if not legacy_names:
        return (), [], [], None
    from taskledger.storage.task_identity import (
        plan_legacy_tombstone_canonicalization,
    )

    try:
        plan = plan_legacy_tombstone_canonicalization(paths)
    except (LaunchError, OSError) as exc:
        code = (
            "TASK_DIRECTORY_RECOVERY_COLLISION"
            if isinstance(exc, LaunchError)
            and exc.code == "TASKLEDGER_TASK_IDENTITY_CONFLICT"
            else "TASK_DIRECTORY_LEGACY_TOMBSTONE_INVALID"
        )
        details: dict[str, object] = {
            "paths": [str(tombstones_dir / f"{name}.toml") for name in legacy_names]
        }
        if isinstance(exc, LaunchError):
            details.update(exc.details)
        diagnostic: dict[str, object] = {
            "severity": "error",
            "code": code,
            "message": str(exc),
            "details": details,
        }
        return legacy_names, [str(exc)], [diagnostic], None
    return legacy_names, [], [], plan


def _directory_layout_kind(
    legacy_dirs: list[str], uuid_dirs: list[str], invalid_entries: list[str]
) -> TaskDirectoryLayoutKind:
    if invalid_entries:
        return "invalid"
    if legacy_dirs and uuid_dirs:
        return "mixed"
    if legacy_dirs:
        return "legacy"
    if uuid_dirs:
        return "uuid"
    return "empty"


def inspect_ledger_task_directory_layout(
    paths: TaskledgerStoragePaths,
    *,
    declared_version: int | None = None,
    event_map_path: Path | None = None,
    active_task: str | None = None,
    active_task_rebind_uuid: str | None = None,
) -> LedgerTaskDirectoryLayout:
    """Inspect one ledger's task directories and migration journal without mutation.

    Effects:
    filesystem-read
    """
    legacy_dirs, uuid_dirs, invalid_entries = _inspect_task_directories(paths.tasks_dir)
    (
        legacy_tombstones,
        tombstone_errors,
        diagnostics,
        tombstone_plan,
    ) = _inspect_legacy_tombstones(paths)
    journal_status, journal_path, journal_errors, journal = _inspect_migration_journal(
        paths
    )
    invalid_entries.extend(tombstone_errors)
    invalid_entries.extend(journal_errors)
    diagnostics.extend(
        {
            "severity": "error",
            "code": "TASK_DIRECTORY_MIGRATION_JOURNAL_INVALID",
            "message": message,
            "details": {"path": str(journal_path) if journal_path else None},
        }
        for message in journal_errors
    )
    if (
        declared_version is not None
        and declared_version < TASKLEDGER_STORAGE_LAYOUT_VERSION
        and uuid_dirs
        and not legacy_dirs
        and journal_status != "complete"
    ):
        invalid_entries.append(
            "UUID task directories under an older storage layout require a "
            "complete migration journal."
        )
    kind = _directory_layout_kind(legacy_dirs, uuid_dirs, invalid_entries)
    recovery_plan = None
    if (
        journal is not None
        and journal.get("mode") == "mixed_reconciliation"
        and journal_status
        in {"prepared", "rollback_incomplete", "rollback_in_progress"}
    ):
        actions: list[dict[str, object]] = []
        action_groups = (
            (
                "rename_task_directory",
                "task_renames",
                ("old", "new", "legacy_task_id", "task_uuid"),
            ),
            (
                "canonicalize_tombstone",
                "tombstone_conversions",
                ("old", "new", "legacy_task_id", "task_uuid"),
            ),
            (
                "create_gap_reservation",
                "reservation_creates",
                ("new", "legacy_task_id", "task_uuid"),
            ),
            (
                "backfill_relation_uuid",
                "relation_backfills",
                ("path", "rollback_path", "fields", "values"),
            ),
        )
        for action_name, key, fields in action_groups:
            entries = journal.get(key)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, dict):
                    actions.append(
                        {
                            "action": action_name,
                            **{
                                field: entry[field]
                                for field in fields
                                if field in entry
                            },
                        }
                    )
        rollback_errors = journal.get("rollback_errors")
        blockers = (
            [
                {
                    "code": "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                    "message": message,
                }
                for message in rollback_errors
                if isinstance(message, str)
            ]
            if isinstance(rollback_errors, list)
            else []
        )
        recovery_plan = {
            "source_ledger_ref": paths.source_ledger_ref,
            "recovery_kind": "mixed_journal_synthesis",
            "proof_status": "journaled",
            "apply_safe": journal_status == "prepared",
            "plan_id": journal.get("plan_id"),
            "journal_path": str(journal_path) if journal_path else None,
            "journal_status": journal_status,
            "available_actions": (
                ["resume", "rollback"] if journal_status == "prepared" else ["rollback"]
            ),
            "actions": actions,
            "blockers": blockers,
        }
    elif (
        kind == "mixed"
        and (
            journal_status is None
            or (
                journal_status == "complete"
                and journal is not None
                and journal.get("schema_version") == 1
            )
        )
        and declared_version in {6, TASKLEDGER_STORAGE_LAYOUT_VERSION}
    ):
        from taskledger.storage.mixed_layout_recovery import (
            plan_mixed_layout_recovery,
        )

        recovery_plan = plan_mixed_layout_recovery(
            paths,
            event_map_path=event_map_path,
            active_task=active_task,
            active_task_rebind_uuid=active_task_rebind_uuid,
        ).to_dict()
    elif (
        tombstone_plan is not None
        and not invalid_entries
        and declared_version == TASKLEDGER_STORAGE_LAYOUT_VERSION
        and journal_status in {None, "complete"}
    ):
        recovery_plan = tombstone_plan

    return LedgerTaskDirectoryLayout(
        ledger_ref=paths.source_ledger_ref,
        tasks_dir=paths.tasks_dir,
        kind=kind,
        legacy_dirs=tuple(legacy_dirs),
        legacy_tombstones=legacy_tombstones,
        uuid_dirs=tuple(uuid_dirs),
        invalid_entries=tuple(invalid_entries),
        journal_path=journal_path,
        journal_status=journal_status,
        recovery_plan=recovery_plan,
        diagnostics=tuple(diagnostics),
    )


def inspect_task_directory_layout(
    workspace_root: Path,
) -> TaskDirectoryLayoutInspection:
    """Inspect the project-scoped physical task-directory layout.

    Effects:
    filesystem-read
    """
    from taskledger.storage.meta import read_storage_meta
    from taskledger.storage.project_context import load_project_context
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    context = load_project_context(workspace_root, require_initialized=False)
    meta = read_storage_meta(context.project_root)
    declared_version = meta.storage_layout_version if meta is not None else None
    layout = inspect_ledger_task_directory_layout(
        taskledger_paths_from_context(context), declared_version=declared_version
    )
    return TaskDirectoryLayoutInspection(
        declared_version=declared_version,
        target_version=TASKLEDGER_STORAGE_LAYOUT_VERSION,
        ledgers=(layout,),
        legacy_ledgers=(),
        mixed_ledgers=(),
        invalid_ledgers=(),
        current=layout.is_current,
        repairable=layout.repairable,
    )
