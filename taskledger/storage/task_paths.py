from __future__ import annotations

import re
from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.storage.paths import ProjectPaths, TaskledgerStoragePaths


def task_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Resolve a task reference to its stored task directory.

    Effects:
    filesystem-read
    """
    from taskledger.storage.task_identity import task_identity_for_ref

    return task_identity_for_ref(paths, task_id).path


def task_markdown_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the canonical Markdown record path for a task.

    Effects:
    filesystem-read

    post[]: __return__.name == "task.md"
    """
    return task_dir(paths, task_id) / "task.md"


def task_lock_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Select the lock path that existing storage state requires.

    Effects:
    filesystem-read
    """
    from taskledger.storage.task_identity import task_uuid_from_ref

    lock_dir = paths.runtime_root / "locks"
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
    """Return the task-local todo directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "todos"


def task_links_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local link directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "links"


def task_requirements_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local requirement directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "requirements"


def task_todos_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local todo collection path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "todos.yaml"


def task_links_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local link collection path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "links.yaml"


def task_requirements_path(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local requirement collection path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "requirements.yaml"


def todo_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, todo_id: str
) -> Path:
    """Return a todo's Markdown record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_todos_dir(paths, task_id) / f"{todo_id}.md"


def link_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, link_id: str
) -> Path:
    """Return a link's Markdown record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_links_dir(paths, task_id) / f"{link_id}.md"


def requirement_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, req_id: str
) -> Path:
    """Return a requirement's Markdown record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_requirements_dir(paths, task_id) / f"{req_id}.md"


def task_plans_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local plan directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "plans"


def task_questions_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local question directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "questions"


def task_runs_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local run directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "runs"


def task_changes_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local change directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "changes"


def task_checks_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local implementation-check directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "checks"


def task_reviews_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local code-review directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "reviews"


def task_artifacts_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local artifact directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "artifacts"


def task_audit_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local audit directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "audit"


def task_handoffs_dir(paths: TaskledgerStoragePaths, task_id: str) -> Path:
    """Return the task-local handoff directory path.

    Effects:
    filesystem-read
    """
    return task_dir(paths, task_id) / "handoffs"


def handoff_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, handoff_id: str
) -> Path:
    """Return a handoff's Markdown record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_handoffs_dir(paths, task_id) / f"{handoff_id}.md"


def release_filename(version: str) -> str:
    """Validate a release version and derive its safe filename.

    Effects:
    pure

    post[]: __return__.endswith(".md")
    post[]: "/" not in __return__ and chr(92) not in __return__
    """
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
    """Return a release record path from its validated version.

    Effects:
    pure

    post[]: __return__.name.endswith(".md")
    """
    return paths.releases_dir / release_filename(version)


def plan_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, version: int
) -> Path:
    """Return a versioned plan record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_plans_dir(paths, task_id) / f"plan-v{version}.md"


def question_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, question_id: str
) -> Path:
    """Return a question's Markdown record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_questions_dir(paths, task_id) / f"{question_id}.md"


def run_markdown_path(paths: TaskledgerStoragePaths, task_id: str, run_id: str) -> Path:
    """Return a run's Markdown record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_runs_dir(paths, task_id) / f"{run_id}.md"


def change_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, change_id: str
) -> Path:
    """Return a change record's Markdown path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_changes_dir(paths, task_id) / f"{change_id}.md"


def check_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, check_id: str
) -> Path:
    """Return an implementation check's Markdown path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_checks_dir(paths, task_id) / f"{check_id}.md"


def code_review_markdown_path(
    paths: TaskledgerStoragePaths, task_id: str, review_id: str
) -> Path:
    """Return a code review's Markdown record path.

    Effects:
    filesystem-read

    post[]: __return__.name.endswith(".md")
    """
    return task_reviews_dir(paths, task_id) / f"{review_id}.md"
