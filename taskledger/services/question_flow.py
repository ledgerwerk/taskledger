"""Question operations in the task planning workflow."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from taskledger.domain.models import ActorRef, HarnessRef, QuestionRecord
from taskledger.domain.policies import question_add_decision, question_mutation_decision
from taskledger.domain.states import (
    EXIT_CODE_APPROVAL_REQUIRED,
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_INVALID_TRANSITION,
    EXIT_CODE_MISSING,
)
from taskledger.ids import next_project_id
from taskledger.services.next_action_payload import (
    _required_open_question_ids,
    _stale_answer_question_ids,
)
from taskledger.services.plan_template import _planning_template_hints
from taskledger.services.run_store import _lock_for_mutation
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_events import default_actor as _default_actor
from taskledger.services.task_events import default_harness as _default_harness
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.services.task_queries import _latest_plan_or_none
from taskledger.storage.task_store import (
    list_questions,
    resolve_question,
    resolve_task,
    save_question,
)
from taskledger.timeutils import utc_now_iso


def add_question(
    workspace_root: Path,
    task_ref: str,
    *,
    text: str,
    required_for_plan: bool = False,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> QuestionRecord:
    """Add a question to a task with actor and plan-required metadata.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="add question to")
    _enforce_decision(
        question_add_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            actor_role="planner",
        )
    )
    question = QuestionRecord(
        id=next_project_id(
            "q",
            [item.id for item in list_questions(workspace_root, task.id)],
        ),
        task_id=task.id,
        question=text.strip(),
        plan_version=task.latest_plan_version,
        required_for_plan=required_for_plan,
        asked_by_actor=actor or _default_actor(),
        asked_in_harness=harness or _default_harness(),
    )
    save_question(workspace_root, question)
    _append_event(
        workspace_root,
        task.id,
        "question.added",
        {"question_id": question.id, "required_for_plan": required_for_plan},
    )
    return question


