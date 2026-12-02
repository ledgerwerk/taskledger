import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taskledger.api.task_runs import add_change
from taskledger.api.tasks import (
    add_todo,
    next_todo,
    show_todo,
    start_todo,
)
from taskledger.cli import app
from taskledger.errors import LaunchError
from taskledger.services.navigation import next_action
from tests.support.builders import (
    create_approved_task,
    init_workspace,
)


def test_focus_lifecycle_and_navigation(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    task_id = create_approved_task(
        tmp_path,
        title="Focus",
        slug="focus",
        criteria=("Works",),
        allow_empty_todos=True,
        allow_lint_errors=True,
    )
    started = CliRunner().invoke(app, ["--root", str(tmp_path), "implement", "start"])
    assert started.exit_code == 0, started.output
    task = add_todo(tmp_path, task_id, text="First")
    assert task.todos[0].active_at is None
    add_todo(tmp_path, task_id, text="Second")
    inferred = CliRunner().invoke(
        app, ["--root", str(tmp_path), "context", "--for", "implementer"]
    )
    assert inferred.exit_code == 0, inferred.output
    assert "- focus: inferred" in inferred.output
    assert "- id: todo-0001" in inferred.output
    inferred_change = CliRunner().invoke(
        app,
        ["--root", str(tmp_path), "--json", "implement", "change", "--path", "test.py"],
    )
    assert inferred_change.exit_code == 0, inferred_change.output
    assert (
        "inferred todo todo-0001" in json.loads(inferred_change.stdout)["warnings"][0]
    )
    task = start_todo(tmp_path, task_id, "todo-0002")
    assert task.todos[1].status == "active"
    assert task.todos[1].active_at is not None
    change = add_change(
        tmp_path, task_id, path="example.py", kind="edit", summary="test"
    )
    with pytest.raises(LaunchError, match="Another todo is active"):
        add_change(
            tmp_path,
            task_id,
            path="other.py",
            kind="edit",
            summary="test",
            todo_id="todo-0001",
        )
    assert (
        change.change_id
        in show_todo(tmp_path, task_id, "todo-0002")["todo"]["change_refs"]
    )
    runner = CliRunner()
    marker = tmp_path / "must-not-exist"
    conflict = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "implement",
            "command",
            "--todo",
            "todo-0001",
            "--",
            sys.executable,
            "-c",
            f"open({str(marker)!r}, 'w').close()",
        ],
    )
    assert conflict.exit_code != 0
    assert not marker.exists()
    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "command",
            "--",
            sys.executable,
            "-c",
            "print('ok')",
        ],
    )
    assert result.exit_code == 0, result.output
    check_id = json.loads(result.stdout)["result"]["check"]["check_id"]
    assert check_id in show_todo(tmp_path, task_id, "todo-0002")["todo"]["command_refs"]
    shown = show_todo(tmp_path, task_id, "todo-0002")
    assert shown["evidence_summary"]["passing_checks"] == 1
    assert shown["evidence_summary"]["changes"] == 1
    assert next_todo(tmp_path, task_id)["next_todo_id"] == "todo-0002"
    assert next_action(tmp_path, task_id)["next_item"]["id"] == "todo-0002"
    with pytest.raises(LaunchError, match="already active"):
        start_todo(tmp_path, task_id, "todo-0001")
    result = CliRunner().invoke(
        app, ["--root", str(tmp_path), "context", "--for", "implementer"]
    )
    assert result.exit_code == 0, result.output
    assert "Focused Todo" in result.output
    assert "- focus: active" in result.output
    assert "todo-0002" in result.output
    rejected = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "todo",
            "done",
            "todo-0002",
            "--from-check",
            "check-9999",
        ],
    )
    assert rejected.exit_code != 0
    assert show_todo(tmp_path, task_id, "todo-0002")["todo"]["done"] is False
    completion = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "todo",
            "done",
            "todo-0002",
            "--from-check",
            check_id,
        ],
    )
    assert completion.exit_code == 0, completion.output
    ack = json.loads(completion.stdout)["result"]
    assert ack["execution"]["continuation_required"] is True
    assert ack["next_item"]["id"] == "todo-0001"
    assert ack["next_command"] == "taskledger todo start todo-0001"
    assert show_todo(tmp_path, task_id, "todo-0002")["todo"]["command_refs"] == (
        check_id,
    )
    with pytest.raises(LaunchError, match="not open"):
        start_todo(tmp_path, task_id, "todo-0002")
    start_todo(tmp_path, task_id, "todo-0001")
