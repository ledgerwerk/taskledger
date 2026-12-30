from __future__ import annotations

import subprocess
from dataclasses import replace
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
from taskledger.services import external_work_tracking, workspace_snapshot
from taskledger.services.doctor_checks.external_work import (
    external_work_integrity_diagnostics,
)
from taskledger.storage.external_work import (
    find_external_work_run,
    list_external_work,
    save_external_work_run,
)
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

    def fail_ack(workspace_root: Path, manifest, **kwargs):
        nonlocal save_calls
        save_calls += 1
        if save_calls == 1:
            raise LaunchError("injected lost acknowledgement")
        return original_save(workspace_root, manifest, **kwargs)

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


def test_cancel_preserves_origin_resolution_without_target_record(
    tmp_path: Path,
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    (target / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
    external_work_tracking.resolve_external_work_target(
        origin,
        task_id,
        target_uuid,
        disposition="not-in-scope",
        reason="This run did not perform work in the target.",
    )

    cancel_task(origin, task_id, reason="Stop after external target review.")

    cancelled = find_external_work_run(origin, run_id)
    assert cancelled is not None
    assert cancelled.cancellation_reason == "Stop after external target review."
    assert cancelled.targets[0].resolution is not None
    assert list_external_work(target) == []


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


@pytest.mark.parametrize("committed", [False, True])
def test_unattributed_snapshot_delta_blocks_even_after_git_is_clean(
    tmp_path: Path, committed: bool
) -> None:
    origin, (target,), task_id, _run_id = _running_origin(tmp_path)
    changed = target / "unrelated.py"
    changed.write_text("value = 'unrelated work'\n", encoding="utf-8")
    if committed:
        subprocess.run(
            ["git", "-C", target.as_posix(), "add", "unrelated.py"],
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                target.as_posix(),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-m",
                "unrelated change",
            ],
            check=True,
            capture_output=True,
        )
    _complete_todo(origin, task_id)

    with pytest.raises(LaunchError) as error:
        finish_implementation(origin, task_id, summary="Finish origin work.")

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    target_error = error.value.details["targets"][0]
    assert target_error["source"] == "discovered"
    assert "implement external resolve" in target_error["allowed_action"]
    assert "Do not touch retroactively" in target_error["allowed_action"]
    assert list_external_work(target) == []


def test_known_unchanged_target_is_not_blocked_by_ambient_truncation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, _run_id = _running_origin(tmp_path)
    _complete_todo(origin, task_id)
    original_discovery = external_work_tracking.discover_external_projects

    def truncated_discovery(*args, **kwargs):
        kwargs["max_candidates"] = 1
        return original_discovery(*args, **kwargs)

    monkeypatch.setattr(
        external_work_tracking, "discover_external_projects", truncated_discovery
    )

    finish_implementation(origin, task_id, summary="Finish with known target.")

    assert list_external_work(target) == []


def test_truncated_discovery_rechecks_34_known_unchanged_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original_discovery = external_work_tracking.discover_external_projects

    def broad_discovery(*args, **kwargs):
        kwargs["max_candidates"] = 128
        kwargs["time_budget_seconds"] = 60
        return original_discovery(*args, **kwargs)

    monkeypatch.setattr(
        external_work_tracking, "discover_external_projects", broad_discovery
    )
    target_names = tuple(f"target-{index:02}" for index in range(34))
    origin, targets, task_id, run_id = _running_origin(tmp_path, target_names)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    assert len(manifest.targets) == 34
    before = {
        target: (
            subprocess.check_output(
                ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
            ),
            subprocess.check_output(
                ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
            ),
            (target / ".ledger" / "ledger.toml").read_bytes(),
        )
        for target in targets
    }
    _complete_todo(origin, task_id)

    def truncated_discovery(*args, **kwargs):
        kwargs["max_candidates"] = 1
        kwargs["time_budget_seconds"] = 60
        return original_discovery(*args, **kwargs)

    monkeypatch.setattr(
        external_work_tracking, "discover_external_projects", truncated_discovery
    )
    result = finish_implementation(
        origin, task_id, summary="Reconcile all known targets after truncation."
    )

    refreshed = find_external_work_run(origin, run_id)
    assert refreshed is not None
    assert all(
        target.finalization_state == "acknowledged" for target in refreshed.targets
    )
    assert any("discovery was truncated" in warning for warning in result["warnings"])
    for target in targets:
        after = (
            subprocess.check_output(
                ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
            ),
            subprocess.check_output(
                ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
            ),
            (target / ".ledger" / "ledger.toml").read_bytes(),
        )
        assert after == before[target]
        assert list_external_work(target) == []


def test_truncated_discovery_finalizes_explicit_work_in_two_targets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, targets, task_id, run_id = _running_origin(
        tmp_path, ("target-b", "target-c")
    )
    for target in targets:
        _touch_and_change(origin, target, task_id)
    _complete_todo(origin, task_id)
    original_discovery = external_work_tracking.discover_external_projects

    def truncated_discovery(*args, **kwargs):
        kwargs["max_candidates"] = 1
        kwargs["time_budget_seconds"] = 60
        return original_discovery(*args, **kwargs)

    monkeypatch.setattr(
        external_work_tracking, "discover_external_projects", truncated_discovery
    )
    finish_implementation(origin, task_id, summary="Finalize both explicit targets.")

    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    states = [target.finalization_state for target in manifest.targets]
    assert states == ["acknowledged"] * len(targets)
    for target in targets:
        records = list_external_work(target)
        assert len(records) == 1
        assert records[0].status == "open"
        assert len(records[0].changes) == 1


def test_duplicate_project_uuid_blocks_finish_for_known_target(
    tmp_path: Path,
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    duplicate = tmp_path / "duplicate-target"
    duplicate.mkdir()
    subprocess.run(["git", "init", "-q", duplicate.as_posix()], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            duplicate.as_posix(),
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
        capture_output=True,
    )
    init_canonical_project_state(
        duplicate,
        project_name="duplicate-target",
        project_uuid=target_uuid,
        data_storage="project",
    )
    target_state = (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
        ),
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
        ),
        (target / ".ledger" / "ledger.toml").read_bytes(),
    )
    _complete_todo(origin, task_id)

    with pytest.raises(LaunchError) as error:
        finish_implementation(
            origin, task_id, summary="Ambiguous target must block finish."
        )

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    assert list_external_work(target) == []
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
        ),
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
        ),
        (target / ".ledger" / "ledger.toml").read_bytes(),
    ) == target_state


