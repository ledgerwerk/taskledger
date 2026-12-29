from __future__ import annotations

import getpass
import os
import socket
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from taskledger.runtime_context import CommandRuntime
from taskledger import timing as _timing
from taskledger.domain.models import ActorRef, HarnessRef, PlanRecord, TaskRecord
from taskledger.domain.policies import (
    plan_approve_decision,
    plan_propose_decision,
    plan_revise_decision,
)
from taskledger.domain.states import (
    EXIT_CODE_APPROVAL_REQUIRED,
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_GENERIC_FAILURE,
    EXIT_CODE_INVALID_TRANSITION,
    EXIT_CODE_LOCK_CONFLICT,
    require_transition,
)
from taskledger.errors import LaunchError
from taskledger.services.next_action_payload import (
    _answer_snapshot_hash,
    _required_open_question_ids,
    _stale_answer_question_ids,
)
from taskledger.services.plan_editing import render_editable_plan
from taskledger.services.plan_hash import approved_plan_content_hash
from taskledger.services.plan_input import (
    ParsedPlanInput,
    parse_plan_input,
    plan_input_error,
)
from taskledger.services.plan_lint import lint_plan
from taskledger.services.plan_materialization import (
    materialize_plan_todos,
    regenerate_plan_from_answers,
)
from taskledger.services.run_store import (
    _current_lock,
    _lock_for_mutation,
    _lock_matches_run,
    _release_lock,
    _require_lock,
    _require_run,
    _running_run_conflict_error,
    _running_runs,
    _start_run,
)
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_events import default_actor as _default_actor
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.services.task_queries import _latest_plan_or_none
from taskledger.services.task_queries import optional_run as _optional_run
from taskledger.services.task_views import _lifecycle_payload, _summary_line
from taskledger.storage.task_store import (
    list_plans,
    list_questions,
    load_todos,
    overwrite_plan,
    resolve_plan,
    resolve_task,
    save_plan,
    save_run,
    save_task,
)
from taskledger.timeutils import utc_now_iso


def _approval_actor(
    *,
    actor_type: str,
    actor_name: str | None,
    note: str | None,
    allow_agent_approval: bool,
    reason: str | None,
) -> ActorRef:
    normalized_actor = actor_type.strip()
    if normalized_actor == "user":
        if not (note or "").strip():
            raise _cli_error("Plan approval requires --note.", EXIT_CODE_BAD_INPUT)
        return ActorRef(
            actor_type="user",
            actor_name=(actor_name or getpass.getuser() or "user").strip(),
            tool="manual",
        )
    if normalized_actor == "agent":
        if not allow_agent_approval or not (reason or "").strip():
            raise _cli_error(
                "Agent approval requires --allow-agent-approval and --reason.",
                EXIT_CODE_APPROVAL_REQUIRED,
            )
        return ActorRef(
            actor_type="agent",
            actor_name=(actor_name or getpass.getuser() or "taskledger").strip(),
            tool="taskledger",
            host=socket.gethostname(),
            pid=os.getpid(),
        )
    raise _cli_error(
        f"Unsupported approval actor: {actor_type}",
        EXIT_CODE_BAD_INPUT,
    )


