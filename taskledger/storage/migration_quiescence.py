from __future__ import annotations

from pathlib import Path

from taskledger.storage.lock_records import require_migration_safe_locks
from taskledger.storage.workspace_paths import taskledger_paths_from_context


def require_no_active_taskledger_locks(project_root: Path) -> None:
    """Require current storage operations to run without active task locks.

    post[]: __return__ is None
    raises: LaunchError
    Effects:
        filesystem-read
        system-time
    """
    from taskledger.storage.project_context import load_project_context

    context = load_project_context(project_root, require_initialized=False)
    paths = taskledger_paths_from_context(context)
    require_migration_safe_locks(paths, project_root=project_root)