def test_known_target_reconciles_when_ambient_discovery_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, _run_id = _running_origin(tmp_path)
    _touch_and_change(origin, target, task_id)
    _complete_todo(origin, task_id)

    def fail_discovery(*args, **kwargs):
        raise RuntimeError("injected ambient scan failure")

    monkeypatch.setattr(
        external_work_tracking, "discover_external_projects", fail_discovery
    )
    finish_implementation(
        origin, task_id, summary="Finish known target after scan failure."
    )

    records = list_external_work(target)
    assert len(records) == 1
    assert len(records[0].changes) == 1


def test_previous_acknowledgement_is_rechecked_before_finish(
    tmp_path: Path,
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    (target / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
    _complete_todo(origin, task_id)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    acknowledged = replace(
        manifest.targets[0], finalization_state="acknowledged", finalization_error=None
    )
    save_external_work_run(
        origin,
        replace(manifest, targets=(acknowledged,)),
        expected_manifest=manifest,
        compare_expected=True,
    )

    with pytest.raises(LaunchError) as error:
        finish_implementation(origin, task_id, summary="Recheck prior acknowledgement.")

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    refreshed = find_external_work_run(origin, run_id)
    assert refreshed is not None
    target_baseline = refreshed.targets[0]
    assert target_baseline.finalization_state == "pending"
    assert target_baseline.finalization_error is not None
    assert "explicit touch attribution" in target_baseline.finalization_error


def test_exact_command_target_ignores_ambient_truncation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), _task_id, _run_id = _running_origin(tmp_path)
    original_discovery = external_work_tracking.discover_external_projects

    def truncated_discovery(*args, **kwargs):
        return replace(original_discovery(*args, **kwargs), truncated=True)

    monkeypatch.setattr(
        external_work_tracking, "discover_external_projects", truncated_discovery
    )
    candidate = external_work_tracking.resolve_external_command_target(origin, target)

    assert candidate is not None
    assert candidate.root == target


def test_exact_command_target_still_rejects_identity_ambiguity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), _task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    project_uuid = manifest.targets[0].target_project_uuid
    duplicate = external_work_tracking.ExternalProjectCandidate(
        root=tmp_path / "duplicate-root",
        project_uuid=project_uuid,
        project_name="duplicate",
        status="eligible",
    )
    discovery = external_work_tracking.ExternalProjectDiscovery(
        candidates=(duplicate,), truncated=True, scanned_entries=1
    )

    def duplicate_discovery(*args, **kwargs):
        return discovery

    monkeypatch.setattr(
        external_work_tracking, "discover_external_projects", duplicate_discovery
    )

    with pytest.raises(LaunchError) as error:
        external_work_tracking.resolve_external_command_target(origin, target)

    assert error.value.code == "EXTERNAL_WORK_TARGET_AMBIGUOUS"


