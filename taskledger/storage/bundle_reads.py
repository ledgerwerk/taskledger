from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, TypeVar

from taskledger.domain.models import (
    ActiveTaskState,
    CodeReviewRecord,
    IntroductionRecord,
    QuestionRecord,
    TaskHandoffRecord,
    TaskRecord,
    TaskRunRecord,
)
from taskledger.errors import LaunchError
from taskledger.storage.common import relative_path_label
from taskledger.storage.frontmatter import read_markdown_front_matter
from taskledger.storage.paths import TaskledgerStoragePaths
from taskledger.storage.task_paths import (
    task_handoffs_dir,
    task_questions_dir,
    task_reviews_dir,
    task_runs_dir,
)
from taskledger.storage.task_records import _load_record

T = TypeVar("T")
TaskVisibility = Literal["visible", "archived", "all"]


def active_task_state_from_bytes(
    paths: TaskledgerStoragePaths, contents: bytes
) -> ActiveTaskState:
    """Decode an active-task snapshot and report malformed persisted data.

    Effects:
    pure
    """
    from taskledger.storage.yaml_store import load_yaml_object_bytes

    try:
        payload = load_yaml_object_bytes(
            contents, "active task state", paths.active_task_path
        )
        return ActiveTaskState.from_dict(payload)
    except LaunchError as exc:
        raise LaunchError(
            f"Malformed active task state {paths.active_task_path}: {exc}",
            code="ACTIVE_TASK_STATE_MALFORMED",
            details={"path": str(paths.active_task_path)},
        ) from exc


def read_active_task_state_raw(paths: TaskledgerStoragePaths) -> ActiveTaskState | None:
    """Read the persisted pointer without resolving it through task identity.

    Effects:
    filesystem-read
    """
    path = paths.active_task_path
    if path.is_symlink():
        raise LaunchError(
            f"Active task state path is a symlink: {path}",
            code="ACTIVE_TASK_STATE_UNSAFE_PATH",
            details={"path": str(path)},
        )
    try:
        contents = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LaunchError(
            f"Unable to read active task state {path}: {exc}",
            code="ACTIVE_TASK_STATE_UNREADABLE",
            details={"path": str(path)},
        ) from exc
    return active_task_state_from_bytes(paths, contents)


def list_tasks_from_paths(paths: TaskledgerStoragePaths) -> list[TaskRecord]:
    """Load canonical task records from the identity inventory.

    Effects:
    filesystem-read
    """
    from taskledger.storage.task_identity import task_identity_inventory

    inventory = task_identity_inventory(paths)
    tasks = [
        _load_task(
            identity.path / "task.md",
            paths=paths,
            task_id=identity.task_id,
            task_uuid=str(identity.task_uuid),
        )
        for identity in inventory.entries
        if (identity.path / "task.md").is_file()
    ]
    return sorted(tasks, key=lambda item: item.id)


def _load_task(
    path: Path,
    *,
    paths: TaskledgerStoragePaths | None = None,
    task_id: str | None = None,
    task_uuid: str | None = None,
) -> TaskRecord:
    task = _load_record(path, TaskRecord.from_dict)
    from taskledger.ids import parse_uuid7

    if paths is not None and (task_id is None or task_uuid is None):
        from taskledger.storage.task_identity import task_identity_inventory

        resolved_path = path.parent.resolve()
        identity = next(
            (
                item
                for item in task_identity_inventory(paths).entries
                if item.path.resolve() == resolved_path
            ),
            None,
        )
        if identity is not None:
            task_id = task_id or identity.task_id
            task_uuid = task_uuid or str(identity.task_uuid)
    if task_uuid is None:
        try:
            task_uuid = str(parse_uuid7(path.parent.name))
        except ValueError:
            task_uuid = task.task_uuid
    if task_id is None and task_uuid is not None and paths is not None:
        from taskledger.storage.task_identity import task_id_for_uuid

        task_id = task_id_for_uuid(paths, task_uuid)
    task = replace(
        task,
        id=task_id or task.id,
        task_uuid=task_uuid or task.task_uuid,
    )
    if paths is not None and (task.parent_task_uuid or task.parent_task_id):
        from taskledger.storage.task_identity import (
            AMBIGUOUS_LEGACY_TASK_REF,
            task_identity_for_stored_ref,
        )

        try:
            parent = task_identity_for_stored_ref(
                paths,
                task_id=task.parent_task_id or "",
                task_uuid=task.parent_task_uuid,
            )
        except LaunchError as exc:
            if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
                raise
        else:
            task = replace(
                task,
                parent_task_id=parent.task_id,
                parent_task_uuid=str(parent.task_uuid),
            )
    return task


