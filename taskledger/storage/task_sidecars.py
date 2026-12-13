from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

from taskledger.domain.models import (
    DependencyRequirement,
    FileLink,
    LinkCollection,
    RequirementCollection,
    TaskTodo,
    TodoCollection,
)
from taskledger.domain.states import (
    TASKLEDGER_SCHEMA_VERSION,
    TASKLEDGER_V2_FILE_VERSION,
)
from taskledger.errors import LaunchError
from taskledger.storage.layout import (
    require_mutable_taskledger_layout,
    require_taskledger_layout,
)
from taskledger.storage.paths import TaskledgerStoragePaths
from taskledger.storage.task_paths import (
    link_markdown_path,
    requirement_markdown_path,
    task_links_dir,
    task_requirements_dir,
    task_todos_dir,
    todo_markdown_path,
)
from taskledger.storage.task_records import (
    _ensure_task_bundle,
    _link_id_from_path,
    _load_record,
    _requirement_id_from_task,
    _write_markdown_record,
)
from taskledger.storage.workspace_paths import resolve_taskledger_paths
from taskledger.timeutils import utc_now_iso


def load_todos(workspace_root: Path, task_id: str) -> TodoCollection:
    """Load a task's todos from a workspace.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    return load_todos_from_paths(paths, task_id)


def load_todos_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> TodoCollection:
    """Load a task's todos from resolved storage paths.

    Effects:
    filesystem-read
    """
    directory = task_todos_dir(paths, task_id)
    records = sorted(
        [_load_record(p, TaskTodo.from_dict) for p in directory.glob("todo-*.md")],
        key=lambda t: t.id,
    )
    return TodoCollection(task_id=task_id, todos=tuple(records))


def save_todos(workspace_root: Path, collection: TodoCollection) -> TodoCollection:
    """Persist a task's todo collection and update derived summaries.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    paths = require_taskledger_layout(workspace_root)
    _ensure_task_bundle(paths, collection.task_id)
    directory = task_todos_dir(paths, collection.task_id)
    directory.mkdir(parents=True, exist_ok=True)
    keep_ids = set()
    now = utc_now_iso()
    for todo in collection.todos:
        keep_ids.add(todo.id)
        metadata = todo.to_dict()
        metadata["task_id"] = collection.task_id
        metadata["file_version"] = TASKLEDGER_V2_FILE_VERSION
        metadata["schema_version"] = TASKLEDGER_SCHEMA_VERSION
        metadata["object_type"] = "todo"
        if "updated_at" not in metadata or metadata["updated_at"] is None:
            metadata["updated_at"] = now
        body = todo.text
        path = todo_markdown_path(paths, collection.task_id, todo.id)
        _write_markdown_record(path, metadata, body)
    # Remove stale files
    for path in directory.glob("todo-*.md"):
        if path.stem not in keep_ids:
            path.unlink()
    # Write-through sidecar index.
    try:
        from taskledger.storage.sidecar_index import update_sidecar_summary

        update_sidecar_summary(paths, collection.task_id, todos=list(collection.todos))
    except Exception:
        from taskledger.storage.indexes import mark_index_dirty

        mark_index_dirty(paths, "sidecar_index", task_id=collection.task_id)
        logging.getLogger(__name__).debug(
            "Failed to update sidecar index for %s",
            collection.task_id,
            exc_info=True,
        )
    return collection


def load_links(workspace_root: Path, task_id: str) -> LinkCollection:
    """Load a task's file links from its canonical sidecar directory.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    directory = task_links_dir(paths, task_id)
    records = sorted(
        [_load_record(p, FileLink.from_dict) for p in directory.glob("link-*.md")],
        key=lambda lk: lk.id or "",
    )
    return LinkCollection(task_id=task_id, links=tuple(records))


def save_links(workspace_root: Path, collection: LinkCollection) -> LinkCollection:
    """Persist a task's file-link collection.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    paths = require_taskledger_layout(workspace_root)
    _ensure_task_bundle(paths, collection.task_id)
    directory = task_links_dir(paths, collection.task_id)
    directory.mkdir(parents=True, exist_ok=True)
    keep_ids = set()
    now = utc_now_iso()
    for link in collection.links:
        link_id = link.id or _link_id_from_path(link.path)
        keep_ids.add(link_id)
        metadata = link.to_dict()
        metadata["id"] = link_id
        metadata["task_id"] = collection.task_id
        metadata["file_version"] = TASKLEDGER_V2_FILE_VERSION
        metadata["schema_version"] = TASKLEDGER_SCHEMA_VERSION
        metadata["object_type"] = "link"
        if metadata.get("created_at") is None:
            metadata["created_at"] = now
        if metadata.get("updated_at") is None:
            metadata["updated_at"] = now
        body = link.path
        path = link_markdown_path(paths, collection.task_id, link_id)
        _write_markdown_record(path, metadata, body)
    # Remove stale files
    for path in directory.glob("link-*.md"):
        if path.stem not in keep_ids:
            path.unlink()
    return collection


