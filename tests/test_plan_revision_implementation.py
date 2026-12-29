from __future__ import annotations

from pathlib import Path

import pytest

from taskledger.api.plans import approve_plan, propose_plan, revise_plan
from taskledger.api.task_runs import start_implementation
from taskledger.api.tasks import set_todo_done
from taskledger.domain.actor import ActorRef
from taskledger.errors import LaunchError
from taskledger.storage.task_sidecars import load_todos
from taskledger.storage.task_store import resolve_run, resolve_task
from tests.support.builders import create_approved_task, init_workspace

PLAN_V1 = """---
goal: Complete the original implementation scope.
acceptance_criteria:
  - id: ac-0001
    text: Both planned work items remain accurately represented.
    mandatory: true
todos:
  - id: plan-todo-0001
    text: Complete first implementation item.
    mandatory: true
    validation_hint: pytest tests/test_plan_revision_implementation.py
  - id: plan-todo-0002
    text: Complete remaining implementation.
    mandatory: true
    validation_hint: pytest tests/test_plan_revision_implementation.py
---

# Original implementation plan

Complete the initial scope while retaining durable todo evidence.
"""

PLAN_V2 = """---
goal: Complete the revised implementation scope.
acceptance_criteria:
  - id: ac-0001
    text: Both planned work items remain accurately represented.
    mandatory: true
todos:
  - id: plan-todo-0001
    text: Complete remaining implementation.
    mandatory: true
    validation_hint: pytest tests/test_plan_revision_implementation.py
  - id: plan-todo-0002
    text: Implement revised scope.
    mandatory: true
    validation_hint: pytest tests/test_plan_revision_implementation.py
---

# Revised implementation plan

Preserve unfinished work from the accepted plan and add the revised scope.
"""


def test_implementation_can_restart_planning_without_losing_todo_evidence(
    tmp_path: Path,
) -> None:
    init_workspace(tmp_path)
    task_id = create_approved_task(
        tmp_path,
        slug="revise-implementation",
        plan_text=PLAN_V1,
    )
    start_implementation(tmp_path, task_id)
    task = resolve_task(tmp_path, task_id)
    implementation_run = resolve_run(
        tmp_path,
        task_id,
        str(task.latest_implementation_run),
    )
    set_todo_done(
        tmp_path,
        task_id,
        "todo-0001",
        done=True,
        evidence="Original item completed and reviewed.",
        actor=implementation_run.actor,
        harness=implementation_run.harness,
    )

    with pytest.raises(LaunchError, match="does not own implementation lock"):
        revise_plan(
            tmp_path,
            task_id,
            actor=ActorRef(actor_type="agent", actor_name="different-agent"),
            harness=implementation_run.harness,
        )

    revised = revise_plan(
        tmp_path,
        task_id,
        actor=implementation_run.actor,
        harness=implementation_run.harness,
    )
    stopped_run = resolve_run(tmp_path, task_id, implementation_run.run_id)
    task = resolve_task(tmp_path, task_id)
    todos = load_todos(tmp_path, task_id).todos
    assert stopped_run.status == "aborted"
    assert task.status_stage == "plan_review"
    assert task.latest_implementation_run == implementation_run.run_id
    assert revised["active_stage"] == "planning"
    assert [(todo.id, todo.status, todo.evidence) for todo in todos] == [
        ("todo-0001", "done", ("Original item completed and reviewed.",)),
        ("todo-0002", "open", ()),
    ]

    with pytest.raises(LaunchError, match="approved or failed_validation state"):
        start_implementation(tmp_path, task_id)

    propose_plan(tmp_path, task_id, body=PLAN_V2)
    with pytest.raises(LaunchError, match="approved or failed_validation state"):
        start_implementation(tmp_path, task_id)

    approve_plan(
        tmp_path,
        task_id,
        version=2,
        actor_type="user",
        note="Approved revised scope.",
    )
    todos = load_todos(tmp_path, task_id).todos
    assert [(todo.id, todo.status) for todo in todos] == [
        ("todo-0001", "done"),
        ("todo-0002", "open"),
        ("todo-0003", "open"),
    ]
    assert todos[0].evidence == ("Original item completed and reviewed.",)
    assert todos[1].source_plan_id == "plan-v1"
    assert todos[2].source_plan_id == "plan-v2"

    start_implementation(tmp_path, task_id)
    task = resolve_task(tmp_path, task_id)
    new_run = resolve_run(tmp_path, task_id, str(task.latest_implementation_run))
    assert new_run.run_id != implementation_run.run_id
    assert new_run.based_on_plan_version == 2
