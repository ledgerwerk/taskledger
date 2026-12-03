from __future__ import annotations

import base64
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from taskledger.api.task_runs import add_change, start_implementation
from taskledger.cli import app
from taskledger.domain.models import CodeChangeRecord
from taskledger.storage.events import load_events
from taskledger.storage.frontmatter import read_markdown_front_matter
from taskledger.storage.task_store import (
    change_markdown_path,
    list_changes,
    list_runs,
    resolve_run,
    resolve_task,
    resolve_taskledger_paths,
    save_change,
    save_run,
    save_task,
    task_lock_path,
)
from tests.support.builders import create_approved_task, init_workspace
from tests.support.cli import make_runner

pytestmark = [pytest.mark.cli, pytest.mark.integration, pytest.mark.slow]


def _make_runner() -> CliRunner:
    return make_runner()


runner = _make_runner()


def _init_project(tmp_path: Path) -> None:
    init_workspace(tmp_path)


def _prepare_focused_context_task(tmp_path: Path) -> str:
    _init_project(tmp_path)
    task_id = create_approved_task(
        tmp_path,
        title="focused-contexts",
        slug="focused-contexts",
        description="Exercise focused worker contexts.",
        plan_text="""---
goal: Render focused worker contexts.
acceptance_criteria:
  - id: ac-0001
    text: Focused contexts render correctly.
todos:
  - id: todo-0001
    text: Implement the focused context feature.
    validation_hint: pytest tests/test_taskledger_v2_cli.py -q
---

# Plan

Ship focused worker contexts.
""",
        approve_note="Ready to implement.",
    )
    payload = start_implementation(tmp_path, task_id)
    run_id = str(payload["run_id"])
    add_change(
        tmp_path,
        task_id,
        path="taskledger/services/handoff.py",
        kind="edit",
        summary="Added focused worker context handling.",
    )
    return run_id


def _json(result) -> dict[str, object]:
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    return payload


def _prepare_resumable_implementation_task(tmp_path: Path) -> tuple[str, str]:
    _init_project(tmp_path)
    task_id = create_approved_task(
        tmp_path,
        title="resume-task",
        slug="resume-task",
        description="Exercise implement resume.",
        plan_text="""---
goal: Recover a running implementation.
acceptance_criteria:
  - id: ac-0001
    text: Implementation can resume safely.
todos:
  - id: todo-0001
    text: Add the resume flow.
    validation_hint: pytest tests/test_taskledger_v2_cli.py -q
---

# Plan

Recover a running implementation after its lock is broken.
""",
        approve_note="Ready to implement.",
    )
    start_payload = start_implementation(tmp_path, task_id)
    return task_id, str(start_payload["run_id"])


def _prepare_approved_task_with_orphaned_planning_run(
    tmp_path: Path,
) -> tuple[str, str]:
    _init_project(tmp_path)
    task_id = create_approved_task(
        tmp_path,
        title="orphan-plan",
        slug="orphan-plan",
        description="Exercise orphaned planning run handling.",
        plan_text="""---
goal: Repair an orphaned planning run.
acceptance_criteria:
  - id: ac-0001
    text: Orphaned planning run blocks implementation.
todos:
  - id: todo-0001
    text: Repair the orphaned planning run.
    validation_hint: pytest tests/test_taskledger_v2_cli.py -q
---

# Plan

Repair before implementation.
""",
        approve_note="Approved for implementation.",
    )
    task = resolve_task(tmp_path, task_id)
    assert task.latest_planning_run is not None
    run = resolve_run(tmp_path, task.id, task.latest_planning_run)
    save_run(tmp_path, replace(run, status="running", finished_at=None))
    return task.id, run.run_id


# specmason: req=REQ-0064 ac=AC-0703
def test_task_show_accepts_global_and_file_ref_aliases(tmp_path: Path) -> None:
    _init_project(tmp_path)
    create = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "create",
            "alias task",
            "--slug",
            "alias-task",
        ],
    )
    assert create.exit_code == 0, create.stdout

    canonical = _json(
        runner.invoke(
            app,
            ["--root", str(tmp_path), "--json", "task", "show", "task-0001"],
        )
    )
    for ref in ("tl:task-0001", "tl-task-0001", "TL-TASK-0001"):
        payload = _json(
            runner.invoke(
                app,
                ["--root", str(tmp_path), "--json", "task", "show", ref],
            )
        )
        assert payload["result"]["task"]["id"] == canonical["result"]["task"]["id"]
        assert payload["result"]["task"]["global_ref"] == "tl:task-0001"
        assert payload["result"]["task"]["file_ref"] == "tl-task-0001"


# specmason: req=REQ-0064 ac=AC-0692
def test_ref_show_and_parse_emit_resource_ref_payload(tmp_path: Path) -> None:
    _init_project(tmp_path)
    for command in ("show", "parse"):
        payload = _json(
            runner.invoke(
                app,
                ["--root", str(tmp_path), "--json", "ref", command, "TL-TASK-0001"],
            )
        )
        result = payload["result"]
        assert result["kind"] == "resource_ref"
        assert result["local_id"] == "task-0001"
        assert result["global_ref"] == "tl:task-0001"
        assert result["file_ref"] == "tl-task-0001"


# specmason: req=REQ-0064 ac=AC-0717
def test_task_record_keeps_local_id_without_global_ref_fields(tmp_path: Path) -> None:
    _init_project(tmp_path)
    create = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "create",
            "local-id-only",
            "--slug",
            "local-id-only",
        ],
    )
    assert create.exit_code == 0, create.stdout
    paths = resolve_taskledger_paths(tmp_path)
    task_dirs = list(paths.tasks_dir.iterdir())
    assert len(task_dirs) == 1
    task_md = task_dirs[0] / "task.md"
    metadata, _ = read_markdown_front_matter(task_md)
    assert metadata["id"] == "task-0001"
    assert "global_id" not in metadata
    assert "global_ref" not in metadata


# specmason: req=REQ-0064 ac=AC-0692
def test_implement_command_records_stdout_stderr_and_exit_code(
    tmp_path: Path,
) -> None:
    _prepare_focused_context_task(tmp_path)
    result = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "implement",
                "command",
                "--task",
                "focused-contexts",
                "--",
                sys.executable,
                "-c",
                "import sys;print('ok');print('err', file=sys.stderr)",
            ],
        )
    )
    command_payload = result["result"]
    assert command_payload["kind"] == "implementation_check"
    assert command_payload["exit_code"] == 0
    assert "ok" in command_payload["stdout"]
    assert "err" in command_payload["stderr"]
    assert command_payload["check"]["category"] in ("test", "other")
    assert command_payload["check"]["exit_code"] == 0


# specmason: req=REQ-0064 ac=AC-0692
def test_implement_command_mirrors_inner_exit_code_by_default(tmp_path: Path) -> None:
    _prepare_focused_context_task(tmp_path)
    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "implement",
            "command",
            "--task",
            "focused-contexts",
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(7)",
        ],
    )
    assert result.exit_code == 7


# specmason: req=REQ-0064 ac=AC-0691
def test_implement_command_allow_failure_keeps_wrapper_exit_zero(
    tmp_path: Path,
) -> None:
    _prepare_focused_context_task(tmp_path)
    raw = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "command",
            "--allow-failure",
            "--task",
            "focused-contexts",
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(7)",
        ],
    )
    assert raw.exit_code == 0, raw.stdout
    result = _json(raw)
    assert result["result"]["exit_code"] == 7


# specmason: req=REQ-0064 ac=AC-0710
def test_planning_guidance_is_recommended_then_not_repeated(tmp_path: Path) -> None:
    _init_project(tmp_path)
    config = tmp_path / ".ledger" / "taskledger" / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + "\n"
        + "[prompt_profiles.planning]\n"
        + 'profile = "balanced"\n',
        encoding="utf-8",
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "create",
                "guidance-task",
                "--description",
                "Guidance recommendation behavior.",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            ["--root", str(tmp_path), "task", "activate", "guidance-task"],
        ).exit_code
        == 0
    )
    start = runner.invoke(
        app,
        ["--root", str(tmp_path), "plan", "start", "--task", "guidance-task"],
    )
    assert start.exit_code == 0, start.stdout
    assert "Next: taskledger plan guidance" in start.stdout

    next_action = _json(
        runner.invoke(app, ["--root", str(tmp_path), "--json", "next-action"])
    )["result"]
    assert next_action["guidance_command"] == "taskledger plan guidance"
    assert next_action["template_command"] == (
        "taskledger plan template --include-guidance --file plan.md"
    )

    guidance = runner.invoke(
        app,
        ["--root", str(tmp_path), "plan", "guidance", "--task", "guidance-task"],
    )
    assert guidance.exit_code == 0, guidance.stdout

    next_after = _json(
        runner.invoke(app, ["--root", str(tmp_path), "--json", "next-action"])
    )["result"]
    assert next_after["guidance_command"] is None


