from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import pytest
from typer.testing import CliRunner

import taskledger.storage.external_work as external_work_storage
from taskledger.api.task_runs import (
    add_validation_check,
    finish_implementation,
    finish_validation,
    run_implementation_command,
    run_validation_command,
    start_implementation,
    start_validation,
    validation_status,
)
from taskledger.api.tasks import set_todo_done
from taskledger.cli import app
from taskledger.domain.external_work import ExternalWorkCommand, ExternalWorkValidation
from taskledger.errors import LaunchError
from taskledger.services import agent_logging, external_work_tracking
from taskledger.services.external_work_tracking import redact_external_work_output
from taskledger.storage.external_work import (
    append_external_work_command,
    append_external_work_validation,
    list_external_work,
    list_external_work_runs,
    read_external_work_artifact,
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


def _running_origin(tmp_path: Path) -> tuple[Path, Path, str]:
    origin = _git_project(tmp_path / "origin")
    target = _git_project(tmp_path / "target")
    init_workspace(origin)
    task_id = create_approved_task(origin, title="External work", slug="external-work")
    start_implementation(origin, task_id)
    return origin, target, task_id


def test_implementation_command_records_target_local_evidence(tmp_path: Path) -> None:
    origin, target, task_id = _running_origin(tmp_path)

    result = run_implementation_command(
        origin,
        task_id,
        argv=(
            sys.executable,
            "-c",
            (
                "from pathlib import Path; "
                "Path('tracked.py').write_text('value = 1\\n'); "
                "print('target-output')"
            ),
        ),
        command_cwd=target,
    )

    record = list_external_work(target)[0]
    assert result["external_target_project_uuid"] == record.target_project_uuid
    assert record.commands
    command = record.commands[0]
    assert command.cwd == "."
    assert command.exit_code == 0
    assert command.snapshot_fingerprint
    assert "target-output" in read_external_work_artifact(target, command.artifact_ref)


def test_implement_command_cli_routes_explicit_cwd(tmp_path: Path) -> None:
    origin, target, task_id = _running_origin(tmp_path)

    result = CliRunner().invoke(
        app,
        [
            "--root",
            origin.as_posix(),
            "--json",
            "implement",
            "command",
            "--task",
            task_id,
            "--cwd",
            target.as_posix(),
            "--",
            sys.executable,
            "-c",
            "print('routed')",
        ],
    )

    assert result.exit_code == 0, result.output
    assert '"external_target_project_uuid"' in result.output
    assert list_external_work(target)[0].commands


def test_managed_command_rejects_symlinked_external_target(tmp_path: Path) -> None:
    origin, target, task_id = _running_origin(tmp_path)
    alias = origin / "external-target"
    alias.symlink_to(target, target_is_directory=True)

    with pytest.raises(LaunchError) as error:
        run_implementation_command(
            origin,
            task_id,
            argv=(sys.executable, "-c", "pass"),
            command_cwd=alias,
        )

    assert error.value.code == "EXTERNAL_WORK_TARGET_NOT_ELIGIBLE"
    assert list_external_work(target) == []


@pytest.mark.parametrize("command_status", ["pending", "unknown", "recorded"])
def test_command_status_cannot_be_excluded_with_external_target(
    tmp_path: Path, command_status: Literal["pending", "unknown", "recorded"]
) -> None:
    origin, target, task_id = _running_origin(tmp_path)
    external_work_tracking.touch_external_work(origin, task_id, target)
    manifest = list_external_work_runs(origin)[0]
    target_uuid = manifest.targets[0].target_project_uuid
    record = list_external_work(target)[0]
    command = ExternalWorkCommand(
        evidence_id=f"command-{command_status}",
        timestamp="2026-12-30T12:00:00Z",
        argv=("python", "-c", "pass"),
        cwd=".",
        exit_code=0 if command_status == "recorded" else None,
        duration_ms=1,
        snapshot_fingerprint="sha256:" + "0" * 64,
        status=command_status,
    )
    before = append_external_work_command(target, record.external_work_id, command)

    with pytest.raises(LaunchError) as error:
        external_work_tracking.resolve_external_work_target(
            origin,
            task_id,
            target_uuid,
            disposition="not-in-scope",
            reason="Unrelated work.",
        )

    assert error.value.code == "EXTERNAL_WORK_RESOLUTION_UNSAFE"
    assert list_external_work(target) == [before]
    assert list_external_work_runs(origin)[0].targets[0].resolution is None


@pytest.mark.parametrize("validation_result", ["passed", "failed"])
def test_validation_attempt_cannot_be_excluded_with_external_target(
    tmp_path: Path, validation_result: Literal["passed", "failed"]
) -> None:
    origin, target, task_id = _running_origin(tmp_path)
    external_work_tracking.touch_external_work(origin, task_id, target)
    manifest = list_external_work_runs(origin)[0]
    target_uuid = manifest.targets[0].target_project_uuid
    record = list_external_work(target)[0]
    validation = ExternalWorkValidation(
        evidence_id=f"validation-{validation_result}",
        timestamp="2026-12-30T12:00:00Z",
        argv=("pytest", "-q"),
        cwd=".",
        result=validation_result,
        origin_validation_run="run-0001",
        snapshot_fingerprint="sha256:" + "0" * 64,
    )
    before = append_external_work_validation(
        target, record.external_work_id, validation
    )

    with pytest.raises(LaunchError) as error:
        external_work_tracking.resolve_external_work_target(
            origin,
            task_id,
            target_uuid,
            disposition="not-in-scope",
            reason="Unrelated work.",
        )

    assert error.value.code == "EXTERNAL_WORK_RESOLUTION_UNSAFE"
    assert list_external_work(target) == [before]
    assert list_external_work_runs(origin)[0].targets[0].resolution is None


def test_resolved_target_rejects_later_implementation_and_validation_evidence(
    tmp_path: Path,
) -> None:
    origin, target, task_id = _running_origin(tmp_path)
    manifests = list_external_work_runs(origin)
    assert len(manifests) == 1
    manifest = manifests[0]
    assert manifest is not None
    target_uuid = manifest.targets[0].target_project_uuid
    changed = target / "unrelated.py"
    changed.write_text("value = 1\n", encoding="utf-8")
    external_work_tracking.resolve_external_work_target(
        origin,
        task_id,
        target_uuid,
        disposition="not-in-scope",
        reason="This run did not perform work in the target.",
    )

    with pytest.raises(LaunchError) as implementation_error:
        run_implementation_command(
            origin,
            task_id,
            argv=(sys.executable, "-c", "raise SystemExit('must not run')"),
            command_cwd=target,
        )
    assert implementation_error.value.code == "EXTERNAL_WORK_RESOLUTION_UNSAFE"
    assert changed.read_text(encoding="utf-8") == "value = 1\n"

    set_todo_done(
        origin, task_id, "todo-0001", done=True, evidence="resolved target audited"
    )
    finish_implementation(origin, task_id, summary="Finished without target work.")
    start_validation(origin, task_id)
    (target / "later.py").write_text("later = True\n", encoding="utf-8")
    status_after_later_change = subprocess.check_output(
        ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
    )
    with pytest.raises(LaunchError) as validation_error:
        run_validation_command(
            origin,
            task_id,
            argv=(sys.executable, "-c", "raise SystemExit('must not run')"),
            command_cwd=target,
        )
    assert validation_error.value.code == "EXTERNAL_WORK_RESOLUTION_UNSAFE"
    assert list_external_work(target) == []
    assert (
        subprocess.check_output(
            ["git", "-C", target.as_posix(), "status", "--porcelain"], text=True
        )
        == status_after_later_change
    )
    task = resolve_task(origin, task_id)
    assert task.latest_implementation_run is not None
    assert task.latest_validation_run is not None
    implementation_run = resolve_run(origin, task_id, task.latest_implementation_run)
    validation_run = resolve_run(origin, task_id, task.latest_validation_run)
    issues = external_work_tracking.external_work_validation_issues(
        origin, task, implementation_run, validation_run
    )
    assert any(issue["reason"] == "not_in_scope_resolution_stale" for issue in issues)


def test_external_work_output_uses_origin_and_target_redactions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin = tmp_path / "origin"
    target = tmp_path / "target"

    def config(root: Path) -> SimpleNamespace:
        pattern = r"origin-secret=\S+" if root == origin else r"target-secret=\S+"
        return SimpleNamespace(redact_patterns=(pattern,))

    monkeypatch.setattr(agent_logging, "_load_agent_logging_config", config)

    redacted = redact_external_work_output(
        origin,
        target,
        "origin-secret=one target-secret=two visible",
    )

    assert redacted == "[REDACTED] [REDACTED] visible"


def test_changed_external_target_requires_current_validation_evidence(
    tmp_path: Path,
) -> None:
    origin, target, task_id = _running_origin(tmp_path)
    implementation = run_implementation_command(
        origin,
        task_id,
        argv=(
            sys.executable,
            "-c",
            "from pathlib import Path; Path('tracked.py').write_text('value = 1\\n')",
        ),
        command_cwd=target,
    )
    set_todo_done(origin, task_id, "todo-0001", done=True, evidence="covered")
    finish_implementation(origin, task_id, summary="Implemented external change.")
    start_validation(origin, task_id)

    failed_validation = run_validation_command(
        origin,
        task_id,
        argv=(sys.executable, "-c", "raise SystemExit(4)"),
        command_cwd=target,
    )
    assert failed_validation["exit_code"] == 4

    run_validation_command(
        origin,
        task_id,
        argv=(sys.executable, "-c", "print('target validation')"),
        command_cwd=target,
    )
    add_validation_check(
        origin,
        task_id,
        criterion_id="ac-0001",
        status="pass",
        implementation_check_refs=(implementation["check"]["check_id"],),
    )
    status = validation_status(origin, task_id)
    status_result = status["result"]
    assert status_result["external_work_validation"]["current"] is True
    record = list_external_work(target)[0]
    assert [item.result for item in record.validations[-2:]] == ["failed", "passed"]
    (target / "tracked.py").write_text("value = 2\n", encoding="utf-8")
    stale_status = validation_status(origin, task_id)["result"]
    assert stale_status["external_work_validation"]["current"] is False

    with pytest.raises(LaunchError) as error:
        finish_validation(
            origin,
            task_id,
            result="passed",
            summary="Validated external change.",
        )

    assert error.value.code == "EXTERNAL_WORK_VALIDATION_NOT_CURRENT"


def test_interrupted_target_artifact_persistence_is_not_replayed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin, target, task_id = _running_origin(tmp_path)
    original_write = external_work_storage.write_external_work_artifact

    def fail_command_artifact(
        workspace_root: Path, external_work_id: str, evidence_id: str, content: str
    ):
        if evidence_id.startswith("impl-"):
            raise LaunchError("injected target artifact write failure")
        return original_write(workspace_root, external_work_id, evidence_id, content)

    monkeypatch.setattr(
        external_work_storage, "write_external_work_artifact", fail_command_artifact
    )
    with pytest.raises(LaunchError, match="injected target artifact write failure"):
        run_implementation_command(
            origin,
            task_id,
            argv=(
                sys.executable,
                "-c",
                (
                    "from pathlib import Path; "
                    "Path('executions.txt').open('a').write('ran\\n'); "
                    "Path('tracked.py').write_text('value = 1\\n')"
                ),
            ),
            command_cwd=target,
        )

    record = list_external_work(target)[0]
    assert record.commands[0].status == "pending"
    assert (target / "executions.txt").read_text(encoding="utf-8") == "ran\n"

    set_todo_done(origin, task_id, "todo-0001", done=True, evidence="covered")
    finish_implementation(origin, task_id, summary="Recovered interrupted command.")

    record = list_external_work(target)[0]
    assert record.commands[0].status == "unknown"
    assert {change.path for change in record.changes} == {
        "executions.txt",
        "tracked.py",
    }
    assert (target / "executions.txt").read_text(encoding="utf-8") == "ran\n"

    start_validation(origin, task_id)
    add_validation_check(origin, task_id, criterion_id="ac-0001", status="pass")
    with pytest.raises(LaunchError) as error:
        finish_validation(
            origin,
            task_id,
            result="passed",
            summary="Validation still needs target evidence.",
        )
    assert error.value.code == "EXTERNAL_WORK_VALIDATION_NOT_CURRENT"
