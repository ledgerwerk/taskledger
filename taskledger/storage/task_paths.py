from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError
from taskledger.storage.paths import ProjectPaths, TaskledgerStoragePaths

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
    from taskledger.errors import LaunchError
    from taskledger.storage.paths import probe_taskledger_project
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


def task_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    from taskledger.storage.task_identity import task_identity_for_ref

    return task_identity_for_ref(paths, task_id).path


def task_markdown_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "task.md"


def task_lock_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    from taskledger.storage.task_identity import task_uuid_from_ref

    lock_dir = paths.runtime_root / "checkouts" / paths.ledger_ref / "locks"
    try:
        lock_name = str(task_uuid_from_ref(paths, task_id))
    except LaunchError:
        lock_name = task_id
    uuid_path = lock_dir / f"{lock_name}.yaml"
    legacy_path = lock_dir / f"{task_id}.yaml"
    if not uuid_path.exists() and task_id.startswith("task-") and legacy_path.exists():
        return legacy_path
    if not uuid_path.exists() and not legacy_path.exists():
        # Layout-5/task-directory migration can leave a lock beside the task
        # record.  Read and repair paths must continue to see that lock until
        # it is explicitly released; new locks still use the runtime location.
        bundle_path = paths.tasks_dir / lock_name / "lock.yaml"
        if bundle_path.exists():
            return bundle_path
    return uuid_path


def task_todos_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "todos"


def task_links_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "links"


def task_requirements_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "requirements"


def task_todos_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "todos.yaml"


def task_links_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "links.yaml"


def task_requirements_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "requirements.yaml"


def todo_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, todo_id: str
) -> Path:
    return task_todos_dir(paths, task_id) / f"{todo_id}.md"


def link_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, link_id: str
) -> Path:
    return task_links_dir(paths, task_id) / f"{link_id}.md"


def requirement_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, req_id: str
) -> Path:
    return task_requirements_dir(paths, task_id) / f"{req_id}.md"


def task_plans_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "plans"


def task_questions_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "questions"


def task_runs_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "runs"


def task_changes_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "changes"


def task_checks_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "checks"


def task_reviews_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "reviews"


def task_artifacts_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "artifacts"


def task_audit_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "audit"


def task_handoffs_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    return task_dir(paths, task_id) / "handoffs"


def handoff_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, handoff_id: str
) -> Path:
    return task_handoffs_dir(paths, task_id) / f"{handoff_id}.md"


def release_filename(version: str) -> str:
    normalized = version.strip()
    if not normalized:
        raise LaunchError("Release version must not be empty.")
    if normalized != version or any(char.isspace() for char in normalized):
        raise LaunchError("Release version must not contain whitespace.")
    if "/" in normalized or "\\" in normalized:
        raise LaunchError("Release version must not contain path separators.")
    if any(ord(char) < 32 for char in normalized):
        raise LaunchError("Release version must not contain control characters.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", normalized):
        raise LaunchError(f"Unsupported release version: {version}")
    return f"{normalized}.md"


def release_markdown_path(
    paths: TaskledgerStoragePaths | ProjectPaths, version: str
) -> Path:
    return paths.releases_dir / release_filename(version)


def plan_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, version: int
) -> Path:
    return task_plans_dir(paths, task_id) / f"plan-v{version}.md"


def question_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, question_id: str
) -> Path:
    return task_questions_dir(paths, task_id) / f"{question_id}.md"


def run_markdown_path(paths: TaskledgerStoragePaths, task_id: str, run_id: str) -> Path:
    return task_runs_dir(paths, task_id) / f"{run_id}.md"


def change_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, change_id: str
) -> Path:
    return task_changes_dir(paths, task_id) / f"{change_id}.md"


def check_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, check_id: str
) -> Path:
    return task_checks_dir(paths, task_id) / f"{check_id}.md"


def code_review_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, review_id: str
) -> Path:
    return task_reviews_dir(paths, task_id) / f"{review_id}.md"