def _break_task_lock(tmp_path: Path, task_ref: str = "resume-task") -> None:
    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "repair",
            "lock",
            "--task",
            task_ref,
            "--reason",
            "Recover stale implementation lock.",
        ],
    )
    assert result.exit_code == 0, result.stdout


# specmason: req=REQ-0064 ac=AC-0723
def test_v2_task_lifecycle_and_handoff(tmp_path: Path) -> None:
    _init_project(tmp_path)

    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "create",
                "Rewrite V2",
                "--slug",
                "rewrite-v2",
                "--description",
                "Rewrite taskledger to the new design.",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            ["--root", str(tmp_path), "task", "activate", "rewrite-v2"],
        ).exit_code
        == 0
    )
    assert runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "can", "plan"],
    ).stdout
    start_plan = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "plan",
                "start",
                "--task",
                "rewrite-v2",
            ],
        )
    )
    assert start_plan["result"]["status_stage"] == "draft"
    assert start_plan["result"]["active_stage"] == "planning"
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "question",
                "add",
                "--text",
                "Should exports include v2?",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "question",
                "answer",
                "q-0001",
                "--text",
                "Yes.",
            ],
        ).exit_code
        == 0
    )
    propose_plan = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "plan",
                "propose",
                "--task",
                "rewrite-v2",
                "--criterion",
                "Ship the rewrite safely.",
                "--text",
                "## Goal\n\nShip the v2 rewrite.",
            ],
        )
    )
    assert propose_plan["result"]["status_stage"] == "plan_review"
    assert propose_plan["result"]["active_stage"] is None
    review_plan = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "plan",
                "review",
                "--task",
                "rewrite-v2",
                "--version",
                "1",
            ],
        )
    )
    assert review_plan["result"]["kind"] == "plan_review"
    assert isinstance(review_plan["result"]["content"], str)
    assert isinstance(review_plan["result"]["blockers"], list)
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "plan",
                "accept",
                "--task",
                "rewrite-v2",
                "--version",
                "1",
                "--actor",
                "user",
                "--note",
                "Ready to implement.",
                "--allow-empty-todos",
                "--allow-lint-errors",
                "--reason",
                "test",
            ],
        ).exit_code
        == 0
    )
    start_impl = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "implement",
                "start",
                "--task",
                "rewrite-v2",
            ],
        )
    )
    assert start_impl["result"]["status_stage"] == "approved"
    assert start_impl["result"]["active_stage"] == "implementation"
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "implement",
                "log",
                "--task",
                "rewrite-v2",
                "--message",
                "wired new storage",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "implement",
                "change",
                "--task",
                "rewrite-v2",
                "--path",
                "taskledger/storage/task_store.py",
                "--kind",
                "edit",
                "--summary",
                "Added canonical v2 storage.",
            ],
        ).exit_code
        == 0
    )
    finish_impl = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "implement",
                "finish",
                "--task",
                "rewrite-v2",
                "--summary",
                "Implemented v2",
            ],
        )
    )
    assert finish_impl["result"]["status_stage"] == "implemented"
    assert finish_impl["result"]["active_stage"] is None
    start_validation = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "validate",
                "start",
                "--task",
                "rewrite-v2",
            ],
        )
    )
    assert start_validation["result"]["status_stage"] == "implemented"
    assert start_validation["result"]["active_stage"] == "validation"
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "validate",
                "check",
                "--task",
                "rewrite-v2",
                "--criterion",
                "ac-0001",
                "--status",
                "pass",
                "--evidence",
                "pytest -q",
            ],
        ).exit_code
        == 0
    )
    finish_validation = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "validate",
                "finish",
                "--task",
                "rewrite-v2",
                "--result",
                "passed",
                "--summary",
                "Validated v2",
            ],
        )
    )
    assert finish_validation["result"]["status_stage"] == "done"
    assert finish_validation["result"]["active_stage"] is None

    show_result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "task", "show", "--task", "rewrite-v2"],
    )
    payload = _json(show_result)
    assert payload["command"] == "task.show"
    assert payload["result"]["task"]["status_stage"] == "done"
    assert payload["result"]["task"]["active_stage"] is None
    assert payload["result"]["task"]["accepted_plan_version"] == 1
    assert payload["result"]["changes"][0]["path"] == "taskledger/storage/task_store.py"

    handoff_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "context",
            "--for",
            "validator",
        ],
    )
    assert handoff_result.exit_code == 0
    assert "Code Changes" in handoff_result.stdout
    assert "taskledger/storage/task_store.py" in handoff_result.stdout

    doctor_result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "doctor"],
    )
    doctor_payload = _json(doctor_result)
    assert doctor_payload["result"]["healthy"] is True

    reindex_result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "repair", "index"],
    )
    reindex_payload = _json(reindex_result)
    assert reindex_payload["result"]["counts"] == {
        "introductions": 0,
        "locks": 0,
        "dependencies": 1,
        "tasks": 1,
        "sidecars": 1,
    }


# specmason: req=REQ-0064 ac=AC-0698
def test_failed_validation_restarts_implementation(tmp_path: Path) -> None:
    _init_project(tmp_path)

    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "create",
                "Validation restart",
                "--slug",
                "validation-restart",
                "--description",
                "Exercise failed validation recovery.",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            ["--root", str(tmp_path), "task", "activate", "validation-restart"],
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["--root", str(tmp_path), "plan", "start"]).exit_code == 0

    plan_text = """---
goal: Exercise failed validation restart.
acceptance_criteria:
  - id: ac-0001
    text: Restarting implementation after failed validation works.
todos:
  - id: todo-0001
    text: Implement the initial version.
    validation_hint: pytest tests/test_taskledger_v2_cli.py -q
---

# Plan

Ship the initial implementation, fail validation, and restart implementation.
"""
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "plan",
                "propose",
                "--text",
                plan_text,
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "plan",
                "accept",
                "--version",
                "1",
                "--actor",
                "user",
                "--note",
                "Ready to implement.",
            ],
        ).exit_code
        == 0
    )

    start = _json(
        runner.invoke(app, ["--root", str(tmp_path), "--json", "implement", "start"])
    )
    first_implementation_run = start["result"]["run_id"]

    todo_list = _json(
        runner.invoke(app, ["--root", str(tmp_path), "--json", "todo", "list"])
    )
    todo_id = todo_list["result"]["todos"][0]["id"]
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "todo",
                "done",
                todo_id,
                "--evidence",
                "Initial implementation recorded.",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "implement",
                "finish",
                "--summary",
                "Initial implementation complete.",
            ],
        ).exit_code
        == 0
    )

    validation_start = _json(
        runner.invoke(app, ["--root", str(tmp_path), "--json", "validate", "start"])
    )
    validation_run_id = validation_start["result"]["run_id"]

    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "validate",
                "check",
                "--criterion",
                "ac-0001",
                "--status",
                "fail",
                "--evidence",
                "pytest failed",
            ],
        ).exit_code
        == 0
    )
    failed_validation = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "validate",
                "finish",
                "--result",
                "failed",
                "--summary",
                "Bug found during validation.",
            ],
        )
    )
    assert failed_validation["result"]["status_stage"] == "failed_validation"
    assert failed_validation["result"]["active_stage"] is None

    next_action = _json(
        runner.invoke(app, ["--root", str(tmp_path), "--json", "next-action"])
    )["result"]
    assert next_action["action"] == "implement-restart"
    assert (
        next_action["next_command"] == "taskledger implement restart --summary SUMMARY"
    )
    assert next_action["next_item"] == {
        "kind": "task",
        "id": "task-0001",
        "status_stage": "failed_validation",
    }
    assert next_action["commands"][0] == {
        "kind": "restart",
        "label": "Restart implementation",
        "command": "taskledger implement restart --summary SUMMARY",
        "primary": True,
    }

    can_restart = _json(
        runner.invoke(
            app,
            ["--root", str(tmp_path), "--json", "can", "implement-restart"],
        )
    )
    assert can_restart["result"]["ok"] is True

    restart = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "implement",
                "restart",
                "--summary",
                "Fix failed validation findings.",
            ],
        )
    )
    assert restart["command"] == "implement.restart"
    restart_result = restart["result"]
    assert restart_result["status_stage"] == "failed_validation"
    assert restart_result["active_stage"] == "implementation"
    assert restart_result["run_id"] != first_implementation_run
    assert restart_result["run"]["resumes_run_id"] == first_implementation_run
    assert restart_result["run"]["worklog"][:2] == [
        "Restart summary: Fix failed validation findings.",
        "Restarted after validation run run-0003 (failed).",
    ]

    validate_show = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "validate",
                "show",
                "--run",
                validation_run_id,
            ],
        )
    )
    assert validate_show["result"]["run"]["status"] == "failed"
    assert validate_show["result"]["run"]["result"] == "failed"

    task_show = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "task",
                "show",
                "--task",
                "validation-restart",
            ],
        )
    )
    assert task_show["result"]["task"]["status_stage"] == "implementing"
    assert (
        task_show["result"]["task"]["latest_implementation_run"]
        == restart_result["run_id"]
    )
    assert task_show["result"]["task"]["latest_validation_run"] == validation_run_id


