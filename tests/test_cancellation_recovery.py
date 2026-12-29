from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from taskledger.api.task_runs import start_implementation
from taskledger.api.tasks import (
    cancel_task,
    next_action,
    repair_orphaned_planning_run,
    uncancel_task,
)
from taskledger.domain.actor import ActorRef
from taskledger.errors import LaunchError
from taskledger.services.doctor import inspect_project
from taskledger.storage.task_store import (
    load_active_task_state,
    remove_lock_from_paths,
    resolve_run,
    resolve_task,
    resolve_taskledger_paths,
    save_run,
    save_task,
    task_lock_path,
)
from tests.support.builders import create_approved_task, init_workspace

pytestmark = [pytest.mark.integration]


def _start_implementation(tmp_path: Path) -> tuple[str, str]:
    init_workspace(tmp_path)
    task_id = create_approved_task(tmp_path, slug="cancel-recovery")
    run = start_implementation(tmp_path, task_id)
    return task_id, str(run["run_id"])


def test_cancel_aborts_active_run_and_releases_lock(tmp_path: Path) -> None:
    task_id, run_id = _start_implementation(tmp_path)

    cancel_task(tmp_path, task_id, reason="Scope changed.")

    task = resolve_task(tmp_path, task_id)
    run = resolve_run(tmp_path, task_id, run_id)
    lock_path = task_lock_path(resolve_taskledger_paths(tmp_path), task_id)
    assert task.status_stage == "cancelled"
    assert run.status == "aborted"
    assert run.finished_at is not None
    assert run.summary == "Task cancelled: Scope changed."
    assert not lock_path.exists()
    assert load_active_task_state(tmp_path) is None
    action = next_action(tmp_path, task_id)
    doctor = inspect_project(tmp_path)
    assert action["action"] == "none"
    assert action["status_stage"] == "cancelled"
    assert action["execution"]["terminal"] is True
    assert doctor["run_lock_mismatches"] == []
    assert not any(
        "running run without a matching active lock" in item
        for item in doctor["errors"]
    )


def test_cancel_rejects_lock_run_mismatch_without_mutation(tmp_path: Path) -> None:
    task_id, run_id = _start_implementation(tmp_path)
    run = resolve_run(tmp_path, task_id, run_id)
    save_run(
        tmp_path,
        replace(run, status="aborted", finished_at="2026-01-01T00:00:00Z"),
    )
    lock_path = task_lock_path(resolve_taskledger_paths(tmp_path), task_id)

    with pytest.raises(LaunchError, match="lock/run mismatch"):
        cancel_task(tmp_path, task_id, reason="Scope changed.")

    assert resolve_task(tmp_path, task_id).status_stage == "implementing"
    assert lock_path.exists()


def test_cancelled_orphan_run_requires_explicit_repair_before_uncancel(
    tmp_path: Path,
) -> None:
    task_id, run_id = _start_implementation(tmp_path)
    paths = resolve_taskledger_paths(tmp_path)
    remove_lock_from_paths(paths, task_id)
    task = resolve_task(tmp_path, task_id)
    save_task(tmp_path, replace(task, status_stage="cancelled"))

    with pytest.raises(LaunchError, match="nonterminal implementation run") as exc_info:
        uncancel_task(
            tmp_path,
            task_id,
            target_stage="draft",
            reason="Resume task safely.",
            actor=ActorRef(actor_type="user", actor_name="approver"),
        )
    assert exc_info.value.taskledger_remediation == [
        (
            f"taskledger repair run --task {task_id} --run {run_id} "
            '--reason "Abandon orphaned run after task cancellation."'
        ),
    ]

    repair = repair_orphaned_planning_run(
        tmp_path,
        task_id,
        run_id=run_id,
        reason="The old cancellation left this run orphaned.",
    )
    run = resolve_run(tmp_path, task_id, run_id)
    assert repair["action"] == "abandoned_cancelled_orphan"
    assert repair["new_status"] == "aborted"
    assert run.status == "aborted"
    assert run.summary == (
        "Abandoned after task cancellation: "
        "The old cancellation left this run orphaned."
    )

    restored = uncancel_task(
        tmp_path,
        task_id,
        target_stage="draft",
        reason="Continue from a safe draft state.",
        actor=ActorRef(actor_type="user", actor_name="approver"),
    )
    assert restored["status_stage"] == "draft"


def test_next_action_and_doctor_offer_guarded_orphan_recovery_before_planning(
    tmp_path: Path,
) -> None:
    task_id, run_id = _start_implementation(tmp_path)
    paths = resolve_taskledger_paths(tmp_path)
    remove_lock_from_paths(paths, task_id)
    task = resolve_task(tmp_path, task_id)
    save_task(tmp_path, replace(task, status_stage="draft"))

    action = next_action(tmp_path, task_id)
    doctor = inspect_project(tmp_path)
    expected_command = (
        f"taskledger repair run --task {task_id} --run {run_id} "
        '--reason "Abandon orphaned implementation run before planning."'
    )
    assert action["action"] == "repair-run-state"
    assert action["next_command"] == expected_command
    mismatch = doctor["run_lock_mismatches"][0]
    assert mismatch["next_command"] == expected_command

    repair = repair_orphaned_planning_run(
        tmp_path,
        task_id,
        run_id=run_id,
        reason="The task was reopened before the orphaned run was repaired.",
    )
    assert repair["new_status"] == "aborted"
    assert next_action(tmp_path, task_id)["action"] == "plan"