def test_resolving_one_target_does_not_bypass_other_pending_target(
    tmp_path: Path,
) -> None:
    origin, targets, task_id, run_id = _running_origin(
        tmp_path, ("target-a", "target-b")
    )
    first, second = targets
    (first / "unrelated.py").write_text("first = True\n", encoding="utf-8")
    (second / "unrelated.py").write_text("second = True\n", encoding="utf-8")
    first_content = (first / "unrelated.py").read_bytes()
    second_content = (second / "unrelated.py").read_bytes()
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    first_uuid = next(
        target.target_project_uuid
        for target in manifest.targets
        if target.project_name == "target-a"
    )
    external_work_tracking.resolve_external_work_target(
        origin,
        task_id,
        first_uuid,
        disposition="not-in-scope",
        reason="This run did not perform work in target-a.",
    )
    _complete_todo(origin, task_id)

    with pytest.raises(LaunchError) as error:
        finish_implementation(
            origin, task_id, summary="Second target must remain gated."
        )

    assert error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    refreshed = find_external_work_run(origin, run_id)
    assert refreshed is not None
    states = {
        target.target_project_uuid: target.finalization_state
        for target in refreshed.targets
    }
    assert states[first_uuid] == "not-in-scope"
    second_uuid = next(
        target.target_project_uuid
        for target in manifest.targets
        if target.target_project_uuid != first_uuid
    )
    assert states[second_uuid] == "pending"
    assert all(list_external_work(target) == [] for target in targets)
    assert (first / "unrelated.py").read_bytes() == first_content
    assert (second / "unrelated.py").read_bytes() == second_content


@pytest.mark.parametrize("committed", [False, True])
def test_exact_resolution_is_idempotent_and_does_not_mutate_target(
    tmp_path: Path, committed: bool
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    target_uuid = find_external_work_run(origin, run_id).targets[0].target_project_uuid
    changed = target / "unrelated.py"
    changed.write_text("value = 'outside this run'\n", encoding="utf-8")
    if committed:
        subprocess.run(
            ["git", "-C", target.as_posix(), "add", "unrelated.py"], check=True
        )
        subprocess.run(
            [
                "git",
                "-C",
                target.as_posix(),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-m",
                "unrelated change",
            ],
            check=True,
            capture_output=True,
        )
    before_head = subprocess.check_output(
        ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
    )
    before_status = subprocess.check_output(
        ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
    )
    before_registration = (target / ".ledger" / "ledger.toml").read_bytes()
    before_content = changed.read_bytes()
    request = {
        "disposition": "not-in-scope",
        "reason": "This run did not perform work in the target.",
    }

    first = external_work_tracking.resolve_external_work_target(
        origin, task_id, target_uuid, **request
    )
    second = external_work_tracking.resolve_external_work_target(
        origin, task_id, target_uuid, **request
    )

    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    decision = manifest.targets[0].resolution
    assert first["changed"] is True
    assert second["changed"] is False
    assert decision is not None
    assert second["resolution"] == decision.to_dict()
    assert manifest.targets[0].finalization_state == "not-in-scope"
    assert list_external_work(target) == []
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "rev-parse", "HEAD"], text=True
        )
        == before_head
    )
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
        )
        == before_status
    )
    assert (target / ".ledger" / "ledger.toml").read_bytes() == before_registration
    assert changed.read_bytes() == before_content
    _complete_todo(origin, task_id)
    finish_implementation(
        origin, task_id, summary="Finish with the reviewed target exclusion."
    )
    finalized = find_external_work_run(origin, run_id)
    assert finalized is not None
    assert finalized.targets[0].finalization_error is None


