"""Read and mutation entry points for canonical Taskledger storage paths."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


def require_taskledger_layout(workspace_root: Path) -> TaskledgerStoragePaths:
    """Resolve durable project state without creating directories or indexes.

    Effects:
    filesystem-read
    """
    from taskledger.storage.paths import probe_taskledger_project
    from taskledger.storage.workspace_paths import resolve_taskledger_paths

    paths = resolve_taskledger_paths(workspace_root)
    probe = probe_taskledger_project(workspace_root)
    required = (
        (paths.project_dir, paths.tasks_dir)
        if probe.source == "canonical"
        else (paths.project_dir, paths.tasks_dir, paths.events_dir)
    )
    missing = [path for path in required if not path.exists()]
    if missing:
        raise LaunchError(
            "Project state is not initialized. Missing: "
            + ", ".join(str(path) for path in missing)
            + ". Run `taskledger init`."
        )
    return paths


def require_mutable_taskledger_layout(workspace_root: Path) -> TaskledgerStoragePaths:
    """Prepare mutable canonical project state and return its storage paths.

    Effects:
    filesystem-read
    filesystem-write
    """
    from taskledger.storage.project_context import require_mutable_project_context
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    context = require_mutable_project_context(workspace_root)
    return taskledger_paths_from_context(context)