def start_planning(
    workspace_root: Path,
    task_ref: str,
    *,
    runtime: CommandRuntime | None = None,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> dict[str, object]:
    """Start a planning run and acquire its lifecycle lock.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    with _timing.stage_timer():
        with _timing.stage("resolve_task"):
            task = resolve_task(workspace_root, task_ref)
            _ensure_not_archived(task, operation="start planning for")
            if task.status_stage not in {"draft", "plan_review"}:
                raise _cli_error(
                    "Planning can only start from draft or plan_review.",
                    EXIT_CODE_INVALID_TRANSITION,
                )
        with _timing.stage("create_run"):
            run = _start_run(
                workspace_root,
                task,
                run_type="planning",
                stage="planning",
                actor=actor,
                harness=harness,
            )
        with _timing.stage("save_task"):
            updated = replace(
                resolve_task(workspace_root, task.id),
                latest_planning_run=run.run_id,
                updated_at=utc_now_iso(),
            )
            save_task(workspace_root, updated)
        with _timing.stage("append_event"):
            _append_event(
                workspace_root,
                updated.id,
                "plan.started",
                {"run_id": run.run_id},
            )
        return _lifecycle_payload(
            "plan start",
            updated,
            warnings=[],
            changed=True,
            run=run,
            lock=_require_lock(workspace_root, updated.id),
        )


def propose_plan(
    workspace_root: Path,
    task_ref: str,
    *,
    body: str,
    criteria: tuple[str, ...] = (),
    command_label: str = "plan propose",
    runtime: CommandRuntime | None = None,
    parsed_input: ParsedPlanInput | None = None,
) -> dict[str, object]:
    """Persist a proposed plan and complete its planning run.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="propose plan for")
    run = _require_run(workspace_root, task, task.latest_planning_run)
    lock = _lock_for_mutation(workspace_root, task.id)
    _enforce_decision(plan_propose_decision(task, lock, run=run))
    plans = list_plans(workspace_root, task.id)
    version = plans[-1].plan_version + 1 if plans else 1
    parsed = parsed_input or parse_plan_input(
        workspace_root, body, criteria=criteria, strict=False
    )
    if parsed.has_errors:
        raise plan_input_error(parsed, command=command_label)
    plan_body = parsed.body
    questions = list_questions(workspace_root, task.id)
    plan = PlanRecord(
        task_id=task.id,
        plan_version=version,
        body=plan_body.strip(),
        status="proposed",
        created_by=_default_actor(),
        supersedes=plans[-1].plan_version if plans else None,
        question_refs=tuple(item.id for item in questions if item.status == "open"),
        criteria=parsed.criteria,
        todos=parsed.todos,
        generation_reason=parsed.generation_reason or "initial",
        based_on_question_ids=tuple(
            item.id for item in questions if item.status == "answered"
        ),
        based_on_answer_hash=_answer_snapshot_hash(questions),
        goal=parsed.goal,
        files=parsed.files,
        test_commands=parsed.test_commands,
        expected_outputs=parsed.expected_outputs,
        todos_waived_reason=parsed.todos_waived_reason,
    )
    save_plan(workspace_root, plan)
    finished_run = replace(
        run,
        status="finished",
        finished_at=utc_now_iso(),
        summary=_summary_line(plan_body),
    )
    save_run(workspace_root, finished_run)
    updated = replace(
        task,
        latest_plan_version=version,
        status_stage="plan_review",
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _release_lock(
        workspace_root,
        task=updated,
        expected_stage="planning",
        run_id=run.run_id,
        target_stage="plan_review",
        event_name="stage.completed",
        extra_data={"plan_version": version},
        delete_only=True,
    )
    _append_event(
        workspace_root,
        updated.id,
        "plan.proposed",
        {"plan_version": version},
    )
    warnings: list[str] = []
    if not plan_body.strip():
        warnings.append(
            "Plan body is empty; implementation handoff will not contain a human plan."
        )
    parser_warnings = [
        f"{issue.code} at {issue.location}: {issue.message}"
        for issue in parsed.issues
        if issue.severity == "warning"
    ]
    warnings.extend(parser_warnings)
    payload = _lifecycle_payload(
        "plan propose",
        updated,
        warnings=warnings,
        changed=True,
        plan_version=version,
    )
    payload["plan_body_chars"] = len(plan_body)
    payload["plan_body_lines"] = len(plan_body.splitlines())
    payload["plan_input_warnings"] = [
        issue.to_dict() for issue in parsed.issues if issue.severity == "warning"
    ]
    payload["next_review_command"] = f"taskledger plan review --version {version}"
    payload["approval_command_hint"] = (
        f'taskledger plan accept --version {version} --note "User approved in harness."'
    )
    return payload


def upsert_plan(
    workspace_root: Path,
    task_ref: str,
    *,
    body: str,
    criteria: tuple[str, ...] = (),
    from_answers: bool = False,
    allow_open_questions: bool = False,
    auto_revise: bool = False,
    runtime: CommandRuntime | None = None,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> dict[str, object]:
    """Create or regenerate a plan while applying question and revision gates.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="upsert plan for")
    questions = list_questions(workspace_root, task.id)
    open_required = _required_open_question_ids(questions)
    if open_required and not allow_open_questions:
        raise _cli_error(
            "Plan upsert is blocked by required open questions: "
            + ", ".join(open_required),
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    latest_plan = _latest_plan_or_none(workspace_root, task.id)
    stale_answers = (
        _stale_answer_question_ids(questions, latest_plan)
        if latest_plan is not None
        else [
            item.id
            for item in questions
            if item.status == "answered" and item.required_for_plan
        ]
    )
    if from_answers or stale_answers:
        payload = regenerate_plan_from_answers(
            workspace_root,
            task.id,
            body=body,
            criteria=criteria,
            allow_open_questions=allow_open_questions,
        )
        payload["operation"] = "regenerated"
        payload["command"] = "plan upsert"
        return payload
    auto_revised = False
    parsed_input: ParsedPlanInput | None = None
    revised: dict[str, object] = {}
    if auto_revise:
        lock = _current_lock(workspace_root, task.id)
        if task.status_stage == "plan_review" and lock is None:
            parsed_input = parse_plan_input(
                workspace_root, body, criteria=criteria, strict=False
            )
            if parsed_input.has_errors:
                raise plan_input_error(parsed_input, command="plan upsert")
            running_before = {run.run_id for run in _running_runs(workspace_root, task)}
            try:
                revised = start_planning(
                    workspace_root,
                    task.id,
                    runtime=runtime,
                    actor=actor,
                    harness=harness,
                )
            except Exception as exc:
                newly_started_runs = [
                    run
                    for run in _running_runs(workspace_root, task)
                    if run.run_id not in running_before
                ]
                if not newly_started_runs:
                    raise
                raise _revision_failure_error(
                    workspace_root, task, newly_started_runs[0].run_id, exc
                ) from exc
            auto_revised = True
    try:
        payload = propose_plan(
            workspace_root,
            task.id,
            body=body,
            runtime=runtime,
            criteria=criteria,
            command_label="plan upsert",
            parsed_input=parsed_input,
        )
    except Exception as exc:
        if not auto_revised:
            raise
        run_id = revised.get("run_id")
        if not isinstance(run_id, str):
            raise
        raise _revision_failure_error(workspace_root, task, run_id, exc) from exc
    payload["operation"] = "proposed"
    payload["command"] = "plan upsert"
    if auto_revised:
        payload["auto_revise_started"] = True
        if isinstance(revised.get("run_id"), str):
            payload["revision_run_id"] = revised["run_id"]
    return payload


def _revision_failure_error(
    workspace_root: Path,
    task: TaskRecord,
    run_id: str,
    cause: Exception,
) -> LaunchError:
    run = _optional_run(workspace_root, task, run_id)
    lock = _current_lock(workspace_root, task.id)
    next_command = f"taskledger next-action --task {task.id}"
    details: dict[str, object] = {
        "task_id": task.id,
        "revision_run": {
            "run_id": run_id,
            "run_type": "planning",
            "status": run.status if run is not None else "unknown",
            "has_matching_lock": bool(run is not None and _lock_matches_run(lock, run)),
        },
        "cause": str(cause),
        "next_commands": [next_command],
        "remediation": (
            f"Inspect the interrupted revision run {run_id} with "
            f"`{next_command}` before continuing."
        ),
    }
    cause_details = getattr(cause, "taskledger_data", None)
    if isinstance(cause_details, dict):
        details["cause_details"] = cause_details
    error = _cli_error(
        f"Plan revision failed after planning run {run_id} started: {cause}",
        EXIT_CODE_GENERIC_FAILURE,
    )
    error.taskledger_error_code = "PLAN_REVISION_INCOMPLETE"
    error.taskledger_data = details
    error.taskledger_remediation = [next_command]
    return error


def export_plan(
    workspace_root: Path,
    task_ref: str,
    *,
    version: int | None = None,
) -> dict[str, object]:
    """Render a stored plan in the editable exchange format.

    Effects:
    filesystem-read
    """
    task = resolve_task(workspace_root, task_ref)
    plan = resolve_plan(workspace_root, task.id, version=version)
    return {
        "kind": "plan_export",
        "task_id": task.id,
        "plan_version": plan.plan_version,
        "text": render_editable_plan(plan),
    }


def amend_plan(
    workspace_root: Path,
    task_ref: str,
    *,
    drop_criteria: tuple[str, ...] = (),
    drop_todos: tuple[str, ...] = (),
    remove_files: tuple[str, ...] = (),
    reason: str,
    runtime: CommandRuntime | None = None,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> dict[str, object]:
    """Amend accepted plan content through the plan-revision lifecycle gate.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    if not reason.strip():
        raise _cli_error("--reason is required.", EXIT_CODE_BAD_INPUT)

    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="amend plan for")
    _enforce_decision(
        plan_revise_decision(task, _current_lock(workspace_root, task.id))
    )
    latest = resolve_plan(workspace_root, task.id)
    criterion_ids = {item.id for item in latest.criteria}
    unknown_criteria = sorted(
        {item for item in drop_criteria if item not in criterion_ids}
    )
    if unknown_criteria:
        raise _cli_error(
            "Unknown criterion id(s): " + ", ".join(unknown_criteria),
            EXIT_CODE_BAD_INPUT,
        )
    todo_ids = {item.id for item in latest.todos}
    unknown_todos = sorted({item for item in drop_todos if item not in todo_ids})
    if unknown_todos:
        raise _cli_error(
            "Unknown todo id(s): " + ", ".join(unknown_todos),
            EXIT_CODE_BAD_INPUT,
        )

    drop_criteria_set = set(drop_criteria)
    drop_todos_set = set(drop_todos)
    remove_files_set = set(remove_files)
    updated_criteria = tuple(
        item for item in latest.criteria if item.id not in drop_criteria_set
    )
    updated_todos = tuple(
        item for item in latest.todos if item.id not in drop_todos_set
    )
    updated_files = tuple(item for item in latest.files if item not in remove_files_set)

    draft = replace(
        latest,
        criteria=updated_criteria,
        todos=updated_todos,
        files=updated_files,
    )
    revised = start_planning(
        workspace_root,
        task.id,
        runtime=runtime,
        actor=actor,
        harness=harness,
    )
    payload = propose_plan(
        workspace_root,
        task.id,
        body=render_editable_plan(draft),
        command_label="plan amend",
        runtime=runtime,
    )
    payload["command"] = "plan amend"
    payload["operation"] = "amended"
    payload["from_plan_version"] = latest.plan_version
    payload["reason"] = reason
    payload["dropped_criteria"] = sorted(drop_criteria_set)
    payload["dropped_todos"] = sorted(drop_todos_set)
    payload["removed_files"] = sorted(remove_files_set)
    if isinstance(revised.get("run_id"), str):
        payload["revision_run_id"] = revised["run_id"]

    warnings = payload.get("warnings")
    payload_warnings: list[str] = list(warnings) if isinstance(warnings, list) else []
    if drop_criteria_set and not drop_todos_set:
        payload_warnings.append(
            "Dropped acceptance criteria did not remove todos; "
            "add --drop-todo if intended."
        )
    if payload_warnings:
        payload["warnings"] = payload_warnings

    _append_event(
        workspace_root,
        task.id,
        "plan.amended",
        {
            "from_plan_version": latest.plan_version,
            "to_plan_version": payload["plan_version"],
            "reason": reason,
            "dropped_criteria": sorted(drop_criteria_set),
            "dropped_todos": sorted(drop_todos_set),
            "removed_files": sorted(remove_files_set),
        },
    )
    return payload


def approve_plan(
    workspace_root: Path,
    task_ref: str,
    *,
    version: int,
    actor_type: str = "user",
    actor_name: str | None = None,
    note: str | None = None,
    allow_agent_approval: bool = False,
    reason: str | None = None,
    allow_empty_criteria: bool = False,
    materialize_todos: bool = True,
    allow_open_questions: bool = False,
    allow_empty_todos: bool = False,
    allow_lint_errors: bool = False,
    approval_source: str | None = None,
    runtime: CommandRuntime | None = None,
) -> dict[str, object]:
    """Apply the user-controlled approval decision to a stored plan version.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="approve plan for")
    _enforce_decision(
        plan_approve_decision(task, _current_lock(workspace_root, task.id))
    )
    running_runs = _running_runs(workspace_root, task)
    if running_runs:
        raise _running_run_conflict_error(
            task,
            running_runs[0],
            _current_lock(workspace_root, task.id),
            message=(
                "Plan approval is blocked because this task still has a "
                f"running {running_runs[0].run_type} run {running_runs[0].run_id}. "
                "Run `taskledger doctor`."
            ),
            error_code="APPROVAL_REQUIRED",
            exit_code=EXIT_CODE_APPROVAL_REQUIRED,
        )
    questions = list_questions(workspace_root, task.id)
    open_questions = _required_open_question_ids(questions)
    if open_questions and not allow_open_questions:
        raise _cli_error(
            "Plan approval is blocked by open planning questions: "
            + ", ".join(open_questions),
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    if allow_open_questions and not (reason or "").strip():
        raise _cli_error(
            "--allow-open-questions requires --reason.",
            EXIT_CODE_BAD_INPUT,
        )
    target = resolve_plan(workspace_root, task.id, version=version)
    if target.status != "proposed":
        raise _cli_error(
            "Only proposed plan versions can be approved. "
            f"v{target.plan_version} is {target.status}.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    stale_answer_ids = _stale_answer_question_ids(questions, target)
    if stale_answer_ids:
        error = _cli_error(
            "Plan approval is blocked by answered planning questions that are not "
            "reflected in this plan. Regenerate the plan from answers first: "
            + ", ".join(stale_answer_ids),
            EXIT_CODE_APPROVAL_REQUIRED,
        )
        error.taskledger_error_code = "APPROVAL_REQUIRED"
        raise error
    if not target.criteria and not allow_empty_criteria:
        raise _cli_error(
            "Plan approval requires at least one acceptance criterion.",
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    if allow_empty_criteria and not (reason or "").strip():
        raise _cli_error(
            "--allow-empty-criteria requires --reason.",
            EXIT_CODE_BAD_INPUT,
        )
    if not target.todos and not allow_empty_todos:
        raise _cli_error(
            "Plan approval requires at least one todo. "
            'Use --allow-empty-todos --reason "..." for trivial tasks.',
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    if allow_empty_todos and not (reason or "").strip():
        raise _cli_error(
            "--allow-empty-todos requires --reason.",
            EXIT_CODE_BAD_INPUT,
        )
    if not materialize_todos and not (reason or "").strip():
        raise _cli_error(
            "--no-materialize-todos requires --reason.",
            EXIT_CODE_BAD_INPUT,
        )
    approved_by = _approval_actor(
        actor_type=actor_type,
        actor_name=actor_name,
        note=note,
        allow_agent_approval=allow_agent_approval,
        reason=reason,
    )
    lint_payload = lint_plan(workspace_root, task.id, version=version, strict=False)
    if not lint_payload["passed"] and not allow_lint_errors:
        lint_error = _cli_error(
            "Plan approval is blocked by plan lint errors. "
            "Run `taskledger plan lint --version ...`.",
            EXIT_CODE_APPROVAL_REQUIRED,
        )
        lint_error.taskledger_error_code = "APPROVAL_REQUIRED"
        lint_error.taskledger_data = {
            **lint_error.taskledger_data,
            "details": {"plan_lint": lint_payload},
        }
        raise lint_error
    if allow_lint_errors and not (reason or "").strip():
        raise _cli_error(
            "--allow-lint-errors requires --reason.",
            EXIT_CODE_BAD_INPUT,
        )
    normalized_approval_source = _normalize_approval_source(approval_source)
    approval_note = (note or reason or "").strip()
    warnings: list[str] = []
    if normalized_approval_source is None:
        warnings.append(
            "Approval source missing; set --approval-source for stronger provenance."
        )
    approval_source_value = normalized_approval_source or "unknown"
    approved_hash = approved_plan_content_hash(target)
    for plan in list_plans(workspace_root, task.id):
        if plan.plan_version == target.plan_version:
            updated_plan = replace(
                plan,
                status="accepted",
                approved_at=utc_now_iso(),
                approved_by=approved_by,
                approval_note=approval_note,
                approval_source=approval_source_value,
                approved_plan_hash=approved_hash,
            )
        elif plan.status == "rejected":
            updated_plan = plan
        else:
            updated_plan = replace(plan, status="superseded")
        overwrite_plan(workspace_root, updated_plan)
    updated = replace(
        task,
        accepted_plan_version=target.plan_version,
        status_stage="approved",
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    materialized = 0
    if materialize_todos:
        materialized_result = materialize_plan_todos(
            workspace_root,
            updated.id,
            version=target.plan_version,
        )
        materialized = materialized_result["materialized_todos"]
        updated = resolve_task(workspace_root, updated.id)
    _append_event(
        workspace_root,
        updated.id,
        "plan.approved",
        {
            "plan_version": target.plan_version,
            "approved_by": approved_by.to_dict(),
            "approval_note": approval_note,
            "approval_source": approval_source_value,
            "approved_plan_hash": approved_hash,
        },
    )
    payload = _lifecycle_payload(
        "plan approve",
        updated,
        warnings=warnings,
        changed=True,
        plan_version=target.plan_version,
        result=f"materialized_todos={materialized}",
    )
    payload["materialized_todos"] = materialized
    payload["mandatory_todos"] = len(
        [
            todo
            for todo in load_todos(workspace_root, updated.id).todos
            if todo.mandatory
        ]
    )
    payload["next_action"] = "taskledger implement start"
    payload["approval_source"] = approval_source_value
    payload["approved_plan_hash"] = approved_hash
    return payload


_APPROVAL_SOURCES = {
    "explicit_chat",
    "initial_instruction",
    "harness_preapproved",
    "manual_override",
    "unknown",
}


def reject_plan(
    workspace_root: Path,
    task_ref: str,
    *,
    reason: str | None = None,
) -> dict[str, object]:
    """Reject the latest plan and return the task to plan review.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="reject plan for")
    _enforce_decision(
        plan_approve_decision(task, _current_lock(workspace_root, task.id))
    )
    latest = resolve_plan(workspace_root, task.id)
    overwrite_plan(workspace_root, replace(latest, status="rejected"))
    updated = replace(task, status_stage="plan_review", updated_at=utc_now_iso())
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "plan.rejected",
        {"plan_version": latest.plan_version, "reason": reason},
    )
    return _lifecycle_payload(
        "plan reject",
        updated,
        warnings=[],
        changed=True,
        plan_version=latest.plan_version,
    )


