from __future__ import annotations

from pathlib import Path

from taskledger.services.work_history import (
    list_work_history,
    release_work_projection,
)
from taskledger.storage.task_store import resolve_release


def release_work_history(workspace_root: Path, version: str) -> dict[str, object]:
    """Return the completed local-work projection for a release boundary.

    Effects:
    filesystem-read
    """
    release = resolve_release(workspace_root, version)
    return release_work_projection(workspace_root, release)


__all__ = ["list_work_history", "release_work_history"]