def add_questions(
    workspace_root: Path,
    task_ref: str,
    questions: Sequence[tuple[str, bool]],
    *,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
    allow_duplicates: bool = False,
) -> dict[str, object]:
    """Add multiple questions to a task and return their created records.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="add questions to")
    _enforce_decision(
        question_add_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            actor_role="planner",
        )
    )
    normalized = _normalize_question_batch(
        questions,
        allow_duplicates=allow_duplicates,
    )
    known_ids = [item.id for item in list_questions(workspace_root, task.id)]
    created_questions: list[QuestionRecord] = []
    for text, required_for_plan in normalized:
        question_id = next_project_id(
            "q",
            [*known_ids, *[item.id for item in created_questions]],
        )
        created_questions.append(
            QuestionRecord(
                id=question_id,
                task_id=task.id,
                question=text,
                plan_version=task.latest_plan_version,
                required_for_plan=required_for_plan,
                asked_by_actor=actor or _default_actor(),
                asked_in_harness=harness or _default_harness(),
            )
        )
    for question in created_questions:
        save_question(workspace_root, question)
        _append_event(
            workspace_root,
            task.id,
            "question.added",
            {
                "question_id": question.id,
                "required_for_plan": question.required_for_plan,
            },
        )
    return {
        "kind": "question_add_many",
        "task_id": task.id,
        "added_question_ids": [item.id for item in created_questions],
        "added": [item.to_dict() for item in created_questions],
    }


def answer_question(
    workspace_root: Path,
    task_ref: str,
    question_id: str,
    *,
    text: str,
    actor: ActorRef | None = None,
    answer_source: str = "user",
) -> QuestionRecord:
    """Record an answer and its source for one task question.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="answer question on")
    _enforce_decision(
        question_mutation_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            actor_role="user",
        )
    )
    stripped = text.strip()
    if not stripped:
        raise _cli_error(
            "Answer text must not be empty.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    question = resolve_question(workspace_root, task.id, question_id)
    resolved_actor = actor or ActorRef(actor_type="user", actor_name="user")
    normalized_source = answer_source.strip().lower() if answer_source else ""
    if question.required_for_plan and normalized_source not in {
        "explicit_user_chat",
        "user_file",
    }:
        raise _cli_error(
            "Required planning question requires explicit user source. "
            "Use --source explicit_user_chat after the user answers in chat.",
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    answered = replace(
        question,
        status="answered",
        answer=stripped,
        answered_at=utc_now_iso(),
        answered_by=resolved_actor.actor_name,
        answered_by_actor=resolved_actor,
        answer_source=normalized_source or None,
    )
    save_question(workspace_root, answered)
    _append_event(
        workspace_root,
        task.id,
        "question.answered",
        {"question_id": answered.id},
    )
    return answered


def answer_questions(
    workspace_root: Path,
    task_ref: str,
    answers: Mapping[str, str],
    *,
    actor: ActorRef | None = None,
    answer_source: str = "harness",
) -> dict[str, object]:
    """Record answers for multiple task questions.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="answer questions on")
    if not answers:
        raise _cli_error("At least one answer is required.", EXIT_CODE_BAD_INPUT)
    known = {item.id: item for item in list_questions(workspace_root, task.id)}
    unknown = [question_id for question_id in answers if question_id not in known]
    if unknown:
        raise _cli_error(
            "Unknown question ids: " + ", ".join(unknown),
            EXIT_CODE_MISSING,
        )
    empty = [question_id for question_id, text in answers.items() if not text.strip()]
    if empty:
        raise _cli_error(
            "Answer text must not be empty for: " + ", ".join(empty),
            EXIT_CODE_BAD_INPUT,
        )
    answered_ids: list[str] = []
    answered_questions: list[dict[str, object]] = []
    for question_id, text in answers.items():
        question = answer_question(
            workspace_root,
            task.id,
            question_id,
            text=text,
            actor=actor,
            answer_source=answer_source,
        )
        answered_ids.append(question.id)
        answered_questions.append(question.to_dict())
    status = question_status(workspace_root, task.id)
    payload = {
        "kind": "question_answer_many",
        "task_id": task.id,
        "answered_question_ids": answered_ids,
        "answered": answered_questions,
        "required_open": status["required_open"],
        "required_open_questions": status["required_open_questions"],
        "plan_regeneration_needed": status["plan_regeneration_needed"],
        "next_action": status["next_action"],
    }
    for key in (
        "template_command",
        "required_plan_fields",
        "recommended_plan_fields",
    ):
        if key in status:
            payload[key] = status[key]
    return payload


def question_status(workspace_root: Path, task_ref: str) -> dict[str, object]:
    """Summarize question status and plan regeneration requirements.

    Effects:
    filesystem-read
    """
    task = resolve_task(workspace_root, task_ref)
    questions = list_questions(workspace_root, task.id)
    required_open = _required_open_question_ids(questions)
    answered_required = [
        item.id
        for item in questions
        if item.status == "answered" and item.required_for_plan
    ]
    answered = [item for item in questions if item.status == "answered"]
    latest_plan = _latest_plan_or_none(workspace_root, task.id)
    answered_since_latest_plan = (
        _stale_answer_question_ids(questions, latest_plan)
        if latest_plan is not None
        else [item.id for item in answered]
    )
    regeneration_needed = bool(answered_since_latest_plan) and not required_open
    payload = {
        "kind": "question_status",
        "task_id": task.id,
        "required_open": len(required_open),
        "required_open_questions": required_open,
        "answered_required_questions": answered_required,
        "answered": len([item for item in questions if item.status == "answered"]),
        "answered_since_latest_plan": answered_since_latest_plan,
        "plan_regeneration_needed": regeneration_needed,
        "next_action": (
            "taskledger plan upsert --from-answers --file plan.md"
            if regeneration_needed
            else (
                "taskledger question answer-many --file answers.yaml"
                if required_open
                else "taskledger plan propose --file plan.md"
            )
        ),
    }
    if regeneration_needed:
        payload.update(_planning_template_hints(from_answers=True))
    return payload


def dismiss_question(
    workspace_root: Path,
    task_ref: str,
    question_id: str,
) -> QuestionRecord:
    """Dismiss an open question under the active planning policy.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="dismiss question on")
    _enforce_decision(
        question_mutation_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            actor_role="user",
        )
    )
    question = resolve_question(workspace_root, task.id, question_id)
    dismissed = replace(question, status="dismissed")
    save_question(workspace_root, dismissed)
    _append_event(
        workspace_root,
        task.id,
        "question.dismissed",
        {"question_id": dismissed.id},
    )
    return dismissed


def list_open_questions(workspace_root: Path, task_ref: str) -> dict[str, object]:
    """List open questions for a task.

    Effects:
    filesystem-read
    """
    task = resolve_task(workspace_root, task_ref)
    questions = [
        item.to_dict()
        for item in list_questions(workspace_root, task.id)
        if item.status == "open"
    ]
    return {"kind": "task_questions", "task_id": task.id, "questions": questions}


def _normalize_question_batch(
    questions: Sequence[tuple[str, bool]],
    *,
    allow_duplicates: bool,
) -> list[tuple[str, bool]]:
    if not questions:
        raise _cli_error("At least one question is required.", EXIT_CODE_BAD_INPUT)
    normalized: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for index, (text, required_for_plan) in enumerate(questions, start=1):
        stripped = text.strip()
        if not stripped:
            raise _cli_error(
                f"Question text must not be empty for item {index}.",
                EXIT_CODE_BAD_INPUT,
            )
        key = stripped.casefold()
        if not allow_duplicates and key in seen:
            raise _cli_error(
                f"Duplicate question text in batch: {stripped}",
                EXIT_CODE_BAD_INPUT,
            )
        seen.add(key)
        normalized.append((stripped, required_for_plan))
    return normalized