# specmason: req=REQ-0064 ac=AC-0722
def test_v2_lock_break_and_expired_lock_report(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "create",
            "lock-task",
            "--description",
            "Task with a planning lock.",
        ],
    )
    runner.invoke(
        app, ["--root", str(tmp_path), "plan", "start", "--task", "lock-task"]
    )

    lock_path = task_lock_path(resolve_taskledger_paths(tmp_path), "task-0001")
    payload = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    payload["expires_at"] = "2000-01-01T00:00:00+00:00"
    lock_path.write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )

    doctor_result = runner.invoke(
        app,
        ["--root", str(tmp_path), "doctor", "locks"],
    )
    assert doctor_result.exit_code == 0
    assert "task-0001" in doctor_result.stdout

    break_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "lock",
            "--reason",
            "recover stale planning lock",
            "--task",
            "lock-task",
        ],
    )
    assert break_result.exit_code == 0
    break_payload = _json(break_result)["result"]
    run_id = str(payload["run_id"])
    assert break_payload["command"] == "repair lock"
    assert break_payload["orphaned_run"] == {
        "run_id": run_id,
        "run_type": "planning",
        "status": "running",
    }
    assert break_payload["next_commands"] == [
        (
            f"taskledger repair run --task task-0001 --run {run_id} "
            '--reason "Planning lock holder was no longer valid."'
        )
    ]
    assert not lock_path.exists()


def test_repair_lock_human_output_includes_orphan_run_recovery(
    tmp_path: Path,
) -> None:
    _init_project(tmp_path)
    create = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "create",
            "planning-lock",
            "--slug",
            "planning-lock",
            "--description",
            "Exercise run-aware lock repair output.",
        ],
    )
    assert create.exit_code == 0, create.stdout
    start = runner.invoke(
        app,
        ["--root", str(tmp_path), "plan", "start", "--task", "planning-lock"],
    )
    assert start.exit_code == 0, start.stdout

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "repair",
            "lock",
            "--task",
            "planning-lock",
            "--reason",
            "Planning lock holder was no longer valid.",
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert "matching planning run run-0001 is still marked running" in result.stdout
    assert "Finish this orphaned planning run" in result.stdout
    assert "taskledger repair run --task task-0001 --run run-0001" in result.stdout


# specmason: req=REQ-0064 ac=AC-0687
def test_doctor_human_reports_non_looping_implementation_mismatch_hint(
    tmp_path: Path,
) -> None:
    task_id, run_id = _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path, task_ref="resume-task")

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "doctor"],
    )

    assert result.exit_code == 0, result.stdout
    assert "Run/lock mismatches:" in result.stdout
    assert f"- {task_id} implementation {run_id}" in result.stdout
    assert "taskledger implement resume" in result.stdout
    assert "taskledger doctor" not in result.stdout


# specmason: req=REQ-0064 ac=AC-0688
def test_doctor_verbose_option_is_supported(tmp_path: Path) -> None:
    _init_project(tmp_path)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "doctor", "--verbose"],
    )

    assert result.exit_code == 0, result.stdout
    assert "healthy:" in result.stdout


# specmason: req=REQ-0064 ac=AC-0700
def test_implement_resume_reacquires_lock_after_break(tmp_path: Path) -> None:
    task_id, run_id = _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation after a stale lock break.",
        ],
    )
    payload = _json(result)
    resume = payload["result"]
    assert payload["command"] == "implement.resume"
    assert resume["run_id"] == run_id
    assert resume["status_stage"] == "implementing"
    assert resume["active_stage"] == "implementation"

    task_show = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "task",
                "show",
                "--task",
                "resume-task",
            ],
        )
    )
    assert task_show["result"]["task"]["id"] == task_id
    assert task_show["result"]["task"]["active_stage"] == "implementation"


# specmason: req=REQ-0064 ac=AC-0693
def test_implement_resume_does_not_create_new_run(tmp_path: Path) -> None:
    task_id, run_id = _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation after a stale lock break.",
        ],
    )
    assert result.exit_code == 0, result.stdout

    implementation_runs = [
        run for run in list_runs(tmp_path, task_id) if run.run_type == "implementation"
    ]
    assert len(implementation_runs) == 1
    assert implementation_runs[0].run_id == run_id


# specmason: req=REQ-0064 ac=AC-0700
def test_implement_resume_requires_reason(tmp_path: Path) -> None:
    _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "",
        ],
    )
    assert result.exit_code != 0
    assert "Implementation resume requires --reason." in result.stdout


# specmason: req=REQ-0064 ac=AC-0708
def test_next_action_recommends_repair_for_orphaned_planning_run(
    tmp_path: Path,
) -> None:
    _, run_id = _prepare_approved_task_with_orphaned_planning_run(tmp_path)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "next-action"],
    )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["result"]["action"] == "repair-run-state"
    assert payload["result"]["next_command"] != "taskledger implement start"
    blocker = payload["result"]["blocking"][0]
    assert blocker["running_run"]["run_id"] == run_id
    assert blocker["running_run"]["run_type"] == "planning"


# specmason: req=REQ-0064 ac=AC-0708
def test_next_action_repairs_orphaned_planning_run_before_plan_review(
    tmp_path: Path,
) -> None:
    task_id, run_id = _prepare_approved_task_with_orphaned_planning_run(tmp_path)
    task = resolve_task(tmp_path, task_id)
    save_task(
        tmp_path,
        replace(task, status_stage="plan_review", accepted_plan_version=None),
    )

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "next-action", "--task", task_id],
    )

    payload = _json(result)["result"]
    assert payload["action"] == "repair-run-state"
    assert payload["next_command"] == (
        f"taskledger repair run --task {task_id} --run {run_id} "
        '--reason "Finish orphaned planning run."'
    )
    assert payload["blocking"][0]["running_run"]["has_matching_lock"] is False
    assert payload["commands"][0]["command"] == payload["next_command"]


# specmason: req=REQ-0064 ac=AC-0682
def test_can_implement_blocker_names_orphaned_planning_run(tmp_path: Path) -> None:
    _, run_id = _prepare_approved_task_with_orphaned_planning_run(tmp_path)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "can", "implement"],
    )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["result"]["ok"] is False
    blocker = payload["result"]["blocking"][0]
    assert blocker["running_run"]["run_id"] == run_id
    assert blocker["running_run"]["run_type"] == "planning"
    assert blocker["running_run"]["has_matching_lock"] is False


