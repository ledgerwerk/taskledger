from pathlib import Path

from taskledger.api.tasks import show_todo
from taskledger.domain.models import PlanRecord, TaskTodo
from taskledger.services.plan_input import parse_plan_input
from taskledger.services.plan_lint import _run_lint_rules
from tests.support.builders import create_approved_task, init_workspace


def test_granularity_warnings_are_conservative() -> None:
    plan = PlanRecord(
        task_id="task-0001",
        plan_version=1,
        body="Plan",
        todos=(
            TaskTodo(
                id="todo-1",
                text="Implement sessions, jobs, connections, credentials and rendering",
                validation_hint="Run action, keyboard and connection tests.",
            ),
            TaskTodo(
                id="todo-2",
                text="Validate and persist credentials",
                validation_hint="pytest -q tests/test_credentials.py",
            ),
        ),
    )
    issues = _run_lint_rules(plan, strict=True)
    selected = [
        issue
        for issue in issues
        if issue.code in {"todo_too_broad", "todo_validation_hint_vague"}
    ]
    assert {issue.code for issue in selected} == {
        "todo_too_broad",
        "todo_validation_hint_vague",
    }
    assert all(
        issue.severity == "warning" and issue.location.startswith("plan.todos[0]")
        for issue in selected
    )


def test_criterion_refs_parse_validate_and_roundtrip(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    text = """---
acceptance_criteria:
  - id: ac-0001
    text: Works
todos:
  - text: Implement the behavior
    criterion_refs: [ac-0001]
---
Plan
"""
    parsed = parse_plan_input(tmp_path, text)
    assert not parsed.errors
    todo = parsed.todos[0]
    assert todo.criterion_refs == ("ac-0001",)
    assert TaskTodo.from_dict(todo.to_dict()).criterion_refs == ("ac-0001",)
    invalid = parse_plan_input(
        tmp_path, text.replace("criterion_refs: [ac-0001]", "criterion_refs: [ac-9999]")
    )
    assert any(issue.code == "unknown_todo_criterion_ref" for issue in invalid.errors)
    task_id = create_approved_task(
        tmp_path,
        title="Traceability",
        slug="traceability",
        plan_text=text,
        approve_note="Approved",
        allow_lint_errors=True,
    )
    assert show_todo(tmp_path, task_id, "todo-0001")["todo"]["criterion_refs"] == [
        "ac-0001"
    ]
