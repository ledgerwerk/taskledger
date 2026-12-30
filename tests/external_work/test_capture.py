from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from taskledger.api.locks import load_active_locks
from taskledger.api.task_runs import start_implementation, touch_external_work
from taskledger.api.tasks import resolve_active_task
from taskledger.cli import app
from taskledger.errors import LaunchError
from taskledger.services.external_work_tracking import reconcile_external_work_run
from taskledger.storage.external_work import (
    find_external_work_run,
    list_external_work,
)
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.task_store import resolve_run, resolve_task
from tests.support.builders import create_approved_task, init_workspace


def _git_project(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", path.as_posix()], check=True)
    init_canonical_project_state(path, project_name=path.name, data_storage="project")
    return path


def _running_origin(tmp_path: Path) -> tuple[Path, Path, str, str]:
    origin = _git_project(tmp_path / "origin")
    target = _git_project(tmp_path / "target")
    init_workspace(origin)
    task_id = create_approved_task(origin, title="External work", slug="external-work")
    payload = start_implementation(origin, task_id)
    return origin, target, task_id, str(payload["run_id"])


def test_implementation_start_captures_target_baseline_without_target_record(
    tmp_path: Path,
) -> None:
    origin, target, task_id, run_id = _running_origin(tmp_path)
    origin_context = init_canonical_project_state(origin)[0]

    manifest = find_external_work_run(origin, run_id)

    assert manifest is not None
    assert manifest.origin_project_uuid == origin_context.project_uuid
    assert manifest.origin_task_uuid == resolve_task(origin, task_id).task_uuid
    assert len(manifest.targets) == 1
    assert manifest.targets[0].target_locator == "../target"
    assert manifest.targets[0].source == "discovered"
    assert list_external_work(target) == []


def test_touch_is_idempotent_and_records_external_work_locally(tmp_path: Path) -> None:
    origin, target, task_id, run_id = _running_origin(tmp_path)

    first = touch_external_work(origin, task_id, Path("../target"))
    second = touch_external_work(origin, task_id, Path("../target"))

    records = list_external_work(target)
    manifest = find_external_work_run(origin, run_id)
    assert first["created"] is True
    assert second["created"] is False
    assert first["external_work_id"] == second["external_work_id"]
    assert len(records) == 1
    assert records[0].external_work_id == first["external_work_id"]
    assert manifest is not None
    assert manifest.targets[0].source == "explicit"
    assert manifest.targets[0].external_work_id == records[0].external_work_id


def test_finish_reconciliation_records_only_explicitly_touched_target_changes(
    tmp_path: Path,
) -> None:
    origin, target, task_id, run_id = _running_origin(tmp_path)
    touch_external_work(origin, task_id, Path("../target"))
    changed_file = target / "src" / "module.py"
    changed_file.parent.mkdir()
    changed_file.write_text("value = 1\nvalue += 1\n", encoding="utf-8")
    task = resolve_task(origin, task_id)
    run = resolve_run(origin, task_id, run_id)

    warnings = reconcile_external_work_run(origin, task, run)

    record = list_external_work(target)[0]
    change = next(item for item in record.changes if item.path == "src/module.py")
    assert warnings == []
    assert change.kind == "add", change
    assert change.insertions == 2
    assert change.deletions == 0
    assert record.baseline_ref is not None
    assert record.final_snapshot_ref is not None


def test_untouched_target_changes_are_reported_without_claiming_them(
    tmp_path: Path,
) -> None:
    origin, target, task_id, run_id = _running_origin(tmp_path)
    changed_file = target / "new.py"
    changed_file.write_text("value = 1\n", encoding="utf-8")
    task = resolve_task(origin, task_id)
    run = resolve_run(origin, task_id, run_id)

    warnings = reconcile_external_work_run(origin, task, run)

    assert any("without explicit touch attribution" in item for item in warnings)
    assert list_external_work(target) == []


def test_noop_touch_discards_empty_provisional_record(tmp_path: Path) -> None:
    origin, target, task_id, run_id = _running_origin(tmp_path)
    touched = touch_external_work(origin, task_id, Path("../target"))
    task = resolve_task(origin, task_id)
    run = resolve_run(origin, task_id, run_id)

    warnings = reconcile_external_work_run(origin, task, run)

    manifest = find_external_work_run(origin, run_id)
    assert warnings == []
    assert list_external_work(target) == []
    assert manifest is not None
    assert manifest.targets[0].external_work_id is None
    assert touched["external_work_id"]


def test_cli_touch_returns_machine_readable_target_identity(tmp_path: Path) -> None:
    origin, target, _task_id, _run_id = _running_origin(tmp_path)
    result = CliRunner().invoke(
        app,
        [
            "--root",
            origin.as_posix(),
            "--json",
            "implement",
            "touch",
            "--path",
            "../target",
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert '"target_project_uuid"' in result.stdout
    assert list_external_work(target)


def test_touch_rejects_uninitialized_target_without_initializing_it(
    tmp_path: Path,
) -> None:
    origin = _git_project(tmp_path / "origin")
    target = tmp_path / "uninitialized"
    target.mkdir()
    subprocess.run(["git", "init", "-q", target.as_posix()], check=True)
    init_workspace(origin)
    task_id = create_approved_task(origin, title="External work", slug="external-work")
    start_implementation(origin, task_id)

    try:
        touch_external_work(origin, task_id, Path("../uninitialized"))
    except LaunchError as exc:
        assert exc.code == "EXTERNAL_WORK_TARGET_NOT_ELIGIBLE"
    else:
        raise AssertionError("uninitialized target touch unexpectedly succeeded")

    assert not (target / ".ledger").exists()


def test_capture_preserves_destination_active_task_and_lock(tmp_path: Path) -> None:
    origin = _git_project(tmp_path / "origin")
    target = _git_project(tmp_path / "target")
    init_workspace(target)
    target_task_id = create_approved_task(
        target, title="Independent task", slug="independent-task"
    )
    start_implementation(target, target_task_id)
    target_task_before = resolve_active_task(target)
    locks_before = tuple(load_active_locks(target))
    assert locks_before

    init_workspace(origin)
    origin_task_id = create_approved_task(
        origin, title="External work", slug="external-work"
    )
    start_implementation(origin, origin_task_id)

    assert resolve_active_task(target) == target_task_before
    assert tuple(load_active_locks(target)) == locks_before
    assert list_external_work(target) == []


def test_capture_excludes_preexisting_unrelated_target_changes(
    tmp_path: Path,
) -> None:
    origin = _git_project(tmp_path / "origin")
    target = _git_project(tmp_path / "target")
    (target / "preexisting.py").write_text("value = 1\\n", encoding="utf-8")
    init_workspace(origin)
    task_id = create_approved_task(origin, title="External work", slug="external-work")
    started = start_implementation(origin, task_id)

    touch_external_work(origin, task_id, Path("../target"))
    (target / "attributable.py").write_text("value = 2\\n", encoding="utf-8")
    task = resolve_task(origin, task_id)
    run = resolve_run(origin, task_id, str(started["run_id"]))
    assert reconcile_external_work_run(origin, task, run) == []

    record = list_external_work(target)[0]
    assert [change.path for change in record.changes] == ["attributable.py"]


def test_single_project_implementation_creates_no_external_work(
    tmp_path: Path,
) -> None:
    origin = _git_project(tmp_path / "origin")
    init_workspace(origin)
    task_id = create_approved_task(origin, title="Local work", slug="local-work")
    started = start_implementation(origin, task_id)

    assert find_external_work_run(origin, str(started["run_id"])) is None
    assert list_external_work(origin) == []