# specmason: req=REQ-0064 ac=AC-0702
def test_implement_start_reports_running_run_details(tmp_path: Path) -> None:
    _, run_id = _prepare_approved_task_with_orphaned_planning_run(tmp_path)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "implement", "start"],
    )

    assert result.exit_code != 0
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "RUNNING_RUN_CONFLICT"
    details = payload["error"]["details"]
    assert details["running_run"]["run_id"] == run_id
    assert details["running_run"]["run_type"] == "planning"
    assert details["running_run"]["has_matching_lock"] is False
    assert details["suggested_command"] == "taskledger doctor"


# specmason: req=REQ-0064 ac=AC-0713
def test_repair_run_finishes_orphaned_planning_run(tmp_path: Path) -> None:
    task_id, run_id = _prepare_approved_task_with_orphaned_planning_run(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "run",
            "--task",
            task_id,
            "--run",
            run_id,
            "--reason",
            "Planning was already completed by plan approval.",
        ],
    )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["result"]["action"] == "finished_orphan_run"
    assert payload["result"]["next_command"] == (
        f"taskledger next-action --task {task_id}"
    )
    assert resolve_run(tmp_path, task_id, run_id).status == "finished"


# specmason: req=REQ-0064 ac=AC-0697
def test_implement_resume_rejects_missing_accepted_plan(tmp_path: Path) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)
    task = resolve_task(tmp_path, task_id)
    save_task(tmp_path, replace(task, accepted_plan_version=None))

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation after a stale lock break.",
        ],
    )
    assert result.exit_code != 0
    assert "Implementation resume requires an accepted plan version." in result.stdout


# specmason: req=REQ-0064 ac=AC-0699
def test_implement_resume_rejects_non_running_implementation_run(
    tmp_path: Path,
) -> None:
    task_id, run_id = _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)
    run = resolve_run(tmp_path, task_id, run_id)
    save_run(tmp_path, replace(run, status="finished"))

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation after a stale lock break.",
        ],
    )
    assert result.exit_code != 0
    assert (
        "Implementation resume requires a running implementation run." in result.stdout
    )


# specmason: req=REQ-0064 ac=AC-0698
def test_implement_resume_rejects_non_implementation_run(tmp_path: Path) -> None:
    task_id, run_id = _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)
    run = resolve_run(tmp_path, task_id, run_id)
    save_run(tmp_path, replace(run, run_type="planning"))

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation after a stale lock break.",
        ],
    )
    assert result.exit_code != 0
    assert (
        "Implementation resume requires a running implementation run." in result.stdout
    )


# specmason: req=REQ-0064 ac=AC-0696
def test_implement_resume_same_current_session_is_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, run_id = _prepare_resumable_implementation_task(tmp_path)
    session_id = "pi-session-resume-noop"
    _set_lock_harness_session(tmp_path, task_id, session_id)
    monkeypatch.setenv("TASKLEDGER_HARNESS", "pi")
    monkeypatch.setenv("TASKLEDGER_SESSION_ID", session_id)
    for name in (
        "TASKLEDGER_ACTOR_TYPE",
        "TASKLEDGER_ACTOR_NAME",
        "TASKLEDGER_ACTOR_ROLE",
        "TASKLEDGER_OWNER_PID",
        "TASKLEDGER_HARNESS_PID",
    ):
        monkeypatch.delenv(name, raising=False)

    paths = resolve_taskledger_paths(tmp_path)
    lock_path = task_lock_path(paths, task_id)
    lock_id = yaml.safe_load(lock_path.read_text())["lock_id"]
    events_before = {
        path.name: path.read_bytes() for path in paths.events_dir.glob("*.ndjson")
    }

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation.",
        ],
    )

    assert result.exit_code == 0, result.stdout
    payload = _json(result)["result"]
    assert payload["changed"] is False
    assert payload["already_active"] is True
    assert payload["run_id"] == run_id
    assert payload["lock"]["lock_id"] == lock_id
    assert payload["next_command"] == f"taskledger next-action --task {task_id}"

    human_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation.",
        ],
    )
    assert human_result.exit_code == 0, human_result.stdout
    assert "already active in this execution" in human_result.stdout
    assert "No resume or lock repair is required." in human_result.stdout
    assert f"taskledger todo next --task {task_id}" in human_result.stdout

    events_after = {
        path.name: path.read_bytes() for path in paths.events_dir.glob("*.ndjson")
    }
    assert events_after == events_before


def test_implement_resume_conflicts_with_different_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _set_lock_harness_session(tmp_path, task_id, "pi-session-owner")
    monkeypatch.setenv("TASKLEDGER_HARNESS", "pi")
    monkeypatch.setenv("TASKLEDGER_SESSION_ID", "pi-session-other")
    for name in (
        "TASKLEDGER_ACTOR_TYPE",
        "TASKLEDGER_ACTOR_NAME",
        "TASKLEDGER_ACTOR_ROLE",
        "TASKLEDGER_OWNER_PID",
        "TASKLEDGER_HARNESS_PID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TASKLEDGER_ACTOR_TYPE", "agent")
    monkeypatch.setenv("TASKLEDGER_ACTOR_NAME", "taskledger")

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation.",
        ],
    )

    assert result.exit_code != 0
    error = _json_error(result)["error"]
    assert error["details"]["diagnostics"]["classification"] == "active_same_actor"
    assert "already_active" not in error["details"]
    assert "this execution is unverified" in error["message"]


@pytest.mark.parametrize(
    ("lock_field", "value"),
    [("run_id", "run-9999"), ("stage", "planning")],
)
def test_implement_resume_requires_matching_lock_run_and_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lock_field: str,
    value: str,
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    session_id = "pi-session-mismatched-lock"
    _set_lock_harness_session(tmp_path, task_id, session_id)
    monkeypatch.setenv("TASKLEDGER_HARNESS", "pi")
    monkeypatch.setenv("TASKLEDGER_SESSION_ID", session_id)
    for name in (
        "TASKLEDGER_ACTOR_TYPE",
        "TASKLEDGER_ACTOR_NAME",
        "TASKLEDGER_ACTOR_ROLE",
        "TASKLEDGER_OWNER_PID",
        "TASKLEDGER_HARNESS_PID",
    ):
        monkeypatch.delenv(name, raising=False)

    lock_path = task_lock_path(resolve_taskledger_paths(tmp_path), task_id)
    lock_data = yaml.safe_load(lock_path.read_text())
    lock_data[lock_field] = value
    lock_path.write_text(yaml.safe_dump(lock_data, sort_keys=False))

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation.",
        ],
    )

    assert result.exit_code != 0
    error = _json_error(result)["error"]
    assert error["details"]["diagnostics"]["classification"] == (
        "active_current_execution"
    )


def test_can_implement_resume_reports_current_session_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    session_id = "pi-session-can-resume"
    _set_lock_harness_session(tmp_path, task_id, session_id)
    monkeypatch.setenv("TASKLEDGER_HARNESS", "pi")
    monkeypatch.setenv("TASKLEDGER_SESSION_ID", session_id)
    for name in (
        "TASKLEDGER_ACTOR_TYPE",
        "TASKLEDGER_ACTOR_NAME",
        "TASKLEDGER_ACTOR_ROLE",
        "TASKLEDGER_OWNER_PID",
        "TASKLEDGER_HARNESS_PID",
    ):
        monkeypatch.delenv(name, raising=False)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "can",
            "implement-resume",
            "--task",
            task_id,
        ],
    )

    assert result.exit_code == 0, result.stdout
    payload = _json(result)["result"]
    assert payload["ok"] is False
    assert "already active in this session" in payload["reason"]
    assert payload["blocking"][0]["command_hint"] == (
        f"taskledger todo next --task {task_id}"
    )


def test_implement_resume_help_distinguishes_reacquire_from_continue() -> None:
    result = runner.invoke(app, ["implement", "resume", "--help"])

    assert result.exit_code == 0, result.stdout
    assert "Reacquire an implementation lock" in result.stdout
    assert "normal continuation" in result.stdout


# specmason: req=REQ-0064 ac=AC-0695
def test_implement_resume_rejects_completed_task(tmp_path: Path) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)
    task = resolve_task(tmp_path, task_id)
    save_task(tmp_path, replace(task, status_stage="implemented"))

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation after a stale lock break.",
        ],
    )
    assert result.exit_code != 0
    assert (
        "Implementation resume requires approved or implementing state."
        in result.stdout
    )


