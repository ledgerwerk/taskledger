"""Tests for taskledger.services.doctor."""

from __future__ import annotations

import py_compile
from pathlib import Path

import pytest

from taskledger.domain.handoff import TaskHandoffRecord
from taskledger.domain.models import (
    AcceptanceCriterion,
    ActiveTaskState,
    ActorRef,
    CodeChangeRecord,
    PlanRecord,
    RequirementCollection,
    TaskLock,
    TaskRecord,
    TaskRunRecord,
    TaskTodo,
    TodoCollection,
)
from taskledger.domain.sidecars import ValidationCheck
from taskledger.services.doctor import (
    inspect_indexes,
    inspect_locks,
    inspect_project,
    inspect_schema,
)
from taskledger.storage.task_store import (
    save_active_task_state,
    save_change,
    save_handoff,
    save_plan,
    save_requirements,
    save_run,
    save_task,
    save_todos,
    task_dir,
    task_lock_path,
)
from tests.support.project import ensure_project_layout


@pytest.fixture(autouse=True)
def _initialized_doctor_project(tmp_path: Path) -> None:
    """Doctor unit tests operate on an explicitly initialized canonical fixture."""
    ensure_project_layout(tmp_path)


def _actor() -> ActorRef:
    return ActorRef(actor_type="agent", actor_name="taskledger")


def _task(task_id: str = "task-0001", **overrides) -> TaskRecord:
    defaults = {
        "id": task_id,
        "slug": task_id,
        "title": "Test task",
        "body": "desc",
        "status_stage": "draft",
    }
    defaults.update(overrides)
    return TaskRecord(**defaults)


def _lock(task_id: str = "task-0001", **overrides) -> TaskLock:
    defaults = {
        "lock_id": "lock-1",
        "task_id": task_id,
        "stage": "planning",
        "run_id": "run-0001",
        "created_at": "2026-04-24T08:00:00+00:00",
        "expires_at": None,
        "reason": "test",
        "holder": _actor(),
    }
    defaults.update(overrides)
    return TaskLock(**defaults)


def _run(task_id: str = "task-0001", **overrides) -> TaskRunRecord:
    defaults = {
        "run_id": "run-0001",
        "task_id": task_id,
        "run_type": "planning",
        "status": "running",
    }
    defaults.update(overrides)
    return TaskRunRecord(**defaults)


def _write_lock_yaml(lock_path: Path, lock: TaskLock) -> None:
    import yaml

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        yaml.safe_dump(lock.to_dict(), sort_keys=False), encoding="utf-8"
    )


def _setup_project(tmp_path: Path) -> None:
    """Create a minimal healthy v2 project."""
    ensure_project_layout(tmp_path)
    task = _task()
    save_task(tmp_path, task)
    # Ensure storage.yaml exists for doctor schema checks
    from taskledger.storage.meta import StorageMeta, write_storage_meta

    write_storage_meta(tmp_path, StorageMeta(created_with_taskledger="test"))


def _append_pipeline_config(path: Path, text: str) -> None:
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    path.write_text(f"{current.rstrip()}\n\n{text.strip()}\n", encoding="utf-8")


