from __future__ import annotations

from pathlib import Path

from taskledger.services.git_sync import (
    git_hooks_status as sync_git_hooks_status,
)
from taskledger.services.git_sync import (
    git_sync as sync_git_sync,
)
from taskledger.services.git_sync import (
    git_sync_commit as _git_sync_commit,
)
from taskledger.services.git_sync import (
    git_sync_export_local as sync_git_export_local,
)
from taskledger.services.git_sync import (
    git_sync_import_local as sync_git_import_local,
)
from taskledger.services.git_sync import (
    git_sync_paths as sync_git_paths,
)
from taskledger.services.git_sync import (
    git_sync_pull as sync_git_pull,
)
from taskledger.services.git_sync import (
    git_sync_push as sync_git_push,
)
from taskledger.services.git_sync import (
    git_sync_status as sync_git_status,
)
from taskledger.services.git_sync import (
    init_git_sync_repo as sync_git_init,
)
from taskledger.services.git_sync import (
    install_git_hooks as sync_git_hooks_install,
)
from taskledger.services.git_sync import (
    uninstall_git_hooks as sync_git_hooks_uninstall,
)


def sync_git_commit(
    workspace_root: Path,
    *,
    repo: Path | None = None,
    project_path: str | None = None,
    remote: str | None = None,
    branch: str | None = None,
    message: str | None = None,
    allow_active_locks: bool = False,
) -> dict[str, object]:
    """Commit selected Taskledger state to the configured sync repository.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    """
    return _git_sync_commit(
        workspace_root,
        repo=repo,
        project_path=project_path,
        remote=remote,
        branch=branch,
        message=message,
        allow_active_locks=allow_active_locks,
    )


__all__ = [
    "sync_git_commit",
    "sync_git_export_local",
    "sync_git_hooks_install",
    "sync_git_hooks_status",
    "sync_git_hooks_uninstall",
    "sync_git_import_local",
    "sync_git_init",
    "sync_git_paths",
    "sync_git_pull",
    "sync_git_push",
    "sync_git_status",
    "sync_git_sync",
]