def test_resolution_replacement_preserves_stale_decision_history(
    tmp_path: Path,
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    (target / "first.py").write_text("first = True\n", encoding="utf-8")
    request = {
        "disposition": "not-in-scope",
        "reason": "This run did not perform work in the target.",
    }
    external_work_tracking.resolve_external_work_target(
        origin, task_id, target_uuid, **request
    )
    first_manifest = find_external_work_run(origin, run_id)
    assert first_manifest is not None
    first_decision = first_manifest.targets[0].resolution
    assert first_decision is not None
    (target / "later.py").write_text("later = True\n", encoding="utf-8")
    _complete_todo(origin, task_id)
    with pytest.raises(LaunchError) as finish_error:
        finish_implementation(
            origin, task_id, summary="Stale exclusion must block finish."
        )
    assert finish_error.value.code == "EXTERNAL_WORK_FINALIZATION_PENDING"
    assert any(
        item["code"] == "EXTERNAL_WORK_RESOLUTION_STALE"
        for item in external_work_integrity_diagnostics(origin)
    )

    with pytest.raises(LaunchError) as error:
        external_work_tracking.resolve_external_work_target(
            origin, task_id, target_uuid, **request
        )
    assert error.value.code == "EXTERNAL_WORK_RESOLUTION_STALE"

    external_work_tracking.resolve_external_work_target(
        origin, task_id, target_uuid, **request, replace_stale=True
    )
    updated = find_external_work_run(origin, run_id)
    assert updated is not None
    assert updated.targets[0].resolution_history == (first_decision,)
    assert updated.targets[0].resolution != first_decision
    finish_implementation(
        origin, task_id, summary="Finish after reviewed stale replacement."
    )
    finalized = find_external_work_run(origin, run_id)
    assert finalized is not None
    assert finalized.targets[0].finalization_error is None


def test_origin_finish_retry_preserves_resolved_target_after_snapshot_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    (target / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
    external_work_tracking.resolve_external_work_target(
        origin,
        task_id,
        target_uuid,
        disposition="not-in-scope",
        reason="This run did not perform work in the target.",
    )
    _complete_todo(origin, task_id)
    original_save = workspace_snapshot.save_workspace_snapshot_manifest

    def fail_snapshot_save(*args, **kwargs):
        raise LaunchError("injected origin snapshot save failure")

    monkeypatch.setattr(
        workspace_snapshot, "save_workspace_snapshot_manifest", fail_snapshot_save
    )
    with pytest.raises(LaunchError, match="injected origin snapshot save failure"):
        finish_implementation(
            origin, task_id, summary="Retry after origin snapshot failure."
        )

    reconciled = find_external_work_run(origin, run_id)
    assert reconciled is not None
    decision = reconciled.targets[0].resolution
    assert decision is not None
    assert reconciled.targets[0].finalization_error is None
    assert list_external_work(target) == []

    monkeypatch.setattr(
        workspace_snapshot, "save_workspace_snapshot_manifest", original_save
    )
    finish_implementation(
        origin, task_id, summary="Retry after origin snapshot failure."
    )

    retried = find_external_work_run(origin, run_id)
    assert retried is not None
    assert retried.targets[0].resolution == decision
    assert list_external_work(target) == []


def test_resolution_rejects_wrong_task_and_finished_implementation(
    tmp_path: Path,
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    other_task = "task-9999"

    with pytest.raises(LaunchError):
        external_work_tracking.resolve_external_work_target(
            origin,
            other_task,
            target_uuid,
            disposition="not-in-scope",
            reason="No work from this run was performed in the target.",
        )

    assert find_external_work_run(origin, run_id) == manifest
    _complete_todo(origin, task_id)
    finish_implementation(
        origin, task_id, summary="Finish the correct implementation run."
    )
    with pytest.raises(LaunchError):
        external_work_tracking.resolve_external_work_target(
            origin,
            task_id,
            target_uuid,
            disposition="not-in-scope",
            reason="No work from this run was performed in the target.",
        )
    finished_manifest = find_external_work_run(origin, run_id)
    assert finished_manifest is not None
    assert finished_manifest.targets[0].finalization_state == "acknowledged"
    assert finished_manifest.targets[0].resolution is None
    assert list_external_work(target) == []


def test_explicit_target_cannot_be_excluded(tmp_path: Path) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    touch_external_work(origin, task_id, target)

    with pytest.raises(LaunchError) as error:
        external_work_tracking.resolve_external_work_target(
            origin,
            task_id,
            manifest.targets[0].target_project_uuid,
            disposition="not-in-scope",
            reason="Unrelated work.",
        )

    assert error.value.code == "EXTERNAL_WORK_RESOLUTION_UNSAFE"
    assert list_external_work(target)


def test_resolution_compare_and_save_rejects_concurrent_manifest_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    (target / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
    original_save = external_work_tracking.save_external_work_run

    def concurrent_update(workspace_root: Path, updated, **kwargs):
        expected = kwargs["expected_manifest"]
        concurrent_target = replace(
            expected.targets[0], finalization_error="concurrent update"
        )
        concurrent = replace(expected, targets=(concurrent_target,))
        original_save(workspace_root, concurrent)
        return original_save(workspace_root, updated, **kwargs)

    monkeypatch.setattr(
        external_work_tracking, "save_external_work_run", concurrent_update
    )
    with pytest.raises(LaunchError) as error:
        external_work_tracking.resolve_external_work_target(
            origin,
            task_id,
            target_uuid,
            disposition="not-in-scope",
            reason="Unrelated work.",
        )

    assert error.value.code == "EXTERNAL_WORK_RESOLUTION_STALE"
    stored = find_external_work_run(origin, run_id)
    assert stored is not None
    assert stored.targets[0].resolution is None
    assert stored.targets[0].finalization_error == "concurrent update"
    assert list_external_work(target) == []


def test_concurrent_touch_cannot_be_overwritten_by_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    (target / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
    original_save = external_work_tracking.save_external_work_run

    def concurrent_touch(workspace_root: Path, updated, **kwargs):
        expected = kwargs["expected_manifest"]
        touched = replace(expected.targets[0], source="explicit")
        concurrent = replace(expected, targets=(touched,))
        original_save(workspace_root, concurrent)
        return original_save(workspace_root, updated, **kwargs)

    monkeypatch.setattr(
        external_work_tracking, "save_external_work_run", concurrent_touch
    )
    with pytest.raises(LaunchError) as error:
        external_work_tracking.resolve_external_work_target(
            origin,
            task_id,
            target_uuid,
            disposition="not-in-scope",
            reason="Unrelated work.",
        )

    assert error.value.code == "EXTERNAL_WORK_RESOLUTION_STALE"
    stored = find_external_work_run(origin, run_id)
    assert stored is not None
    assert stored.targets[0].source == "explicit"
    assert stored.targets[0].resolution is None
    assert list_external_work(target) == []


def test_resolution_retry_recovers_after_atomic_save_before_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, (target,), task_id, run_id = _running_origin(tmp_path)
    manifest = find_external_work_run(origin, run_id)
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    (target / "unrelated.py").write_text("value = 1\n", encoding="utf-8")
    original_save = external_work_tracking.save_external_work_run

    def save_then_fail(workspace_root: Path, updated, **kwargs):
        original_save(workspace_root, updated, **kwargs)
        raise LaunchError("injected lost resolution acknowledgement")

    monkeypatch.setattr(
        external_work_tracking, "save_external_work_run", save_then_fail
    )
    with pytest.raises(LaunchError, match="lost resolution acknowledgement"):
        external_work_tracking.resolve_external_work_target(
            origin,
            task_id,
            target_uuid,
            disposition="not-in-scope",
            reason="Unrelated work.",
        )

    stored = find_external_work_run(origin, run_id)
    assert stored is not None
    first_decision = stored.targets[0].resolution
    assert first_decision is not None
    retry = external_work_tracking.resolve_external_work_target(
        origin,
        task_id,
        target_uuid,
        disposition="not-in-scope",
        reason="Unrelated work.",
    )
    assert retry["changed"] is False
    assert retry["resolution"] == first_decision.to_dict()
    assert list_external_work(target) == []
