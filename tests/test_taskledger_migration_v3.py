from __future__ import annotations

from pathlib import Path

import pytest

from taskledger.domain.actor import ActorRef
from taskledger.domain.lock import TaskLock
from taskledger.errors import LaunchError
from taskledger.migrations.hooks import create_taskledger_hooks
from taskledger.migrations.legacy_project_context import (
    legacy_taskledger_paths,
    load_legacy_project_context,
)
from taskledger.storage.locks import write_lock
from taskledger.storage.migration_quiescence import require_no_active_taskledger_locks
from tests.support.legacy_layout import init_legacy_project_state


def _active_lock(task_id: str) -> TaskLock:
    return TaskLock(
        lock_id=f"lock-{task_id}",
        task_id=task_id,
        stage="implementing",
        run_id=f"run-{task_id}",
        created_at="2026-06-04T20:35:58+00:00",
        expires_at="2099-12-31T23:59:59+00:00",
        reason="test",
        holder=ActorRef.from_dict(
            {
                "actor_type": "user",
                "actor_name": "testuser",
                "host": "localhost",
                "pid": 999999,
            }
        ),
    )


@pytest.mark.parametrize("use_hooks", [False, True])
@pytest.mark.parametrize("lock_count", [0, 2])
def test_migration_quiescence(tmp_path: Path, use_hooks: bool, lock_count: int) -> None:
    init_legacy_project_state(tmp_path)
    paths = legacy_taskledger_paths(load_legacy_project_context(tmp_path))
    for number in range(1, lock_count + 1):
        task_id = f"task-{number:03d}"
        task_dir = paths.tasks_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        write_lock(task_dir / "lock.yaml", _active_lock(task_id))

    def check() -> None:
        if use_hooks:
            callback = create_taskledger_hooks(tmp_path).quiescence_check
            assert callback is not None
            callback()
        else:
            require_no_active_taskledger_locks(tmp_path)

    if not lock_count:
        check()
        return
    with pytest.raises(LaunchError, match="migration is blocked") as exc_info:
        check()
    assert exc_info.value.code == "TASKLEDGER_STORAGE_MIGRATION_ACTIVE_LOCKS"
    assert exc_info.value.details["active_count"] == lock_count