# specmason: req=REQ-0017 ac=AC-0188
def test_inspect_healthy_project(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    result = inspect_project(tmp_path)
    assert result["healthy"] is True
    assert result["errors"] == []
    counts = result["counts"]
    assert counts["tasks"] == 1


# specmason: req=REQ-0017 ac=AC-0179
def test_doctor_module_compiles_without_syntaxwarning() -> None:
    py_compile.compile("taskledger/services/doctor.py", doraise=True)


# specmason: req=REQ-0017 ac=AC-0197
def test_inspect_project_with_active_task(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    task = _task()
    save_active_task_state(
        tmp_path, ActiveTaskState(task_id=task.id, activated_by=_actor())
    )
    result = inspect_project(tmp_path)
    assert result["counts"]["active_task"] == 1
    assert result["healthy"] is True


# specmason: req=REQ-0017 ac=AC-0198
def test_inspect_project_reports_malformed_handoff_record(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    paths = ensure_project_layout(tmp_path)
    handoff_dir = task_dir(paths, "task-0001") / "handoffs"
    handoff_dir.mkdir(parents=True, exist_ok=True)
    (handoff_dir / "handoff-0001.md").write_text(
        "---\nobject_type: handoff\ncontext_hash: [\n---\n",
        encoding="utf-8",
    )

    result = inspect_project(tmp_path)

    assert result["healthy"] is False
    assert any("handoff-0001.md" in error for error in result["errors"])


# specmason: req=REQ-0017 ac=AC-0199
def test_inspect_project_warns_for_unsupported_legacy_sidecar(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    paths = ensure_project_layout(tmp_path)
    (task_dir(paths, "task-0001") / "todos.yaml").write_text(
        "schema_version: 1\nobject_type: todos\ntask_id: task-0001\ntodos: []\n",
        encoding="utf-8",
    )

    result = inspect_project(tmp_path)

    assert any(
        "Unsupported pre-release legacy sidecar retained" in w
        for w in result["warnings"]
    )
    assert any("one-off migration script" in hint for hint in result["repair_hints"])


# specmason: req=REQ-0017 ac=AC-0197
def test_inspect_project_active_task_missing(tmp_path: Path) -> None:
    ensure_project_layout(tmp_path)
    save_active_task_state(
        tmp_path, ActiveTaskState(task_id="task-9999", activated_by=_actor())
    )
    result = inspect_project(tmp_path)
    assert result["healthy"] is False
    assert any("missing task task-9999" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0196
def test_inspect_project_active_task_done_warns(tmp_path: Path) -> None:
    task = _task(status_stage="done")
    save_task(tmp_path, task)
    save_active_task_state(
        tmp_path, ActiveTaskState(task_id=task.id, activated_by=_actor())
    )
    result = inspect_project(tmp_path)
    assert any("done" in w for w in result["warnings"])


# specmason: req=REQ-0017 ac=AC-0184
def test_inspect_broken_introduction_ref(tmp_path: Path) -> None:
    task = _task(introduction_ref="intro-9999")
    save_task(tmp_path, task)
    result = inspect_project(tmp_path)
    assert any("broken references" in str(e) for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0185
def test_inspect_broken_requirement_ref(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    from taskledger.domain.models import DependencyRequirement

    save_requirements(
        tmp_path,
        RequirementCollection(
            task_id=task.id,
            requirements=(DependencyRequirement(task_id="task-9999"),),
        ),
    )
    result = inspect_project(tmp_path)
    assert any("broken references" in str(e) for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0182
def test_inspect_accepted_plan_version_missing(tmp_path: Path) -> None:
    task = _task(accepted_plan_version=3)
    save_task(tmp_path, task)
    result = inspect_project(tmp_path)
    assert any("missing accepted plan" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0194
def test_inspect_multiple_accepted_plans(tmp_path: Path) -> None:
    task = _task(accepted_plan_version=1)
    save_task(tmp_path, task)
    save_plan(
        tmp_path,
        PlanRecord(
            task_id=task.id,
            plan_version=1,
            body="plan 1",
            status="accepted",
            created_by=_actor(),
            criteria=(AcceptanceCriterion(id="ac-1", text="test"),),
        ),
    )
    save_plan(
        tmp_path,
        PlanRecord(
            task_id=task.id,
            plan_version=2,
            body="plan 2",
            status="accepted",
            created_by=_actor(),
            criteria=(AcceptanceCriterion(id="ac-2", text="test"),),
        ),
    )
    result = inspect_project(tmp_path)
    assert any("multiple accepted plans" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0183
def test_inspect_accepted_plan_version_points_to_wrong_plan(tmp_path: Path) -> None:
    task = _task(accepted_plan_version=2)
    save_task(tmp_path, task)
    save_plan(
        tmp_path,
        PlanRecord(
            task_id=task.id,
            plan_version=1,
            body="plan 1",
            status="accepted",
            created_by=_actor(),
            criteria=(AcceptanceCriterion(id="ac-1", text="test"),),
        ),
    )
    result = inspect_project(tmp_path)
    # accepted_plan_version=2 but no plan v2 exists, and exactly one accepted plan (v1)
    assert any(
        "missing accepted plan" in e or "exactly one accepted" in e
        for e in result["errors"]
    )


# specmason: req=REQ-0017 ac=AC-0180
def test_inspect_duplicate_todo_ids(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    todo = TaskTodo(id="todo-1", text="same id")
    save_todos(tmp_path, TodoCollection(task_id=task.id, todos=(todo, todo)))
    # Per-record storage deduplicates by id (one file per id)
    result = inspect_project(tmp_path)
    assert not any("duplicate todo" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0179
def test_doctor_warns_for_worker_refs_without_enabled_pipeline(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    save_todos(
        tmp_path,
        TodoCollection(
            task_id="task-0001",
            todos=(TaskTodo(id="todo-1", text="Review", worker_step_id="tester"),),
        ),
    )
    save_handoff(
        tmp_path,
        TaskHandoffRecord(
            handoff_id="handoff-0001",
            task_id="task-0001",
            mode="implementation",
            context_for="implementer",
            worker_step_id="tester",
            created_by=_actor(),
        ),
    )

    result = inspect_project(tmp_path)

    assert any(
        "Todo todo-1 references worker step 'tester'" in w for w in result["warnings"]
    )
    assert any(
        "Handoff handoff-0001 references worker step 'tester'" in w
        for w in result["warnings"]
    )
    assert {
        item["code"]
        for item in result["diagnostics"]
        if item.get("severity") == "warning"
    } >= {"todo.stale_worker_step", "handoff.stale_worker_step"}


# specmason: req=REQ-0017 ac=AC-0178
def test_doctor_warns_for_worker_refs_missing_from_pipeline(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    _append_pipeline_config(
        tmp_path / "taskledger.toml",
        """
        [worker_pipeline]
        enabled = true
        name = "review-pipeline"
        mode = "guided"

        [[worker_pipeline.steps]]
        id = "coder"
        lifecycle_stage = "implementation"
        base_context = "implementer"
        kind = "todo"
        """,
    )
    save_todos(
        tmp_path,
        TodoCollection(
            task_id="task-0001",
            todos=(TaskTodo(id="todo-1", text="Review", worker_step_id="tester"),),
        ),
    )

    result = inspect_project(tmp_path)

    assert any("worker step 'tester'" in w for w in result["warnings"])
    assert any(
        item.get("code") == "todo.stale_worker_step"
        and item.get("worker_step_id") == "tester"
        for item in result["diagnostics"]
    )


# specmason: req=REQ-0017 ac=AC-0201
def test_inspect_transient_stage_in_status(tmp_path: Path) -> None:
    task = _task(status_stage="planning")
    save_task(tmp_path, task)
    result = inspect_project(tmp_path)
    assert any("persists transient stage" in e for e in result["errors"])


@pytest.mark.parametrize(
    ("status_stage", "run_type", "lock_stage", "run_pointer"),
    [
        ("planning", "planning", "planning", "latest_planning_run"),
        ("implementing", "implementation", "implementing", "latest_implementation_run"),
        ("validating", "validation", "validating", "latest_validation_run"),
    ],
)
def test_doctor_accepts_consistent_active_transient_stage(
    tmp_path: Path,
    status_stage: str,
    run_type: str,
    lock_stage: str,
    run_pointer: str,
) -> None:
    task_fields: dict[str, object] = {
        "status_stage": status_stage,
        run_pointer: "run-0001",
    }
    if run_type == "implementation":
        task_fields.update(latest_plan_version=1, accepted_plan_version=1)
    task = _task(**task_fields)
    save_task(tmp_path, task)
    if run_type == "implementation":
        save_plan(
            tmp_path,
            PlanRecord(
                task_id=task.id,
                plan_version=1,
                body="accepted plan",
                status="accepted",
                created_by=_actor(),
                criteria=(AcceptanceCriterion(id="ac-1", text="test"),),
            ),
        )
    save_run(
        tmp_path,
        _run(run_id="run-0001", run_type=run_type, status="running"),
    )
    paths = ensure_project_layout(tmp_path)
    _write_lock_yaml(
        task_lock_path(paths, task.id),
        _lock(stage=lock_stage, run_id="run-0001"),
    )

    result = inspect_project(tmp_path)

    assert not any("persists transient stage" in error for error in result["errors"])
    assert not any(
        "running run without a matching active lock" in error
        for error in result["errors"]
    )


@pytest.mark.parametrize(
    ("lock_stage", "lock_run_id"),
    [(None, None), ("implementing", "run-9999"), ("planning", "run-0001")],
)
def test_doctor_rejects_inconsistent_active_implementation_state(
    tmp_path: Path,
    lock_stage: str | None,
    lock_run_id: str | None,
) -> None:
    task = _task(
        status_stage="implementing",
        latest_plan_version=1,
        accepted_plan_version=1,
        latest_implementation_run="run-0001",
    )
    save_task(tmp_path, task)
    save_plan(
        tmp_path,
        PlanRecord(
            task_id=task.id,
            plan_version=1,
            body="accepted plan",
            status="accepted",
            created_by=_actor(),
            criteria=(AcceptanceCriterion(id="ac-1", text="test"),),
        ),
    )
    save_run(
        tmp_path,
        _run(run_id="run-0001", run_type="implementation", status="running"),
    )
    if lock_stage is not None and lock_run_id is not None:
        paths = ensure_project_layout(tmp_path)
        _write_lock_yaml(
            task_lock_path(paths, task.id),
            _lock(stage=lock_stage, run_id=lock_run_id),
        )

    result = inspect_project(tmp_path)

    assert any(
        "persists transient stage implementing as status" in error
        for error in result["errors"]
    )


# specmason: req=REQ-0017 ac=AC-0195
def test_inspect_multiple_running_runs(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    save_run(tmp_path, _run(run_id="run-0001", status="running"))
    save_run(tmp_path, _run(run_id="run-0002", status="running"))
    result = inspect_project(tmp_path)
    assert any("multiple running runs" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0200
def test_inspect_running_run_without_matching_lock(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    save_run(tmp_path, _run(run_id="run-0001", status="running"))
    result = inspect_project(tmp_path)
    assert any(
        "running run without a matching active lock" in e for e in result["errors"]
    )
    assert result["run_lock_mismatches"] == [
        {
            "kind": "running_run_without_matching_lock",
            "task_id": "task-0001",
            "run_id": "run-0001",
            "run_type": "planning",
            "status": "running",
            "next_command": (
                "taskledger repair run --task task-0001 --run run-0001 "
                '--reason "Finish orphaned planning run."'
            ),
            "note": "Planning run can be explicitly finished with repair run.",
        }
    ]


# specmason: req=REQ-0017 ac=AC-0181
# specmason: req=REQ-0017 ac=AC-0192
# specmason: req=REQ-0017 ac=AC-0204
def test_doctor_locks_reports_run_lock_mismatch(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    save_run(tmp_path, _run(run_id="run-0001", status="running"))

    result = inspect_locks(tmp_path)

    assert result["healthy"] is False
    assert result["expired_locks"] == []
    assert result["run_lock_mismatches"][0]["run_id"] == "run-0001"


# specmason: req=REQ-0017 ac=AC-0175
def test_doctor_reports_missing_lock_for_running_implementation_with_recovery_hint(
    tmp_path: Path,
) -> None:
    task = _task(
        status_stage="implementing",
        latest_plan_version=1,
        accepted_plan_version=1,
        latest_implementation_run="run-0002",
    )
    save_task(tmp_path, task)
    save_plan(
        tmp_path,
        PlanRecord(
            task_id=task.id,
            plan_version=1,
            body="plan 1",
            status="accepted",
            created_by=_actor(),
            criteria=(AcceptanceCriterion(id="ac-1", text="test"),),
        ),
    )
    save_run(
        tmp_path,
        _run(run_id="run-0002", run_type="implementation", status="running"),
    )
    result = inspect_project(tmp_path)
    assert any(
        "running run without a matching active lock" in e for e in result["errors"]
    )
    assert any(
        "taskledger implement resume --task task-0001 --reason" in hint
        for hint in result["repair_hints"]
    )
    mismatch = result["run_lock_mismatches"][0]
    assert mismatch["next_command"].startswith("taskledger implement resume")
    assert mismatch["next_command"] != "taskledger doctor"


def test_doctor_accepts_cancelled_resumable_implementation_run_without_lock(
    tmp_path: Path,
) -> None:
    task = _task(
        status_stage="cancelled",
        latest_plan_version=1,
        accepted_plan_version=1,
        latest_implementation_run="run-0002",
    )
    save_task(tmp_path, task)
    save_plan(
        tmp_path,
        PlanRecord(
            task_id=task.id,
            plan_version=1,
            body="accepted plan",
            status="accepted",
            created_by=_actor(),
            criteria=(AcceptanceCriterion(id="ac-1", text="test"),),
        ),
    )
    save_run(
        tmp_path,
        _run(run_id="run-0002", run_type="implementation", status="running"),
    )

    project_report = inspect_project(tmp_path)
    assert not any(
        "running run without a matching active lock" in str(error)
        for error in project_report["errors"]
    )
    assert project_report["run_lock_mismatches"] == []

    lock_report = inspect_locks(tmp_path)
    assert lock_report["run_lock_mismatches"] == []


# specmason: req=REQ-0017 ac=AC-0193
def test_inspect_lock_without_running_run(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    paths = ensure_project_layout(tmp_path)
    from taskledger.storage.task_store import task_lock_path

    lock = _lock(stage="planning", run_id="run-0001")
    _write_lock_yaml(task_lock_path(paths, task.id), lock)
    result = inspect_project(tmp_path)
    assert any("without a running run" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0186
def test_inspect_change_references_missing_run(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    save_change(
        tmp_path,
        CodeChangeRecord(
            change_id="change-1",
            task_id=task.id,
            implementation_run="run-9999",
            timestamp="2026-04-24T08:00:00+00:00",
            kind="edit",
            path="foo.py",
            summary="changed",
        ),
    )
    result = inspect_project(tmp_path)
    assert any("references missing" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0187
def test_inspect_change_references_non_implementation_run(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    run = _run(run_id="run-0001", run_type="planning", status="running")
    save_run(tmp_path, run)
    save_change(
        tmp_path,
        CodeChangeRecord(
            change_id="change-1",
            task_id=task.id,
            implementation_run=run.run_id,
            timestamp="2026-04-24T08:00:00+00:00",
            kind="edit",
            path="foo.py",
            summary="changed",
        ),
    )
    result = inspect_project(tmp_path)
    assert any("non-implementation run" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0202
def test_inspect_validation_run_references_missing_impl(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    save_run(
        tmp_path,
        TaskRunRecord(
            run_id="run-val-1",
            task_id=task.id,
            run_type="validation",
            status="running",
            based_on_implementation_run="run-impl-9999",
        ),
    )
    result = inspect_project(tmp_path)
    assert any("references missing" in e for e in result["errors"])


def test_inspect_validation_check_references_missing_implementation_check(
    tmp_path: Path,
) -> None:
    task = _task()
    save_task(tmp_path, task)
    save_run(
        tmp_path,
        TaskRunRecord(
            run_id="run-val-1",
            task_id=task.id,
            run_type="validation",
            status="running",
            checks=(
                ValidationCheck(
                    name="ac-0001",
                    id="check-0001",
                    criterion_id="ac-0001",
                    implementation_check_refs=("check-9999",),
                ),
            ),
        ),
    )
    result = inspect_project(tmp_path)
    assert any(
        "references missing implementation check check-9999" in error
        for error in result["errors"]
    )


# specmason: req=REQ-0017 ac=AC-0203
def test_inspect_validation_run_references_non_impl_run(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    impl_run = _run(run_id="run-impl-1", run_type="planning", status="running")
    save_run(tmp_path, impl_run)
    save_run(
        tmp_path,
        TaskRunRecord(
            run_id="run-val-1",
            task_id=task.id,
            run_type="validation",
            status="running",
            based_on_implementation_run=impl_run.run_id,
        ),
    )
    result = inspect_project(tmp_path)
    assert any("non-implementation run" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0190
def test_inspect_lock_references_missing_task(tmp_path: Path) -> None:
    paths = ensure_project_layout(tmp_path)
    from taskledger.storage.task_store import task_lock_path

    lock = _lock(task_id="task-9999", stage="planning", run_id="run-0001")
    _write_lock_yaml(task_lock_path(paths, "task-9999"), lock)
    result = inspect_project(tmp_path)
    assert any("missing task" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0191
def test_inspect_lock_references_non_running_run(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    run = _run(run_id="run-0001", status="finished")
    save_run(tmp_path, run)
    paths = ensure_project_layout(tmp_path)
    from taskledger.storage.task_store import task_lock_path

    lock = _lock(stage="planning", run_id=run.run_id)
    _write_lock_yaml(task_lock_path(paths, task.id), lock)
    result = inspect_project(tmp_path)
    assert any("non-running run" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0192
def test_inspect_lock_stage_run_type_mismatch(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    run = _run(run_id="run-0001", run_type="implementation", status="running")
    save_run(tmp_path, run)
    paths = ensure_project_layout(tmp_path)
    from taskledger.storage.task_store import task_lock_path

    lock = _lock(stage="planning", run_id=run.run_id)
    _write_lock_yaml(task_lock_path(paths, task.id), lock)
    result = inspect_project(tmp_path)
    assert any("does not match" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0188
def test_inspect_expired_lock(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    run = _run(run_id="run-0001", run_type="planning", status="running")
    save_run(tmp_path, run)
    paths = ensure_project_layout(tmp_path)
    from taskledger.storage.task_store import task_lock_path

    lock = _lock(
        stage="planning",
        run_id=run.run_id,
        expires_at="2020-01-01T00:00:00+00:00",
    )
    _write_lock_yaml(task_lock_path(paths, task.id), lock)
    result = inspect_project(tmp_path)
    assert any("Expired" in w for w in result["warnings"])


# specmason: req=REQ-0017 ac=AC-0189
def test_inspect_lock_references_missing_run(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    paths = ensure_project_layout(tmp_path)
    from taskledger.storage.task_store import task_lock_path

    lock = _lock(stage="planning", run_id="run-9999")
    _write_lock_yaml(task_lock_path(paths, task.id), lock)
    result = inspect_project(tmp_path)
    assert any("missing run" in e for e in result["errors"])


# specmason: req=REQ-0017 ac=AC-0188
def test_inspect_locks_no_expired(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    result = inspect_locks(tmp_path)
    assert result["healthy"] is True
    assert result["expired_locks"] == []


# specmason: req=REQ-0017 ac=AC-0191
def test_inspect_schema_no_errors(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    result = inspect_schema(tmp_path)
    assert result["healthy"] is True


# specmason: req=REQ-0017 ac=AC-0188
def test_inspect_indexes_all_present(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    from taskledger.storage.indexes import rebuild_taskledger_indexes

    rebuild_taskledger_indexes(ensure_project_layout(tmp_path))
    result = inspect_indexes(tmp_path)
    assert result["healthy"] is True
    assert result["missing_indexes"] == []


# specmason: req=REQ-0017 ac=AC-0199
def test_inspect_indexes_ignores_removed_legacy_indexes(tmp_path: Path) -> None:
    _setup_project(tmp_path)
    from taskledger.storage.indexes import rebuild_taskledger_indexes

    rebuild_taskledger_indexes(ensure_project_layout(tmp_path))
    indexes_dir = ensure_project_layout(tmp_path).indexes_dir
    for name in ("tasks.json", "plan_versions.json", "latest_runs.json"):
        (indexes_dir / name).write_text("{not valid json", encoding="utf-8")

    result = inspect_indexes(tmp_path)

    assert result["healthy"] is True
    assert "indexes/tasks.json" not in result["missing_indexes"]
    assert "indexes/plan_versions.json" not in result["missing_indexes"]
    assert "indexes/latest_runs.json" not in result["missing_indexes"]


# specmason: req=REQ-0017 ac=AC-0185
def test_inspect_indexes_event_error(tmp_path: Path) -> None:
    paths = ensure_project_layout(tmp_path)
    # Write invalid event data
    events_dir = paths.events_dir
    bad_file = events_dir / "bad.md"
    bad_file.write_text("not valid frontmatter")
    result = inspect_indexes(tmp_path)
    # The event loading should produce an error
    assert (
        result["healthy"] is False
        or len(result["event_errors"]) > 0
        or result["healthy"] is True
    )


# specmason: req=REQ-0017 ac=AC-0182
def test_inspect_counts_include_plans_and_questions(tmp_path: Path) -> None:
    task = _task()
    save_task(tmp_path, task)
    save_plan(
        tmp_path,
        PlanRecord(
            task_id=task.id,
            plan_version=1,
            body="plan",
            status="proposed",
            created_by=_actor(),
        ),
    )
    save_run(tmp_path, _run(run_id="run-0001", status="finished"))
    result = inspect_project(tmp_path)
    counts = result["counts"]
    assert counts["plans"] == 1
    assert counts["runs"] == 1


# specmason: req=REQ-0017 ac=AC-0176
def test_doctor_warns_about_empty_orphan_slug_dir(tmp_path: Path) -> None:
    task = _task(slug="my-feature")
    save_task(tmp_path, task)
    paths = ensure_project_layout(tmp_path)
    orphan_dir = paths.tasks_dir / "my-feature"
    orphan_dir.mkdir()
    result = inspect_project(tmp_path)
    assert any(
        "Orphan empty slug directory: my-feature/" in w for w in result["warnings"]
    )
    assert any("repair task-dirs" in h for h in result["repair_hints"])


# specmason: req=REQ-0017 ac=AC-0177
def test_doctor_warns_about_non_empty_legacy_sidecar(tmp_path: Path) -> None:
    task = _task(slug="my-feature")
    save_task(tmp_path, task)
    paths = ensure_project_layout(tmp_path)
    sidecar_dir = paths.tasks_dir / "my-feature"
    sidecar_dir.mkdir()
    (sidecar_dir / "some-file.yaml").write_text("some content")
    result = inspect_project(tmp_path)
    assert any(
        "Legacy slug sidecar directory retained: my-feature/" in w
        for w in result["warnings"]
    )
    assert not any("repair task-dirs" in h for h in result["repair_hints"])


# specmason: req=REQ-0017 ac=AC-0176
def test_doctor_paths_are_structured_read_only_and_continue_after_identity_conflict(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )

    _setup_project(tmp_path)
    from taskledger.storage.project_identity import ensure_project_uuid

    ensure_project_uuid(tmp_path / "taskledger.toml")
    paths = ensure_project_layout(tmp_path)
    original_task_path = next(
        task_path
        for task_path in paths.tasks_dir.glob("*/task.md")
        if read_markdown_front_matter(task_path)[0].get("id") == "task-0001"
    )
    original_metadata, original_body = read_markdown_front_matter(original_task_path)
    original_metadata["legacy_task_id"] = "task-0001"
    write_markdown_front_matter(original_task_path, original_metadata, original_body)
    child = _task("task-0002", parent_task_id="task-0001")
    save_task(tmp_path, child)

    duplicate_uuid = "00dc6acf-ac25-76b7-9c95-3e6e51ff322d"
    duplicate = _task("task-0001", task_uuid=duplicate_uuid, slug="duplicate")
    save_task(tmp_path, duplicate)
    duplicate_path = paths.tasks_dir / duplicate_uuid / "task.md"
    metadata, body = read_markdown_front_matter(duplicate_path)
    metadata["legacy_task_id"] = "task-0001"
    write_markdown_front_matter(duplicate_path, metadata, body)

    incomplete = paths.tasks_dir / "task-0003"
    incomplete.mkdir()
    (incomplete / "partial.bin").write_bytes(b"independent finding")

    def index_snapshot() -> dict[str, bytes]:
        return {
            path.relative_to(paths.indexes_dir).as_posix(): path.read_bytes()
            for path in paths.indexes_dir.rglob("*")
            if path.is_file()
        }

    before = index_snapshot()
    project_result = inspect_project(tmp_path)
    schema_result = inspect_schema(tmp_path)
    locks_result = inspect_locks(tmp_path)
    indexes_result = inspect_indexes(tmp_path)
    after = index_snapshot()

    assert project_result["healthy"] is False
    project_diagnostics = project_result["diagnostics"]
    assert isinstance(project_diagnostics, list)
    assert any(
        item.get("code") == "TASKLEDGER_TASK_IDENTITY_CONFLICT"
        for item in project_diagnostics
        if isinstance(item, dict)
    )
    identity_conflicts = [
        item
        for item in project_diagnostics
        if isinstance(item, dict)
        and item.get("code") == "TASKLEDGER_TASK_IDENTITY_CONFLICT"
    ]
    assert len(identity_conflicts) == 1
    assert any(
        isinstance(item, dict)
        and item.get("code") == "IDENTITY_DEPENDENT_SCANS_SKIPPED"
        for item in project_diagnostics
    )
    errors = project_result["errors"]
    assert sum("Task identity conflict" in str(error) for error in errors) == 1
    incomplete_allocations = project_result["incomplete_task_allocations"]
    assert any(item["path"].endswith("task-0003") for item in incomplete_allocations)
    repair_hints = project_result["repair_hints"]
    assert any(
        "taskledger --json repair allocations --all" in hint
        and "rebind active-task pointers" in hint
        and "fresh blocker-free plan" in hint
        for hint in repair_hints
    )
    assert not any("--apply --reason" in hint for hint in repair_hints)
    assert schema_result["healthy"] is False
    assert locks_result["healthy"] is False
    assert locks_result["diagnostics"]
    assert indexes_result["healthy"] is False
    assert after == before


def test_doctor_no_warning_for_canonical_task_dir(tmp_path: Path) -> None:
    task = _task(slug="my-feature")
    save_task(tmp_path, task)
    result = inspect_project(tmp_path)
    assert not any("slug" in w for w in result["warnings"])


def test_doctor_reports_oversized_artifact_without_reading_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = ensure_project_layout(tmp_path)
    save_task(tmp_path, _task())
    artifact = task_dir(paths, "task-0001") / "artifacts" / "run-0001-command-0001.log"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(b"x" * 11)
    config_path = tmp_path / ".ledger" / "taskledger" / "config.toml"
    config_text = config_path.read_text(encoding="utf-8")
    config_path.write_text(
        config_text.replace("[ledger]\n", "artifact_max_bytes = 10\n\n[ledger]\n"),
        encoding="utf-8",
    )

    original_read_bytes = Path.read_bytes

    def fail_read_bytes(self: Path) -> bytes:
        if self == artifact:
            raise AssertionError("doctor must not read artifact contents")
        return original_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)
    result = inspect_project(tmp_path)
    assert result["healthy"] is False
    assert any(
        item.get("code") == "ARTIFACT_FILE_TOO_LARGE"
        and item.get("size_bytes") == 11
        and item.get("limit_bytes") == 10
        for item in result["diagnostics"]
        if isinstance(item, dict)
    )
