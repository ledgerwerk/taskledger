"""Read-only derived-index diagnostics."""

from __future__ import annotations

from pathlib import Path

from taskledger.storage.events import load_events
from taskledger.storage.indexes import index_is_dirty
from taskledger.storage.sidecar_index import SIDECAR_INDEX_FILENAME
from taskledger.storage.task_index import TASK_INDEX_FILENAME, _read_index
from taskledger.storage.task_store import require_taskledger_layout


def _inspect_indexes_readonly(workspace_root: Path) -> dict[str, object]:
    paths = require_taskledger_layout(workspace_root)

    dirty_indexes = [
        name
        for name, dirty in (
            ("task_index", index_is_dirty(paths, "task_index")),
            ("sidecar_index", index_is_dirty(paths, "sidecar_index")),
            ("dependencies", index_is_dirty(paths, "dependencies")),
            ("introductions", index_is_dirty(paths, "introductions")),
            ("active_locks", index_is_dirty(paths, "active_locks")),
        )
        if dirty
    ]
    missing = [
        str(path.relative_to(paths.project_dir))
        for path in (
            paths.active_locks_index_path,
            paths.dependencies_index_path,
            paths.introductions_index_path,
            paths.indexes_dir / SIDECAR_INDEX_FILENAME,
        )
        if not path.exists()
    ]
    # Check task index staleness.

    stale_task_entries: list[str] = []
    task_index_path = paths.indexes_dir / TASK_INDEX_FILENAME
    if task_index_path.exists():
        index_data = _read_index(paths)
        if index_data is not None:
            entries = index_data.get("entries", [])
            if isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    task_id = entry.get("id")
                    task_label = task_id if isinstance(task_id, str) else "?"
                    raw_path = entry.get("path")
                    if not isinstance(raw_path, str):
                        stale_task_entries.append(f"{task_label}: path missing")
                        continue
                    task_path = (paths.ledger_dir / raw_path).resolve()
                    if task_path.name != "task.md" or not task_path.is_relative_to(
                        paths.tasks_dir.resolve()
                    ):
                        stale_task_entries.append(f"{task_label}: invalid task path")
                    elif not task_path.is_file():
                        stale_task_entries.append(f"{task_label}: file missing")
                    else:
                        try:
                            stat = task_path.stat()
                            if (
                                entry.get("size") != stat.st_size
                                or entry.get("mtime_ns") != stat.st_mtime_ns
                            ):
                                stale_task_entries.append(f"{task_label}: stale")
                        except OSError:
                            stale_task_entries.append(f"{task_label}: stat error")
    else:
        missing.append(str(task_index_path.relative_to(paths.project_dir)))

    event_errors: list[str] = []
    try:
        load_events(paths.events_dir)
    except Exception as exc:  # noqa: BLE001
        event_errors.append(str(exc))
    healthy = (
        not missing
        and not event_errors
        and not stale_task_entries
        and not dirty_indexes
    )
    diagnostics = [
        {
            "severity": "warning",
            "code": "INDEX_MISSING",
            "phase": "index_inspection",
            "path": path,
            "message": f"Derived index is missing: {path}.",
        }
        for path in missing
    ]
    diagnostics.extend(
        {
            "severity": "warning",
            "code": "INDEX_DIRTY",
            "phase": "index_inspection",
            "index": name,
            "message": f"Derived index is marked dirty: {name}.",
        }
        for name in dirty_indexes
    )
    diagnostics.extend(
        {
            "severity": "warning",
            "code": "STALE_TASK_INDEX_ENTRY",
            "phase": "index_inspection",
            "message": message,
        }
        for message in stale_task_entries
    )
    diagnostics.extend(
        {
            "severity": "error",
            "code": "EVENT_LOG_READ_FAILED",
            "phase": "event_log",
            "message": message,
        }
        for message in event_errors
    )
    return {
        "kind": "taskledger_index_inspection",
        "healthy": healthy,
        "missing_indexes": missing,
        "dirty_indexes": dirty_indexes,
        "stale_task_entries": stale_task_entries[:20],
        "event_errors": event_errors,
        "errors": list(event_errors),
        "diagnostics": diagnostics,
    }


def inspect_indexes(workspace_root: Path) -> dict[str, object]:
    """Inspect derived indexes without rebuilding or changing any index state.

    Effects:
    filesystem-read
    """
    try:
        return _inspect_indexes_readonly(workspace_root)
    except Exception as exc:  # noqa: BLE001
        diagnostic = {
            "severity": "error",
            "code": getattr(exc, "code", "INDEX_INSPECTION_FAILED"),
            "phase": "index_inspection",
            "message": str(exc),
            "details": getattr(exc, "details", {}),
        }
        return {
            "kind": "taskledger_index_inspection",
            "healthy": False,
            "missing_indexes": [],
            "dirty_indexes": [],
            "stale_task_entries": [],
            "event_errors": [],
            "errors": [str(exc)],
            "diagnostics": [diagnostic],
        }
