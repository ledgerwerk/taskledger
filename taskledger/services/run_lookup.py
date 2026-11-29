from __future__ import annotations

from pathlib import Path

from taskledger.domain.models import TaskLock, TaskRecord, TaskRunRecord
from taskledger.domain.states import EXIT_CODE_MISSING
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.storage.task_store import resolve_lock, resolve_run


def _require_run(
    workspace_root: Path,
    task: TaskRecord,
    run_id: str | None,
) -> TaskRunRecord:
    if run_id is None:
        raise _cli_error("No active run is recorded for the task.", EXIT_CODE_MISSING)
    return resolve_run(workspace_root, task.id, run_id)


def _current_lock(workspace_root: Path, task_id: str) -> TaskLock | None:
    return resolve_lock(workspace_root, task_id)