# specmason: req=REQ-0064 ac=AC-0694
def test_implement_resume_rejects_cancelled_task(tmp_path: Path) -> None:
    _prepare_resumable_implementation_task(tmp_path)
    cancel = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "cancel",
            "--task",
            "resume-task",
            "--reason",
            "Cancelled during recovery test.",
        ],
    )
    assert cancel.exit_code == 0, cancel.stdout

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            "resume-task",
            "--reason",
            "Continue implementation after a stale lock break.",
        ],
    )
    assert result.exit_code != 0
    assert (
        "Implementation resume requires approved or implementing state."
        in result.stdout
    )


# specmason: req=REQ-0064 ac=AC-0720
def test_task_uncancel_restores_cancelled_task_to_approved(tmp_path: Path) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    cancel = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "cancel",
            "--task",
            "resume-task",
            "--reason",
            "Cancelled accidentally.",
        ],
    )
    assert cancel.exit_code == 0, cancel.stdout

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "task",
            "uncancel",
            "--task",
            "resume-task",
            "--actor",
            "agent",
            "--allow-agent-uncancel",
            "--reason",
            "User explicitly requested continuation in the harness.",
        ],
    )
    payload = _json(result)
    uncancel = payload["result"]
    assert payload["command"] == "task.uncancel"
    assert uncancel["task_id"] == task_id
    assert uncancel["status_stage"] == "approved"
    assert uncancel["active_stage"] is None

    task_show = _json(
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "--json",
                "task",
                "show",
                "--task",
                "resume-task",
            ],
        )
    )
    assert task_show["result"]["task"]["status_stage"] == "approved"


# specmason: req=REQ-0064 ac=AC-0705
def test_next_action_after_uncancel_running_implementation_recommends_resume(
    tmp_path: Path,
) -> None:
    _, run_id = _prepare_resumable_implementation_task(tmp_path)
    cancel = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "cancel",
            "--task",
            "resume-task",
            "--reason",
            "Cancelled accidentally.",
        ],
    )
    assert cancel.exit_code == 0, cancel.stdout
    uncancel = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "uncancel",
            "--task",
            "resume-task",
            "--actor",
            "agent",
            "--allow-agent-uncancel",
            "--reason",
            "User explicitly requested continuation.",
        ],
    )
    assert uncancel.exit_code == 0, uncancel.stdout

    result = runner.invoke(app, ["--root", str(tmp_path), "--json", "next-action"])
    payload = _json(result)["result"]

    assert payload["status_stage"] == "approved"
    assert payload["action"] == "implement-resume"
    assert payload["next_command"] == (
        "taskledger implement resume --task task-0001 "
        '--reason "Reacquire implementation lock for existing running run."'
    )
    assert any(
        blocker["message"] == f"Missing active implementation lock for run {run_id}."
        for blocker in payload["blocking"]
    )


# specmason: req=REQ-0064 ac=AC-0683
def test_can_implement_blocks_existing_running_run_after_uncancel(
    tmp_path: Path,
) -> None:
    _prepare_resumable_implementation_task(tmp_path)
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "cancel",
                "--task",
                "resume-task",
                "--reason",
                "Cancelled accidentally.",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "uncancel",
                "--task",
                "resume-task",
                "--actor",
                "agent",
                "--allow-agent-uncancel",
                "--reason",
                "User explicitly requested continuation.",
            ],
        ).exit_code
        == 0
    )

    result = runner.invoke(app, ["--root", str(tmp_path), "--json", "can", "implement"])
    payload = _json(result)["result"]

    assert payload["ok"] is False
    assert any(
        "running implementation run" in blocker["message"]
        and "taskledger implement resume" in blocker["command_hint"]
        for blocker in payload["blocking"]
    )


# specmason: req=REQ-0064 ac=AC-0699
def test_can_implement_resume_after_uncancel_running_implementation(
    tmp_path: Path,
) -> None:
    _prepare_resumable_implementation_task(tmp_path)
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "cancel",
                "--task",
                "resume-task",
                "--reason",
                "Cancelled accidentally.",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "uncancel",
                "--task",
                "resume-task",
                "--actor",
                "agent",
                "--allow-agent-uncancel",
                "--reason",
                "User explicitly requested continuation.",
            ],
        ).exit_code
        == 0
    )

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "can", "implement-resume"],
    )
    payload = _json(result)["result"]

    assert payload["ok"] is True
    assert payload["reason"] == "Implementation resume is ready."


# specmason: req=REQ-0064 ac=AC-0721
def test_uncancel_non_cancelled_orphan_hints_resume(tmp_path: Path) -> None:
    _prepare_resumable_implementation_task(tmp_path)
    _break_task_lock(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "task",
            "uncancel",
            "--task",
            "resume-task",
            "--actor",
            "agent",
            "--allow-agent-uncancel",
            "--reason",
            "User requested continuation.",
        ],
    )

    assert result.exit_code != 0
    payload = json.loads(result.stdout)
    assert "not cancelled" in payload["error"]["message"]
    assert any(
        "taskledger implement resume" in item
        for item in payload["error"]["remediation"]
    )


# specmason: req=REQ-0064 ac=AC-0719
def test_task_uncancel_rejects_active_stage_target(tmp_path: Path) -> None:
    _prepare_resumable_implementation_task(tmp_path)
    cancel = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "cancel",
            "--task",
            "resume-task",
            "--reason",
            "Cancelled accidentally.",
        ],
    )
    assert cancel.exit_code == 0, cancel.stdout

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "task",
            "uncancel",
            "--task",
            "resume-task",
            "--actor",
            "agent",
            "--allow-agent-uncancel",
            "--to",
            "implementing",
            "--reason",
            "User explicitly requested continuation in the harness.",
        ],
    )
    assert result.exit_code != 0
    assert "Invalid uncancel target: implementing" in result.stdout


# specmason: req=REQ-0064 ac=AC-0714
def test_repair_task_human_output_records_inspection_and_recovery_hint(
    tmp_path: Path,
) -> None:
    _prepare_resumable_implementation_task(tmp_path)
    cancel = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "cancel",
            "--task",
            "resume-task",
            "--reason",
            "Cancelled accidentally.",
        ],
    )
    assert cancel.exit_code == 0, cancel.stdout

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "repair",
            "task",
            "--task",
            "resume-task",
            "--reason",
            "Inspect recovery options.",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert "recorded repair inspection for task-0001" in result.stdout
    assert (
        "warning: Recorded a repair inspection event only; no task state was changed."
        in result.stdout
    )
    assert (
        "recovery: taskledger task uncancel "
        '--reason "Restore the task to a safe durable stage."' in result.stdout
    )


# specmason: req=REQ-0064 ac=AC-0718
def test_task_first_support_commands_are_available(tmp_path: Path) -> None:
    _init_project(tmp_path)
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "task",
                "create",
                "support-task",
                "--description",
                "Exercise task-first support commands.",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            ["--root", str(tmp_path), "task", "activate", "support-task"],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "todo",
                "add",
                "--text",
                "write docs",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            [
                "--root",
                str(tmp_path),
                "file",
                "add",
                "--path",
                "README.md",
                "--kind",
                "doc",
            ],
        ).exit_code
        == 0
    )

    todo_show = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "todo", "show", "todo-0001"],
    )
    assert _json(todo_show)["result"]["todo"]["id"] == "todo-0001"

    file_list = runner.invoke(
        app,
        ["--root", str(tmp_path), "file", "list"],
    )
    assert file_list.exit_code == 0
    assert "@README.md [doc]" in file_list.stdout


# specmason: req=REQ-0064 ac=AC-0715
def test_root_alias_uses_stable_json_envelope(tmp_path: Path) -> None:
    init_result = runner.invoke(app, ["--root", str(tmp_path), "init"])
    assert init_result.exit_code == 0

    create_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "task",
            "create",
            "root-alias-task",
            "--description",
            "Exercise the root alias.",
        ],
    )
    payload = _json(create_result)
    assert payload["command"] == "task.create"
    assert payload["result"]["slug"] == "root-alias-task"


