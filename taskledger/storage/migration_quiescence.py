from __future__ import annotations

from pathlib import Path

from taskledger.storage.lock_records import require_migration_safe_locks
from taskledger.storage.paths import probe_taskledger_project
from taskledger.storage.workspace_paths import taskledger_paths_from_context


def require_no_active_taskledger_locks(project_root: Path) -> None:
    """Require that migration is not racing active Taskledger operations.

    Effects:
    filesystem-read
    system-time
    """
    probe = probe_taskledger_project(project_root)
    if probe.source == "canonical" and not probe.registration_present:
        return
    if probe.source == "legacy":
        from taskledger.migrations.legacy_project_context import (
            legacy_taskledger_paths,
            load_legacy_project_context,
        )

        paths = legacy_taskledger_paths(load_legacy_project_context(project_root))
    else:
        from taskledger.storage.project_context import load_project_context

        context = load_project_context(project_root, require_initialized=False)
        paths = taskledger_paths_from_context(context)
    require_migration_safe_locks(paths, project_root=project_root)
