from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from taskledger.api.task_runs import (
    finish_implementation,
    finish_validation,
    restart_implementation,
    start_implementation,
    start_validation,
    touch_external_work,
)
from taskledger.api.tasks import cancel_task, set_todo_done
from taskledger.errors import LaunchError
from taskledger.services import external_work_tracking
from taskledger.storage.external_work import find_external_work_run, list_external_work
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.task_store import resolve_run, resolve_task
from tests.support.builders import create_approved_task, init_workspace


def _git_project(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", path.as_posix()], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            path.as_posix(),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-m",
            "initial",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    init_canonical_project_state(path, project_name=path.name, data_storage="project")
    return path


def _running_origin(tmp_path: Path, target_names: tuple[str, ...] = ("target",)):
    origin = _git_project(tmp_path / "origin")
    targets = tuple(_git_project(tmp_path / name) for name in target_names)
    init_workspace(origin)
    task_id = create_approved_task(origin, title="External work", slug="external-work")
    run = start_implementation(origin, task_id)
    return origin, targets, task_id, str(run["run_id"])


def _touch_and_change(origin: Path, target: Path, task_id: str) -> None:
    touch_external_work(origin, task_id, target)
    (target / "tracked.py").write_text("value = 1\n", encoding="utf-8")


def _complete_todo(origin: Path, task_id: str) -> None:
    set_todo_done(origin, task_id, "todo-0001", done=True, evidence="covered")


def test_unavailable_target_keeps_finish_retryable(tmp_path: Path) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    _touch_and_change(origin, target, task_id)
    _complete_todo(origin, task_id)
    unavailable = tmp_path / "target-unavailable"
    target.rename(unavailable)

    with pytest.raises(LaunchError) as error:
        finish_implementation(origin, task_id, summary="Implemented external work.")

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    assert resolve_run(origin, task_id, run_id).status == "running"
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    assert manifest.targets[0].finalization_state == "pending"

    unavailable.rename(target)
    finish_implementation(origin, task_id, summary="Implemented external work.")

    record = list_external_work(target)[0]
    assert record.status == "open"
    assert len(record.changes) == 1
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    assert manifest.targets[0].finalization_state == "acknowledged"


def test_target_write_before_ack_is_idempotent_on_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, _run_id = _running_origin(tmp_path)
    _touch_and_change(origin, target, task_id)
    _complete_todo(origin, task_id)
    original_save = external_work_tracking.save_external_work_run
    save_calls = 0

    def fail_ack(workspace_root: Path, manifest):
        nonlocal save_calls
        save_calls += 1
        if save_calls == 2:
            raise LaunchError("injected lost acknowledgement")
        return original_save(workspace_root, manifest)

    monkeypatch.setattr(external_work_tracking, "save_external_work_run", fail_ack)
    with pytest.raises(LaunchError) as error:
        finish_implementation(origin, task_id, summary="Implemented external work.")

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    assert len(list_external_work(target)[0].changes) == 1
    monkeypatch.setattr(external_work_tracking, "save_external_work_run", original_save)

    finish_implementation(origin, task_id, summary="Implemented external work.")

    record = list_external_work(target)[0]
    assert len(record.changes) == 1
    assert record.changes[0].evidence_id.startswith("scan-")


def test_cancel_marks_reachable_external_work_incomplete(tmp_path: Path) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    _touch_and_change(origin, target, task_id)

    cancel_task(origin, task_id, reason="Stop implementation.")

    record = list_external_work(target)[0]
    manifest = find_external_work_run(origin, run_id)
    assert resolve_task(origin, task_id).status_stage == "cancelled"
    assert record.status == "incomplete"
    assert len(record.changes) == 1
    assert manifest is not None
    assert manifest.cancellation_reason == "Stop implementation."
    assert manifest.cancelled_at is not None


def test_empty_touch_cleanup_can_retry_after_acknowledgement_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, _run_id = _running_origin(tmp_path)
    touch_external_work(origin, task_id, target)
    _complete_todo(origin, task_id)
    original_delete = external_work_tracking.delete_empty_external_work

    def fail_cleanup(workspace_root: Path, external_work_id: str) -> None:
        raise LaunchError("injected empty-record cleanup failure")

    monkeypatch.setattr(
        external_work_tracking, "delete_empty_external_work", fail_cleanup
    )
    with pytest.raises(LaunchError) as error:
        finish_implementation(origin, task_id, summary="No target changes.")

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    assert list_external_work(target)
    monkeypatch.setattr(
        external_work_tracking, "delete_empty_external_work", original_delete
    )

    finish_implementation(origin, task_id, summary="No target changes.")

    assert list_external_work(target) == []


def test_failure_before_target_write_keeps_retryable_intent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, _run_id = _running_origin(tmp_path)
    _touch_and_change(origin, target, task_id)
    _complete_todo(origin, task_id)
    original_finalize = external_work_tracking._finalize_target

    def fail_before_write(*args, **kwargs):
        raise LaunchError("injected failure before target write")

    monkeypatch.setattr(external_work_tracking, "_finalize_target", fail_before_write)
    with pytest.raises(LaunchError) as error:
        finish_implementation(origin, task_id, summary="Retry target finalization.")

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    assert list_external_work(target)[0].changes == ()
    monkeypatch.setattr(external_work_tracking, "_finalize_target", original_finalize)

    finish_implementation(origin, task_id, summary="Retry target finalization.")

    assert len(list_external_work(target)[0].changes) == 1


def test_retry_after_one_of_two_targets_finalized_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, targets, task_id, run_id = _running_origin(
        tmp_path, ("target-b", "target-c")
    )
    for target in targets:
        _touch_and_change(origin, target, task_id)
    _complete_todo(origin, task_id)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_roots = [
        (origin / Path(item.target_locator)).resolve() for item in manifest.targets
    ]
    failing_root = target_roots[1]
    original_finalize = external_work_tracking._finalize_target
    failed = False

    def fail_second_target(target_root: Path, *args):
        nonlocal failed
        if target_root == failing_root and not failed:
            failed = True
            raise LaunchError("injected second-target failure")
        return original_finalize(target_root, *args)

    monkeypatch.setattr(external_work_tracking, "_finalize_target", fail_second_target)
    with pytest.raises(LaunchError) as error:
        finish_implementation(origin, task_id, summary="Finalize multiple targets.")

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    states = {
        item.target_project_uuid: item.finalization_state for item in manifest.targets
    }
    assert sorted(states.values()) == ["acknowledged", "pending"]
    assert len(list_external_work(target_roots[0])[0].changes) == 1

    monkeypatch.setattr(external_work_tracking, "_finalize_target", original_finalize)
    finish_implementation(origin, task_id, summary="Finalize multiple targets.")

    assert all(len(list_external_work(target)[0].changes) == 1 for target in targets)


def test_restart_creates_new_external_attempt_linked_to_previous(
    tmp_path: Path,
) -> None:
    origin, (target,), task_id, first_run_id = _running_origin(tmp_path)
    _touch_and_change(origin, target, task_id)
    _complete_todo(origin, task_id)
    finish_implementation(origin, task_id, summary="First implementation attempt.")
    start_validation(origin, task_id)
    finish_validation(origin, task_id, result="failed", summary="Needs more work.")

    restart_implementation(origin, task_id, summary="Address validation failure.")
    second_run_id = resolve_task(origin, task_id).latest_implementation_run
    assert second_run_id is not None
    second = touch_external_work(origin, task_id, target)

    records = list_external_work(target)
    first_record = next(
        item for item in records if item.origin.implementation_run == first_run_id
    )
    second_record = next(
        item for item in records if item.origin.implementation_run == second_run_id
    )
    assert second["external_work_id"] == second_record.external_work_id
    assert second_record.external_work_id != first_record.external_work_id
    assert second_record.previous_attempt_id == first_record.external_work_id