# specmason: req=REQ-0064 ac=AC-0709
def test_plan_approval_blocks_open_questions_with_json_error(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "create",
            "question-blocked",
            "--description",
            "Approval should fail while a question is open.",
        ],
    )
    runner.invoke(
        app, ["--root", str(tmp_path), "plan", "start", "--task", "question-blocked"]
    )
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "question",
            "add",
            "--text",
            "Need one more decision?",
            "--task",
            "question-blocked",
        ],
    )
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "plan",
            "propose",
            "--task",
            "question-blocked",
            "--text",
            "## Goal\n\nAnswer the question first.\n",
        ],
    )

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "plan",
            "accept",
            "--task",
            "question-blocked",
            "--version",
            "1",
        ],
    )
    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["command"] == "plan.accept"
    assert payload["error"]["code"] == "UNAVAILABLE"


# specmason: req=REQ-0064 ac=AC-0689
def test_expired_lock_requires_explicit_break_json_error(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "create",
            "stale-lock-task",
            "--description",
            "Expired locks must be broken explicitly.",
        ],
    )
    runner.invoke(
        app, ["--root", str(tmp_path), "plan", "start", "--task", "stale-lock-task"]
    )

    lock_path = task_lock_path(resolve_taskledger_paths(tmp_path), "task-0001")
    payload = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    payload["expires_at"] = "2000-01-01T00:00:00+00:00"
    lock_path.write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "plan",
            "propose",
            "--task",
            "stale-lock-task",
            "--text",
            "## Goal\n\nDo not silently replace stale locks.\n",
        ],
    )
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "STALE_LOCK_REQUIRES_BREAK"


# specmason: req=REQ-0064 ac=AC-0685
def test_context_for_implementer_todo_renders_focused_context(tmp_path: Path) -> None:
    _prepare_focused_context_task(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "context",
            "--for",
            "implementer",
            "--todo",
            "todo-0001",
            "--format",
            "markdown",
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert "Implementation Context" in result.stdout
    assert "## Worker Role" in result.stdout
    assert "role: implementer" in result.stdout
    assert "scope: todo" in result.stdout
    assert "focused_todo: todo-0001" in result.stdout
    assert "## Focused Todo" in result.stdout
    assert "todo-0001" in result.stdout
    assert "[ ] todo-0001" not in result.stdout


# specmason: req=REQ-0064 ac=AC-0686
def test_context_for_spec_reviewer_run_renders_review_context(tmp_path: Path) -> None:
    run_id = _prepare_focused_context_task(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "context",
            "--for",
            "spec-reviewer",
            "--run",
            run_id,
            "--format",
            "markdown",
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert "Review Context" in result.stdout
    assert "role: spec-reviewer" in result.stdout
    assert "scope: run" in result.stdout
    assert f"focused_run: {run_id}" in result.stdout
    assert "## Spec Compliance Review" in result.stdout
    assert "acceptance_criteria_findings" in result.stdout
    assert "deviations_from_plan" in result.stdout


# specmason: req=REQ-0064 ac=AC-0684
def test_context_for_code_reviewer_run_renders_review_context(tmp_path: Path) -> None:
    run_id = _prepare_focused_context_task(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "context",
            "--for",
            "code-reviewer",
            "--run",
            run_id,
            "--format",
            "markdown",
        ],
    )

    assert result.exit_code == 0, result.stdout
    assert "Review Context" in result.stdout
    assert "role: code-reviewer" in result.stdout
    assert "scope: run" in result.stdout
    assert f"focused_run: {run_id}" in result.stdout
    assert "## Code Quality Review" in result.stdout
    assert "maintainability" in result.stdout
    assert "test_coverage_gaps" in result.stdout


# specmason: req=REQ-0064 ac=AC-0690
def test_handoff_create_and_show_focused_todo_snapshot(tmp_path: Path) -> None:
    _prepare_focused_context_task(tmp_path)

    create_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "handoff",
            "create",
            "--mode",
            "implementation",
            "--todo",
            "todo-0001",
        ],
    )
    payload = _json(create_result)
    assert payload["result"]["mode"] == "implementation"
    assert payload["result"]["context_for"] == "implementer"
    assert payload["result"]["scope"] == "todo"
    assert payload["result"]["todo_id"] == "todo-0001"
    assert str(payload["result"]["context_hash"]).startswith("sha256:")

    show_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "handoff",
            "show",
            "handoff-0001",
            "--format",
            "markdown",
        ],
    )
    assert show_result.exit_code == 0, show_result.stdout
    assert "Implementation Context" in show_result.stdout
    assert "## Worker Role" in show_result.stdout
    assert "## Focused Todo" in show_result.stdout
    assert "todo-0001" in show_result.stdout


# specmason: req=REQ-0064 ac=AC-0711
def test_repair_planning_command_changes_dry_run(tmp_path: Path) -> None:
    """Test repair planning-command-changes with dry-run flag."""
    _init_project(tmp_path)

    # Create task
    create_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "task",
            "create",
            "repair-test",
            "--description",
            "Test.",
        ],
    )
    assert create_result.exit_code == 0
    create_payload = _json(create_result)
    task_id = create_payload["result"]["id"]

    # Test repair with dry-run flag
    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "planning-command-changes",
            "--task",
            task_id,
            "--reason",
            "Test dry run.",
            "--dry-run",
        ],
    )

    assert result.exit_code == 0
    payload = _json(result)
    assert payload["result"]["dry_run"] is True
    assert payload["result"]["task_id"] == task_id


# specmason: req=REQ-0064 ac=AC-0712
def test_repair_planning_command_changes_requires_reason(tmp_path: Path) -> None:
    """Test repair planning-command-changes requires --reason."""
    _init_project(tmp_path)

    create_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "task",
            "create",
            "reason-test",
            "--description",
            "Test.",
        ],
    )
    assert create_result.exit_code == 0
    create_payload = _json(create_result)
    task_id = create_payload["result"]["id"]

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "planning-command-changes",
            "--task",
            task_id,
        ],
    )

    assert result.exit_code != 0
    assert "Missing option '--reason'" in result.stdout or result.exit_code == 2


def test_repair_change_runs_archives_unattributed_records(tmp_path: Path) -> None:
    _init_project(tmp_path)
    task_id = create_approved_task(
        tmp_path,
        title="change-run-reconciliation",
        slug="change-run-reconciliation",
        description="Exercise audited change-run reconciliation.",
        plan_text="""---
goal: Preserve change history with invalid run attribution.
acceptance_criteria:
  - id: ac-0001
    text: Invalid change attribution is reconciled without guessing ownership.
todos:
  - id: todo-0001
    text: Reconcile the invalid change record.
    validation_hint: pytest tests/test_taskledger_v2_cli.py -q
---

# Plan

Preserve the original change record in the audit trail.
""",
        approve_note="Approved for implementation.",
    )
    task = resolve_task(tmp_path, task_id)
    assert task.latest_planning_run is not None
    change = CodeChangeRecord(
        change_id="change-9001",
        task_id=task_id,
        implementation_run=task.latest_planning_run,
        timestamp="2026-09-12T06:04:11Z",
        kind="edit",
        path="src/example.py",
        summary="Historical change recorded against the planning run.",
    )
    save_change(tmp_path, change)
    save_task(tmp_path, replace(task, code_change_log_refs=(change.change_id,)))
    paths = resolve_taskledger_paths(tmp_path)
    record_path = change_markdown_path(paths, task_id, change.change_id)
    original_bytes = record_path.read_bytes()

    dry_run = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "change-runs",
            "--task",
            task_id,
        ],
    )
    dry_payload = _json(dry_run)["result"]
    assert dry_payload["status"] == "dry_run"
    assert [item["change_id"] for item in dry_payload["changes"]] == [change.change_id]
    assert record_path.read_bytes() == original_bytes

    stale_apply = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "change-runs",
            "--task",
            task_id,
            "--apply",
            "--plan-id",
            "stale-plan",
            "--reason",
            "Preserve the historical record.",
        ],
    )
    assert stale_apply.exit_code != 0
    assert "TASKLEDGER_REPAIR_PLAN_CHANGED" in stale_apply.stdout
    assert record_path.exists()

    apply = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "change-runs",
            "--task",
            task_id,
            "--apply",
            "--plan-id",
            str(dry_payload["plan_id"]),
            "--reason",
            "Preserve the historical record without assigning new ownership.",
        ],
    )
    result = _json(apply)["result"]
    assert result["status"] == "reconciled"
    assert result["reconciled_changes"] == [change.change_id]
    assert not record_path.exists()
    assert list_changes(tmp_path, task_id) == []
    assert resolve_task(tmp_path, task_id).code_change_log_refs == ()

    events = load_events(paths.events_dir)
    audit_event = next(
        event for event in events if event.event == "repair.change_run_reconciliation"
    )
    audit_record = audit_event.data["changes"][0]
    assert audit_event.data["reason"] == (
        "Preserve the historical record without assigning new ownership."
    )
    assert base64.b64decode(audit_record["source_record_base64"]) == original_bytes

    doctor = runner.invoke(app, ["--root", str(tmp_path), "--json", "doctor"])
    assert _json(doctor)["result"]["healthy"] is True