def load_requirements(workspace_root: Path, task_id: str) -> RequirementCollection:
    """Load a task's dependency requirements from a workspace.

    Effects:
    filesystem-read
    """
    return load_requirements_from_paths(
        resolve_taskledger_paths(workspace_root), task_id
    )


def load_requirements_from_paths(
    paths: TaskledgerStoragePaths, task_id: str
) -> RequirementCollection:
    """Load and resolve requirement identities from storage paths.

    Effects:
    filesystem-read
    """
    directory = task_requirements_dir(paths, task_id)
    records = sorted(
        [
            _load_record(p, DependencyRequirement.from_dict)
            for p in directory.glob("req-*.md")
        ],
        key=lambda r: r.id or "",
    )
    from taskledger.storage.task_identity import (
        AMBIGUOUS_LEGACY_TASK_REF,
        task_identity_for_stored_ref,
    )

    normalized: list[DependencyRequirement] = []
    for requirement in records:
        try:
            required = task_identity_for_stored_ref(
                paths,
                task_id=requirement.required_task_id or requirement.task_id,
                task_uuid=requirement.required_task_uuid,
            )
        except LaunchError as exc:
            if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
                raise
            normalized_requirement = requirement
        else:
            normalized_requirement = replace(
                requirement,
                task_id=required.task_id,
                required_task_id=required.task_id,
                required_task_uuid=str(required.task_uuid),
            )
        if (
            normalized_requirement.parent_task_uuid
            or normalized_requirement.parent_task_id
        ):
            try:
                parent = task_identity_for_stored_ref(
                    paths,
                    task_id=normalized_requirement.parent_task_id or "",
                    task_uuid=normalized_requirement.parent_task_uuid,
                )
            except LaunchError as exc:
                if exc.code == AMBIGUOUS_LEGACY_TASK_REF:
                    raise
            else:
                normalized_requirement = replace(
                    normalized_requirement,
                    parent_task_id=parent.task_id,
                    parent_task_uuid=str(parent.task_uuid),
                )
        normalized.append(normalized_requirement)
    return RequirementCollection(task_id=task_id, requirements=tuple(normalized))


def save_requirements(
    workspace_root: Path, collection: RequirementCollection
) -> RequirementCollection:
    """Persist a task's requirements through the workspace boundary.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    return save_requirements_from_paths(
        require_mutable_taskledger_layout(workspace_root), collection
    )


def save_requirements_from_paths(
    paths: TaskledgerStoragePaths, collection: RequirementCollection
) -> RequirementCollection:
    """Persist requirement records and replace stale files.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    _ensure_task_bundle(paths, collection.task_id)
    directory = task_requirements_dir(paths, collection.task_id)
    directory.mkdir(parents=True, exist_ok=True)
    keep_ids = set()
    now = utc_now_iso()
    for req in collection.requirements:
        req_id = req.id or _requirement_id_from_task(req.task_id)
        keep_ids.add(req_id)
        metadata = req.to_dict()
        metadata["id"] = req_id
        metadata["task_id"] = collection.task_id
        metadata["required_task_id"] = req.required_task_id or req.task_id
        metadata["file_version"] = TASKLEDGER_V2_FILE_VERSION
        metadata["schema_version"] = TASKLEDGER_SCHEMA_VERSION
        metadata["object_type"] = "requirement"
        if metadata.get("created_at") is None:
            metadata["created_at"] = now
        if metadata.get("updated_at") is None:
            metadata["updated_at"] = now
        body = (
            f"Requires {req.required_task_id or req.task_id}"
            f" to be {req.required_status}."
        )
        path = requirement_markdown_path(paths, collection.task_id, req_id)
        _write_markdown_record(path, metadata, body)
    for path in directory.glob("req-*.md"):
        if path.stem not in keep_ids:
            path.unlink()

    from taskledger.storage.indexes import (
        mark_index_dirty,
        update_dependency_index_entry,
    )

    try:
        update_dependency_index_entry(
            paths,
            collection.task_id,
            [req.required_task_id or req.task_id for req in collection.requirements],
        )
    except Exception:
        mark_index_dirty(paths, "dependencies", task_id=collection.task_id)
        logging.getLogger(__name__).debug(
            "Failed to update dependency index for %s",
            collection.task_id,
            exc_info=True,
        )
    return collection
