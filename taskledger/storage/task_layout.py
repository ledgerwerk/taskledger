"""Read-only inspection of current task-directory storage layouts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.ids import parse_uuid7

TaskDirectoryLayoutKind = Literal["empty", "legacy", "uuid", "mixed", "invalid"]


@dataclass(frozen=True, slots=True)
class LedgerTaskDirectoryLayout:
    """Read-only task-directory facts for one canonical ledger.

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

    @property
    def is_current(self) -> bool:
        """Return whether the ledger has only current task-directory entries.

        post[]: (
            __return__ == (
                self.kind in {"empty", "uuid"}
                and not self.legacy_tombstones
                and not self.invalid_entries
            )
        )
        Effects:
            pure
        """
        return (
            self.kind in {"empty", "uuid"}
            and not self.legacy_tombstones
            and not self.invalid_entries
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize the directory facts and current-layout status.

        post[]: __return__["current"] == self.is_current
        post[]: __return__["repairable"] is False
        Effects:
            pure
        """
        return {
            "source_ledger_ref": self.ledger_ref,
            "tasks_dir": str(self.tasks_dir),
            "kind": self.kind,
            "legacy_dirs": list(self.legacy_dirs),
            "legacy_tombstones": list(self.legacy_tombstones),
            "uuid_dirs": list(self.uuid_dirs),
            "invalid_entries": list(self.invalid_entries),
            "current": self.is_current,
            "repairable": False,
        }


@dataclass(frozen=True, slots=True)
class TaskDirectoryLayoutInspection:
    """Project-level read-only task-directory inspection.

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
    repairable: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize project inspection status and reconciliation guidance.

        post[]: __return__["current"] == self.current
        post[]: __return__["repairable"] is False
        post[]: __return__["requires_reconciliation"] == (not self.current)
        Effects:
            pure
        """
        return {
            "declared_version": self.declared_version,
            "expected_version": self.target_version,
            "task_directories": [ledger.to_dict() for ledger in self.ledgers],
            "current": self.current,
            "repairable": False,
            "requires_reconciliation": not self.current,
        }


def _inspect_ledger_task_directory_layout(
    tasks_dir: Path, ledger_ref: str | None
) -> LedgerTaskDirectoryLayout:
    legacy_dirs: list[str] = []
    uuid_dirs: list[str] = []
    invalid_entries: list[str] = []

    if tasks_dir.is_symlink():
        invalid_entries.append(f"{tasks_dir} (symlink)")
    elif tasks_dir.exists() and not tasks_dir.is_dir():
        invalid_entries.append(str(tasks_dir))
    elif tasks_dir.exists():
        for entry in sorted(tasks_dir.iterdir()):
            if entry.is_symlink():
                invalid_entries.append(f"{entry} (symlink)")
            elif not entry.is_dir():
                invalid_entries.append(str(entry))
            elif entry.name.startswith("task-"):
                legacy_dirs.append(entry.name)
            else:
                try:
                    parse_uuid7(entry.name)
                except ValueError:
                    invalid_entries.append(str(entry))
                else:
                    uuid_dirs.append(entry.name)

    tombstones_dir = tasks_dir.parent / "tombstones"
    legacy_tombstones: list[str] = []
    if tombstones_dir.is_symlink():
        invalid_entries.append(f"{tombstones_dir} (symlink)")
    elif tombstones_dir.exists() and not tombstones_dir.is_dir():
        invalid_entries.append(str(tombstones_dir))
    elif tombstones_dir.exists():
        for entry in sorted(tombstones_dir.iterdir()):
            if entry.name.startswith("task-") and entry.suffix == ".toml":
                legacy_tombstones.append(entry.name)

    if invalid_entries:
        kind: TaskDirectoryLayoutKind = "invalid"
    elif legacy_dirs and uuid_dirs:
        kind = "mixed"
    elif legacy_dirs:
        kind = "legacy"
    elif uuid_dirs:
        kind = "uuid"
    else:
        kind = "empty"

    return LedgerTaskDirectoryLayout(
        ledger_ref=ledger_ref,
        tasks_dir=tasks_dir,
        kind=kind,
        legacy_dirs=tuple(legacy_dirs),
        legacy_tombstones=tuple(legacy_tombstones),
        uuid_dirs=tuple(uuid_dirs),
        invalid_entries=tuple(invalid_entries),
    )


def inspect_task_directory_layout(
    workspace_root: Path,
) -> TaskDirectoryLayoutInspection:
    """Inspect physical task paths without offering local migration or recovery.

    post[]: __return__.target_version == TASKLEDGER_STORAGE_LAYOUT_VERSION
    post[]: (
        __return__.current
        == (
            __return__.declared_version == __return__.target_version
            and __return__.ledgers[0].is_current
        )
    )
    post[]: __return__.repairable is False
    Effects:
        filesystem-read
    """
    from taskledger.storage.meta import read_storage_meta
    from taskledger.storage.project_context import load_project_context
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    context = load_project_context(workspace_root, require_initialized=False)
    paths = taskledger_paths_from_context(context)
    meta = read_storage_meta(context.project_root)
    declared_version = meta.storage_layout_version if meta is not None else None
    ledger = _inspect_ledger_task_directory_layout(
        paths.tasks_dir, paths.source_ledger_ref
    )
    ledger_name = paths.source_ledger_ref or "taskledger"
    legacy_ledgers = (
        (ledger_name,) if ledger.legacy_dirs or ledger.legacy_tombstones else ()
    )
    mixed_ledgers = (ledger_name,) if ledger.kind == "mixed" else ()
    invalid_ledgers = (ledger_name,) if ledger.invalid_entries else ()
    current = (
        declared_version == TASKLEDGER_STORAGE_LAYOUT_VERSION and ledger.is_current
    )
    return TaskDirectoryLayoutInspection(
        declared_version=declared_version,
        target_version=TASKLEDGER_STORAGE_LAYOUT_VERSION,
        ledgers=(ledger,),
        legacy_ledgers=legacy_ledgers,
        mixed_ledgers=mixed_ledgers,
        invalid_ledgers=invalid_ledgers,
        current=current,
    )