def test_repair_planning_command_changes_removes_v2_markdown_record(
    tmp_path: Path,
) -> None:
    _init_project(tmp_path)
    task_id = create_approved_task(
        tmp_path,
        title="planning-command-repair",
        slug="planning-command-repair",
        description="Exercise the canonical Markdown change path.",
        plan_text="""---
goal: Exercise planning command repair.
acceptance_criteria:
  - id: ac-0001
    text: Planning command change records can be removed from the change collection.
todos:
  - id: todo-0001
    text: Verify command record repair.
    validation_hint: pytest tests/test_taskledger_v2_cli.py -q
---

# Plan

Move the command record to the planning worklog.
""",
        approve_note="Approved for implementation.",
    )
    task = resolve_task(tmp_path, task_id)
    assert task.latest_planning_run is not None
    run = resolve_run(tmp_path, task_id, task.latest_planning_run)
    change = CodeChangeRecord(
        change_id="change-9002",
        task_id=task_id,
        implementation_run=run.run_id,
        timestamp="2026-09-12T06:04:11Z",
        kind="command",
        path=".",
        summary="Recorded a planning command invocation.",
    )
    save_change(tmp_path, change)
    save_task(tmp_path, replace(task, code_change_log_refs=(change.change_id,)))
    record_path = change_markdown_path(
        resolve_taskledger_paths(tmp_path), task_id, change.change_id
    )
    assert record_path.exists()

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "repair",
            "planning-command-changes",
            "--task",
            task_id,
            "--reason",
            "Move the planning command to its run worklog.",
        ],
    )
    payload = _json(result)["result"]
    assert payload["repaired_changes"] == [change.change_id]
    assert not record_path.exists()
    assert change.summary in resolve_run(tmp_path, task_id, run.run_id).worklog
    assert resolve_task(tmp_path, task_id).code_change_log_refs == ()


# specmason: req=REQ-0064 ac=AC-0716
def test_status_command_with_check_flag(tmp_path: Path) -> None:
    """Test status --check runs doctor health check."""
    _init_project(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "status",
            "--check",
        ],
    )

    assert result.exit_code == 0
    payload = _json(result)
    assert payload["result"]["health"]["checked"] is True
    assert isinstance(payload["result"]["health"]["healthy"], bool)


# specmason: req=REQ-0064 ac=AC-0717
def test_status_command_without_check_flag_fast(tmp_path: Path) -> None:
    """Test status without --check flag uses fast counts."""
    _init_project(tmp_path)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "status",
        ],
    )

    assert result.exit_code == 0
    payload = _json(result)
    assert payload["result"]["health"]["checked"] is False
    assert payload["result"]["health"]["healthy"] is None
    assert "counts" in payload["result"]
    assert isinstance(payload["result"]["counts"]["tasks"], int)


def _json_error(result) -> dict[str, object]:
    payload = json.loads(result.stdout)
    assert payload.get("ok") is False
    return payload


def _overwrite_holder_pid(
    tmp_path: Path, task_id: str, *, pid: int | None, host: str | None = None
) -> None:
    """Rewrite the active lock holder fields for diagnostics tests."""
    from taskledger.services.lock_diagnostics import current_host_name
    from taskledger.storage.task_store import resolve_taskledger_paths, task_lock_path

    paths = resolve_taskledger_paths(tmp_path)
    lock_path = task_lock_path(paths, task_id)
    data = yaml.safe_load(lock_path.read_text())
    if pid is None:
        data["holder"]["pid"] = None
    else:
        data["holder"]["pid"] = pid
    if host is not None:
        data["holder"]["host"] = host
    else:
        data["holder"]["host"] = current_host_name()
    lock_path.write_text(yaml.safe_dump(data, sort_keys=False))


def _set_lock_harness_session(tmp_path: Path, task_id: str, session_id: str) -> None:
    from taskledger.domain.actor import HarnessRef

    paths = resolve_taskledger_paths(tmp_path)
    lock_path = task_lock_path(paths, task_id)
    data = yaml.safe_load(lock_path.read_text())
    data["holder"].update(
        {
            "actor_type": "agent",
            "actor_name": "taskledger",
            "tool": "pi",
            "session_id": session_id,
            "pid": None,
            "pid_scope": "unverifiable_harness",
        }
    )
    data["harness"] = HarnessRef(
        harness_id="h-session-test",
        name="pi",
        kind="agent_harness",
        session_id=session_id,
    ).to_dict()
    lock_path.write_text(yaml.safe_dump(data, sort_keys=False))


# specmason: req=REQ-0064 ac=AC-0703
def test_lock_show_human_reports_dead_holder_pid_and_next_commands(
    tmp_path: Path,
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _overwrite_holder_pid(tmp_path, task_id, pid=999999)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "lock", "show", "--task", task_id],
    )

    assert result.exit_code == 0, result.stdout
    assert "LOCK task-0001" in result.stdout
    assert "classification: active_dead_local_process" in result.stdout
    assert "pid=999999" in result.stdout
    assert (
        "taskledger repair lock --task task-0001 --reason "
        '"Holder PID 999999 is no longer running."'
    ) in result.stdout
    assert (
        "taskledger implement resume --task task-0001 --reason "
        '"Reacquire implementation lock after stale holder repair."'
    ) in result.stdout
    # Storage and lock file paths must be surfaced so agents do not probe.
    assert "storage:" in result.stdout
    assert "lock file:" in result.stdout


# specmason: req=REQ-0064 ac=AC-0704
def test_lock_show_json_payload_includes_diagnostics_and_storage_fields(
    tmp_path: Path,
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _overwrite_holder_pid(tmp_path, task_id, pid=999999)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "lock", "show", "--task", task_id],
    )

    assert result.exit_code == 0, result.stdout
    payload = _json(result)
    result_data = payload["result"]
    diagnostics = result_data["diagnostics"]
    assert diagnostics["classification"] == "active_dead_local_process"
    assert diagnostics["holder_pid_check"] == "dead"
    assert "storage_root" in result_data
    assert "inside_workspace" in result_data
    assert isinstance(result_data["lock_file"], str)


def test_lock_show_uses_current_harness_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _set_lock_harness_session(tmp_path, task_id, "pi-session-lock-show")
    monkeypatch.setenv("TASKLEDGER_HARNESS", "pi")
    monkeypatch.setenv("TASKLEDGER_SESSION_ID", "pi-session-lock-show")
    for name in (
        "TASKLEDGER_ACTOR_TYPE",
        "TASKLEDGER_ACTOR_NAME",
        "TASKLEDGER_ACTOR_ROLE",
        "TASKLEDGER_OWNER_PID",
        "TASKLEDGER_HARNESS_PID",
    ):
        monkeypatch.delenv(name, raising=False)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "lock", "show", "--task", task_id],
    )

    assert result.exit_code == 0, result.stdout
    diagnostics = _json(result)["result"]["diagnostics"]
    assert diagnostics["classification"] == "active_current_execution"
    assert diagnostics["remediation"] == []


