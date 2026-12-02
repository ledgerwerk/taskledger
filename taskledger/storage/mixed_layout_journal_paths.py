"""Path resolution helpers for mixed-layout recovery journals."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError
from taskledger.storage.recovery_transaction import file_fingerprint

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


def _journal_path(paths: TaskledgerStoragePaths) -> Path:
    from taskledger.storage.task_directory_journal import _JOURNAL_NAME

    return paths.ledger_dir / _JOURNAL_NAME


def _plan_changed(expected: str, actual: str | None) -> LaunchError:
    return LaunchError(
        "Mixed-layout recovery plan changed; inspect a fresh plan before applying.",
        code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        details={"reviewed_plan_id": expected, "current_plan_id": actual},
    )


def _source_hash_matches(path: Path, expected: object) -> bool:
    return (
        path.is_file()
        and isinstance(expected, str)
        and file_fingerprint(path) == expected
    )


def _path_for_fingerprint(paths: TaskledgerStoragePaths, relative: str) -> Path:
    if relative == "ledger_manifest":
        return paths.workspace_root / ".ledger" / "ledger.toml"
    if relative == "event_logs":
        return paths.events_dir
    if relative == "active_task":
        return paths.active_task_path
    if relative == "storage_meta":
        return paths.taskledger_root / "storage.yaml"
    return paths.ledger_dir / relative


def _mutated_source_paths(journal: dict[str, object]) -> set[str]:
    from taskledger.storage.task_directory_journal import _journal_list

    paths = {"tasks", "tombstones"}
    for item in _journal_list(journal, "task_renames"):
        paths.update((str(item["old"]), str(item["new"])))
    for item in _journal_list(journal, "tombstone_conversions"):
        paths.update((str(item["old"]), str(item["new"])))
    for item in _journal_list(journal, "reservation_creates"):
        paths.add(str(item["new"]))
    for item in _journal_list(journal, "relation_backfills"):
        for key in ("path", "rollback_path"):
            relative = Path(str(item[key]))
            if len(relative.parts) >= 2:
                paths.add(Path(*relative.parts[:2]).as_posix())
    if journal.get("schema_version") == 3:
        for item in _journal_list(journal, "task_reallocations"):
            paths.update((str(item["old"]), str(item["new"])))
    active_references = journal.get("active_references")
    if isinstance(active_references, list) and any(
        isinstance(item, dict) and item.get("field") == "decision"
        for item in active_references
    ):
        paths.add("active_task")
    return paths
