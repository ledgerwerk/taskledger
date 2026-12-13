"""Narrow cleanup for empty, unreferenced task slug directories."""

from __future__ import annotations

from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.storage.task_store import _load_task, require_taskledger_layout


def cleanup_orphan_slug_dirs(workspace_root: Path) -> dict[str, object]:
    """Remove empty, unreferenced task slug directories from the ledger.

    Effects:
    filesystem-read
    filesystem-write
    """

    paths = require_taskledger_layout(workspace_root)
    if paths.tasks_dir.is_symlink():
        raise LaunchError(
            "Cannot inspect task directories through symlinked mount: "
            f"{paths.tasks_dir}"
        )
    try:
        children = sorted(paths.tasks_dir.iterdir())
    except OSError as exc:
        raise LaunchError(
            f"Unable to inspect task directories under {paths.tasks_dir}: {exc}"
        ) from exc

    task_slugs: set[str] = set()
    for task_directory in children:
        if task_directory.is_symlink() or not task_directory.is_dir():
            continue
        task_record = task_directory / "task.md"
        if task_record.is_symlink() or not task_record.is_file():
            continue
        try:
            task = _load_task(task_record)
        except (LaunchError, OSError):
            continue
        if task.slug:
            task_slugs.add(task.slug)

    removed: list[str] = []
    for child in children:
        if (
            child.is_symlink()
            or not child.is_dir()
            or child.name.startswith("task-")
            or child.name not in task_slugs
            or (child / "task.md").exists()
        ):
            continue
        try:
            if any(child.iterdir()):
                continue
            child.rmdir()
        except OSError as exc:
            raise LaunchError(
                f"Unable to remove orphan slug directory {child}: {exc}"
            ) from exc
        removed.append(child.name)
    return {
        "kind": "taskledger_repair_task_dirs",
        "removed": removed,
        "count": len(removed),
    }
