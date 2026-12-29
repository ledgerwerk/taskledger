from __future__ import annotations

import re
from pathlib import Path

from taskledger.domain.external_work import ExternalWorkRecord
from taskledger.domain.release import ReleaseRecord
from taskledger.domain.run import TaskRunRecord
from taskledger.domain.task import TaskRecord
from taskledger.storage.external_work import list_external_work
from taskledger.storage.project_context import load_project_context
from taskledger.storage.task_store import (
    list_changes,
    list_checks,
    list_releases,
    list_runs,
    list_tasks,
)


def list_work_history(workspace_root: Path) -> dict[str, object]:
    """Project a deterministic local history of completed tasks and external work.

    Effects:
    filesystem-read
    """
    context = load_project_context(workspace_root)
    project_name = context.project_name or context.project_root.name
    items: list[dict[str, object]] = []
    for task in list_tasks(workspace_root):
        if task.status_stage != "done":
            continue
        items.append(_task_history_item(workspace_root, task, project_name))
    external_records = list_external_work(workspace_root)
    items.extend(_external_history_item(record) for record in external_records)
    items.sort(
        key=lambda item: (
            str(item.get("completed_at") or item["updated_at"]),
            str(item["id"]),
        ),
        reverse=True,
    )
    return {
        "kind": "work_history",
        "project": {"name": project_name, "uuid": context.project_uuid},
        "counts": {
            "tasks": sum(item["kind"] == "task" for item in items),
            "external_work": sum(item["kind"] == "external_work" for item in items),
            "total": len(items),
        },
        "items": items,
    }


def release_work_projection(
    workspace_root: Path, release: ReleaseRecord
) -> dict[str, object]:
    """Return local completed work eligible for one release boundary.

    Effects:
    filesystem-read
    """
    releases = {item.version: item for item in list_releases(workspace_root)}
    previous = releases.get(release.previous_version or "")
    lower_number = (
        _task_number(previous.boundary_task_id) if previous is not None else 0
    )
    upper_number = _task_number(release.boundary_task_id)
    lower_time = previous.created_at if previous is not None else None
    history = list_work_history(workspace_root)["items"]
    assert isinstance(history, list)
    included: list[dict[str, object]] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "task":
            task_id = item.get("task_ref")
            if not isinstance(task_id, str):
                continue
            number = _task_number(task_id)
            if lower_number < number <= upper_number:
                included.append(item)
        elif item.get("kind") == "external_work":
            if item.get("status") != "completed":
                continue
            completed_at = item.get("completed_at")
            if not isinstance(completed_at, str) or completed_at > release.created_at:
                continue
            if lower_time is not None and completed_at <= lower_time:
                continue
            included.append(item)
    included.sort(
        key=lambda item: (
            str(item.get("completed_at") or item["updated_at"]),
            str(item["id"]),
        ),
        reverse=True,
    )
    return {
        "kind": "release_work_projection",
        "release_version": release.version,
        "previous_version": release.previous_version,
        "items": included,
        "counts": {
            "tasks": sum(item.get("kind") == "task" for item in included),
            "external_work": sum(
                item.get("kind") == "external_work" for item in included
            ),
            "total": len(included),
        },
    }


def task_external_work_runs(
    workspace_root: Path, task: TaskRecord
) -> list[dict[str, object]]:
    """Return origin-side run manifests for a task without resolving targets.

    Effects:
    filesystem-read
    """
    if task.task_uuid is None:
        return []
    from taskledger.storage.external_work import list_external_work_runs

    manifests = list_external_work_runs(workspace_root)
    return [
        manifest.to_dict()
        for manifest in manifests
        if manifest.origin_task_uuid == task.task_uuid
    ]


def _task_history_item(
    workspace_root: Path, task: TaskRecord, project_name: str
) -> dict[str, object]:
    runs = list_runs(workspace_root, task.id)
    changes = list_changes(workspace_root, task.id)
    checks = list_checks(workspace_root, task.id)
    implementation = _run_by_id(runs, task.latest_implementation_run)
    validation = _run_by_id(runs, task.latest_validation_run)
    completed_at = task.closed_at or (validation.finished_at if validation else None)
    completed_at = completed_at or (
        implementation.finished_at if implementation else None
    )
    completed_at = completed_at or task.updated_at
    return {
        "kind": "task",
        "id": task.task_uuid or task.id,
        "task_ref": task.id,
        "title": task.title,
        "summary": (
            (implementation.summary if implementation is not None else None)
            or task.closure_note
            or task.description_summary
        ),
        "status": task.status_stage,
        "origin": {
            "project_name": project_name,
            "task_ref": task.id,
            "task_uuid": task.task_uuid,
        },
        "started_at": implementation.started_at
        if implementation is not None
        else task.created_at,
        "completed_at": completed_at,
        "updated_at": task.updated_at,
        "diff_stats": {
            "files_changed": len({change.path for change in changes}),
            "insertions": None,
            "deletions": None,
            "known": False,
            "raw": [change.git_diff_stat for change in changes if change.git_diff_stat],
        },
        "validation_outcome": validation.result
        if validation is not None
        else "not_run",
        "evidence_refs": {
            "changes": [change.change_id for change in changes],
            "checks": [check.check_id for check in checks],
            "artifacts": [
                artifact_ref
                for check in checks
                for artifact_ref in (
                    check.stdout_ref,
                    check.stderr_ref,
                    check.combined_ref,
                )
                if artifact_ref is not None
            ],
        },
    }


def _external_history_item(record: ExternalWorkRecord) -> dict[str, object]:
    stats_known = all(
        change.insertions is not None and change.deletions is not None
        for change in record.changes
    )
    return {
        "kind": "external_work",
        "id": record.external_work_id,
        "title": record.origin.task_title,
        "summary": record.summary,
        "status": record.status,
        "origin": {
            "project_name": record.origin.project_name,
            "task_ref": record.origin.task_alias,
            "task_uuid": record.origin.task_uuid,
            "implementation_run": record.origin.implementation_run,
        },
        "target_project_uuid": record.target_project_uuid,
        "started_at": record.started_at,
        "completed_at": record.finished_at,
        "updated_at": record.updated_at,
        "diff_stats": {
            "files_changed": len({change.path for change in record.changes}),
            "insertions": (
                sum(change.insertions or 0 for change in record.changes)
                if stats_known
                else None
            ),
            "deletions": (
                sum(change.deletions or 0 for change in record.changes)
                if stats_known
                else None
            ),
            "known": stats_known,
            "binary_files": sum(change.binary for change in record.changes),
            "renames": sum(
                change.renamed_from is not None for change in record.changes
            ),
        },
        "validation_outcome": (
            record.validation_outcome if record.validations else "not_run"
        ),
        "evidence_refs": {
            "changes": [change.evidence_id for change in record.changes],
            "commands": [command.evidence_id for command in record.commands],
            "validations": [
                validation.evidence_id for validation in record.validations
            ],
            "artifacts": [
                ref
                for ref in (
                    record.baseline_ref,
                    record.final_snapshot_ref,
                    *(command.artifact_ref for command in record.commands),
                    *(validation.artifact_ref for validation in record.validations),
                )
                if ref is not None
            ],
        },
    }


def _run_by_id(runs: list[TaskRunRecord], run_id: str | None) -> TaskRunRecord | None:
    if run_id is None:
        return None
    return next((run for run in runs if run.run_id == run_id), None)


def _task_number(task_id: str) -> int:
    match = re.fullmatch(r"task-(\d+)", task_id)
    return int(match.group(1)) if match is not None else 0