# specmason: req=REQ-0064 ac=AC-0701
def test_implement_resume_with_active_dead_pid_lock_explains_repair_not_expired_resume(
    tmp_path: Path,
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _overwrite_holder_pid(tmp_path, task_id, pid=999999)

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "implement",
            "resume",
            "--task",
            task_id,
            "--repair-expired-lock",
            "--reason",
            "Continue after stale holder.",
        ],
    )

    assert result.exit_code != 0
    payload = _json_error(result)
    error = payload["error"]
    message = error.get("message", "")
    assert "non-expired" in message
    assert "--repair-expired-lock only applies after the lock expires" in message
    details = error.get("details", {})
    diagnostics = details.get("diagnostics", {})
    assert diagnostics.get("classification") == "active_dead_local_process"
    remediation = error.get("remediation", [])
    assert any(
        "taskledger repair lock --task task-0001" in item for item in remediation
    )
    assert any(
        "taskledger implement resume --task task-0001" in item for item in remediation
    )


# specmason: req=REQ-0064 ac=AC-0706
def test_next_action_dead_pid_lock_routes_to_repair_lock(
    tmp_path: Path,
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _overwrite_holder_pid(tmp_path, task_id, pid=999999)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "next-action"],
    )

    assert result.exit_code == 0, result.stdout
    payload = _json(result)
    next_action = payload["result"]
    assert next_action["action"] == "repair-lock"
    lock_status = next_action["lock_status"]
    assert lock_status["classification"] == "active_dead_local_process"
    blockers = next_action["blocking"]
    lock_blockers = [
        b for b in blockers if isinstance(b, dict) and b.get("kind") == "lock"
    ]
    assert lock_blockers, blockers
    blocker_diag = lock_blockers[0].get("diagnostics", {})
    assert blocker_diag.get("classification") == "active_dead_local_process"
    assert "is no longer running" in lock_blockers[0].get("message", "")


def test_next_action_dead_planning_lock_uses_stage_aware_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskledger.services import lock_diagnostics

    monkeypatch.setattr(
        lock_diagnostics,
        "default_pid_checker",
        lambda _pid: lock_diagnostics.PID_CHECK_DEAD,
    )
    _init_project(tmp_path)
    create = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "task",
            "create",
            "planning-lock",
            "--slug",
            "planning-lock",
            "--description",
            "Exercise stage-aware lock recovery wording.",
        ],
    )
    assert create.exit_code == 0, create.stdout
    start = runner.invoke(
        app,
        ["--root", str(tmp_path), "plan", "start", "--task", "planning-lock"],
    )
    assert start.exit_code == 0, start.stdout
    task_id = resolve_task(tmp_path, "planning-lock").id
    _overwrite_holder_pid(tmp_path, task_id, pid=999999)
    lock_path = task_lock_path(resolve_taskledger_paths(tmp_path), task_id)
    lock_data = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    lock_data["holder"]["pid_scope"] = "owner"
    lock_data["holder"]["session_id"] = "other-session"
    lock_data["harness"]["session_id"] = "other-session"
    lock_path.write_text(yaml.safe_dump(lock_data, sort_keys=False), encoding="utf-8")

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "next-action", "--task", task_id],
    )

    payload = _json(result)["result"]
    assert payload["lock_status"]["classification"] == "active_dead_local_process"
    assert payload["action"] == "repair-lock"
    assert "Planning lock" in payload["reason"]
    assert "Implementation lock" not in payload["reason"]


def test_next_action_uses_current_harness_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    _set_lock_harness_session(tmp_path, task_id, "pi-session-next-action")
    monkeypatch.setenv("TASKLEDGER_HARNESS", "pi")
    monkeypatch.setenv("TASKLEDGER_SESSION_ID", "pi-session-next-action")
    for name in (
        "TASKLEDGER_ACTOR_TYPE",
        "TASKLEDGER_ACTOR_NAME",
        "TASKLEDGER_ACTOR_ROLE",
        "TASKLEDGER_OWNER_PID",
        "TASKLEDGER_HARNESS_PID",
    ):
        monkeypatch.delenv(name, raising=False)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "next-action", "--task", task_id],
    )

    assert result.exit_code == 0, result.stdout
    payload = _json(result)["result"]
    assert payload["action"] == "todo-work"
    assert payload["lock_status"]["classification"] == "active_current_execution"
    assert not payload.get("lock_warning")


# specmason: req=REQ-0064 ac=AC-0707
def test_next_action_live_lock_keeps_todo_work_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live holder PID must not be routed to repair-lock.

    We simulate a live PID by reusing the current process PID; the default
    pid checker will report it as alive.
    """
    task_id, _ = _prepare_resumable_implementation_task(tmp_path)
    import os

    _overwrite_holder_pid(tmp_path, task_id, pid=os.getpid())

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "next-action"],
    )

    assert result.exit_code == 0, result.stdout
    payload = _json(result)
    next_action = payload["result"]
    # Live lock on a different actor (no current_actor context here) must
    # NOT route to repair-lock. todo-work stays as the action.
    assert next_action["action"] != "repair-lock"
    assert "lock_status" in next_action
    classification = next_action["lock_status"]["classification"]
    assert classification in {
        "active_other_actor",
        "active_live_local_process",
        "active_same_actor",
    }
    # No repair-lock command should be the primary next_command.
    assert "repair lock" not in (next_action.get("next_command") or "")


def test_same_actor_unverified_lock_stays_actionable_without_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, run_id = _prepare_resumable_implementation_task(tmp_path)
    lock_path = task_lock_path(resolve_taskledger_paths(tmp_path), task_id)
    lock_data = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    lock_data["holder"].update(
        {
            "actor_type": "agent",
            "actor_name": "pi",
            "actor_id": None,
            "tool": "pi",
            "session_id": None,
            "harness_id": None,
            "pid": None,
            "pid_scope": "unverifiable_harness",
        }
    )
    if isinstance(lock_data.get("harness"), dict):
        lock_data["harness"]["session_id"] = None
    lock_path.write_text(yaml.safe_dump(lock_data, sort_keys=False), encoding="utf-8")
    monkeypatch.setenv("TASKLEDGER_ACTOR_TYPE", "agent")
    monkeypatch.setenv("TASKLEDGER_ACTOR_NAME", "pi")
    monkeypatch.setenv("TASKLEDGER_ACTOR_ROLE", "implementer")
    monkeypatch.setenv("TASKLEDGER_HARNESS", "pi")
    monkeypatch.delenv("TASKLEDGER_SESSION_ID", raising=False)
    monkeypatch.delenv("TASKLEDGER_OWNER_PID", raising=False)
    monkeypatch.delenv("TASKLEDGER_HARNESS_PID", raising=False)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "next-action", "--task", task_id],
    )
    payload = _json(result)["result"]
    assert payload["action"] == "todo-work"
    assert payload["lock_status"]["classification"] == "active_same_actor"
    assert payload["execution"]["continuation_required"] is True
    assert payload["execution"]["blocked_external"] is False
    assert payload["execution"]["disposition"] == "continue"
    assert payload["blocking"] == []
    assert payload["next_command"] == "taskledger todo show todo-0001"
    assert "Do not take over from another live holder" not in result.stdout
    assert "lock_warning" not in payload
    assert "continue" in payload["lock_notice"].lower()
    assert "resume" in payload["lock_notice"].lower()

    human = runner.invoke(
        app,
        ["--root", str(tmp_path), "next-action", "--task", task_id],
    )
    assert human.exit_code == 0, human.stdout
    assert "Execution: CONTINUE" in human.stdout
    assert "Resume is not required" in human.stdout

    lock_show = runner.invoke(
        app,
        ["--root", str(tmp_path), "lock", "show", "--task", task_id],
    )
    assert lock_show.exit_code == 0, lock_show.stdout
    assert (
        "This classification alone does not require resume or repair"
        in lock_show.stdout
    )

    can_resume = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "can",
            "implement-resume",
            "--task",
            task_id,
        ],
    )
    capability = _json(can_resume)["result"]
    assert capability["ok"] is False
    assert "already active" in capability["reason"].lower()
    assert any(
        blocker["kind"] == "already_active" for blocker in capability["blocking"]
    )
    assert any(
        blocker.get("command_hint") == f"taskledger next-action --task {task_id}"
        for blocker in capability["blocking"]
    )

    command = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "implement",
            "command",
            "--",
            "python",
            "-c",
            "print('ok')",
        ],
    )
    assert command.exit_code == 0, command.stdout
    assert "recorded check" in command.stdout
    assert resolve_run(tmp_path, task_id, run_id).status == "running"