def revise_plan(
    workspace_root: Path,
    task_ref: str,
    *,
    runtime: CommandRuntime | None = None,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> dict[str, object]:
    """Start planning from plan review or safely stop implementation first.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="revise plan for")
    lock = _lock_for_mutation(workspace_root, task.id)
    run = (
        _optional_run(workspace_root, task, task.latest_implementation_run)
        if task.status_stage == "implementing"
        else None
    )
    _enforce_decision(plan_revise_decision(task, lock, run=run))

    if task.status_stage == "implementing":
        assert lock is not None
        assert run is not None
        resolved_actor = actor or _default_actor()
        holder = lock.holder
        holder_harness = lock.harness
        session_id = (
            harness.session_id if harness is not None else resolved_actor.session_id
        )
        if (
            holder.actor_type != resolved_actor.actor_type
            or holder.actor_name != resolved_actor.actor_name
            or (
                holder_harness is not None
                and harness is not None
                and holder_harness.name.casefold() != harness.name.casefold()
            )
            or (
                holder_harness is not None
                and holder_harness.session_id is not None
                and holder_harness.session_id != session_id
            )
        ):
            raise _cli_error(
                f"Current actor or harness does not own implementation lock "
                f"for {task.id}.",
                EXIT_CODE_LOCK_CONFLICT,
            )
        require_transition(task.status_stage, "plan_review")
        save_run(
            workspace_root,
            replace(
                run,
                status="aborted",
                finished_at=utc_now_iso(),
                summary="Implementation stopped to revise the accepted plan.",
            ),
        )
        _release_lock(
            workspace_root,
            task=task,
            expected_stage="implementing",
            run_id=run.run_id,
            target_stage="plan_review",
            event_name="stage.failed",
            extra_data={"reason": "plan revision started"},
            expected_lock_id=lock.lock_id,
        )

    return start_planning(
        workspace_root,
        task_ref,
        runtime=runtime,
        actor=actor,
        harness=harness,
    )


def _normalize_approval_source(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized not in _APPROVAL_SOURCES:
        raise _cli_error(
            "Invalid --approval-source value. Use one of: "
            + ", ".join(sorted(_APPROVAL_SOURCES - {"unknown"})),
            EXIT_CODE_BAD_INPUT,
        )
    return normalized


_PLANNING_GUIDANCE_WORKLOG_PREFIX = "Planning guidance viewed:"


def mark_planning_guidance_viewed(
    workspace_root: Path,
    task_ref: str,
) -> dict[str, object]:
    """Record that planning guidance was viewed during the active run.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="mark planning guidance viewed on")
    run = _optional_run(workspace_root, task, task.latest_planning_run)
    if run is None or run.run_type != "planning" or run.status != "running":
        return {"recorded": False, "run_id": None}
    if any(line.startswith(_PLANNING_GUIDANCE_WORKLOG_PREFIX) for line in run.worklog):
        return {"recorded": False, "run_id": run.run_id}
    updated = replace(
        run,
        worklog=(*run.worklog, f"{_PLANNING_GUIDANCE_WORKLOG_PREFIX} {utc_now_iso()}"),
    )
    save_run(workspace_root, updated)
    _append_event(
        workspace_root,
        task.id,
        "plan.guidance.viewed",
        {"run_id": run.run_id},
    )
    return {"recorded": True, "run_id": run.run_id}
