from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError
from taskledger.storage.paths import TaskledgerStoragePaths, probe_taskledger_project

if TYPE_CHECKING:
    from taskledger.storage.project_context import (
        TaskledgerPaths,
        TaskledgerProjectContext,
    )


def _taskledger_paths_from_project_paths(
    context: TaskledgerProjectContext, paths: TaskledgerPaths
) -> TaskledgerStoragePaths:
    ledger_dir = paths.ledger_data_dir
    return TaskledgerStoragePaths(
        workspace_root=context.project_root,
        taskledger_root=paths.data_root,
        runtime_root=paths.runtime_root,
        ledger_ref=paths.ledger_ref,
        ledger_dir=ledger_dir,
        project_dir=ledger_dir,
        introductions_dir=paths.introductions_dir,
        releases_dir=paths.releases_dir,
        tasks_dir=paths.tasks_dir,
        plans_dir=ledger_dir / "plans",
        questions_dir=ledger_dir / "questions",
        runs_dir=ledger_dir / "runs",
        changes_dir=ledger_dir / "changes",
        events_dir=paths.events_dir,
        indexes_dir=paths.ledger_indexes_dir,
        active_task_path=paths.active_task_path,
        actor_path=paths.actor_path,
        harness_path=paths.harness_path,
        active_locks_index_path=paths.active_locks_index_path,
        dependencies_index_path=paths.dependencies_index_path,
        introductions_index_path=paths.introductions_index_path,
        project_uuid=context.project_uuid,
    )


def taskledger_paths_from_context(
    context: TaskledgerProjectContext,
) -> TaskledgerStoragePaths:
    """Derive TaskledgerStoragePaths from an already-loaded project context.

    This avoids re-loading the context when it is already available,
    e.g. from a command-scoped runtime.
    """
    return _taskledger_paths_from_project_paths(context, context.paths)


def taskledger_paths_for_ledger_ref(
    context: TaskledgerProjectContext, ledger_ref: str
) -> TaskledgerStoragePaths:
    """Derive paths for any canonical ledger namespace."""
    from taskledger.storage.project_context import paths_for_ledger_ref

    paths = paths_for_ledger_ref(context, ledger_ref)
    return _taskledger_paths_from_project_paths(context, paths)


def resolve_taskledger_paths(workspace_root: Path) -> TaskledgerStoragePaths:
    from taskledger.storage.project_context import load_project_context

    probe = probe_taskledger_project(workspace_root)
    if probe.source == "none":
        raise LaunchError(
            "TASKLEDGER_NOT_INITIALIZED: Taskledger is not initialized for this "
            "project. Run `taskledger init`.",
            code="TASKLEDGER_NOT_INITIALIZED",
            remediation=["Run `taskledger init`"],
            details={"project_root": str(probe.project_root)},
        )
    context = load_project_context(workspace_root, require_initialized=False)
    return taskledger_paths_from_context(context)
