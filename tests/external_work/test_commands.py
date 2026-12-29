from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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
from taskledger.errors import LaunchError
from taskledger.services import agent_logging
from taskledger.services.external_work_tracking import redact_external_work_output
from taskledger.storage.external_work import (
    list_external_work,
    read_external_work_artifact,
)
from taskledger.storage.init import init_canonical_project_state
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