def list_introductions_from_paths(
    paths: TaskledgerStoragePaths,
) -> list[IntroductionRecord]:
    """List introduction records from resolved storage paths.

    Effects:
    filesystem-read
    """
    return sorted(
        [_load_intro(path) for path in paths.introductions_dir.glob("intro-*.md")],
        key=lambda item: item.id,
    )


def list_questions_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> list[QuestionRecord]:
    """List question records for a task from resolved paths.

    Effects:
    filesystem-read
    """
    directory = task_questions_dir(paths, task_id)
    return _list_records(
        directory,
        pattern="q-*.md",
        loader=_load_question,
        sort_key=lambda item: item.id,
    )


def list_runs_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> list[TaskRunRecord]:
    """List run records for a task from resolved paths.

    Effects:
    filesystem-read
    """
    directory = task_runs_dir(paths, task_id)
    return _list_records(
        directory, pattern="*.md", loader=_load_run, sort_key=lambda item: item.run_id
    )


def list_code_reviews_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> list[CodeReviewRecord]:
    """List code-review records for a task from resolved paths.

    Effects:
    filesystem-read
    """
    directory = task_reviews_dir(paths, task_id)
    return sorted(
        [_load_code_review(path) for path in directory.glob("review-*.md")],
        key=lambda item: item.review_id,
    )


def list_handoffs_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> list[TaskHandoffRecord]:
    """List handoff records for a task from resolved paths.

    Effects:
    filesystem-read
    """
    handoffs, errors = list_handoffs_with_errors_from_paths(paths, task_id)
    if errors:
        raise LaunchError(errors[0])
    return handoffs


def list_handoffs_with_errors_from_paths(
    paths: TaskledgerStoragePaths,
    task_id: str,
) -> tuple[list[TaskHandoffRecord], list[str]]:
    """List readable handoffs and retain parse errors for diagnostics.

    Effects:
    filesystem-read
    """
    handoffs_dir = task_handoffs_dir(paths, task_id)
    if not handoffs_dir.exists():
        return [], []
    result: list[TaskHandoffRecord] = []
    errors: list[str] = []
    for md_file in handoffs_dir.glob("*.md"):
        try:
            metadata, _ = read_markdown_front_matter(md_file)
            metadata = dict(metadata)
            metadata["context_body"] = ""
            handoff = TaskHandoffRecord.from_dict(metadata)
            result.append(handoff)
        except Exception as exc:  # noqa: BLE001
            label = relative_path_label(paths.workspace_root, md_file)
            errors.append(f"Malformed handoff record {label}: {exc}")
    return sorted(result, key=lambda handoff: handoff.created_at), errors


def _list_records(
    directory: Path,
    *,
    pattern: str,
    loader: Callable[[Path], T],
    sort_key: Callable[[T], Any] | None = None,
) -> list[T]:
    """Generic sidecar record enumerator: list files matching *pattern*, load, sort."""
    if not directory.exists():
        return []
    records: list[T] = []
    for path in sorted(directory.glob(pattern)):
        try:
            records.append(loader(path))
        except LaunchError as exc:
            logging.getLogger(__name__).warning(
                "Skipping malformed record %s: %s", path, exc
            )
    if sort_key is not None:
        records.sort(key=sort_key)
    return records


def _load_intro(path: Path) -> IntroductionRecord:
    return _load_record(path, IntroductionRecord.from_dict)


def _load_question(path: Path) -> QuestionRecord:
    return _load_record(path, QuestionRecord.from_dict)


def _load_run(path: Path) -> TaskRunRecord:
    return _load_record(path, TaskRunRecord.from_dict)


def _load_code_review(path: Path) -> CodeReviewRecord:
    return _load_record(path, CodeReviewRecord.from_dict)
