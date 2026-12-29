from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from taskledger.domain.models import TaskLock, TaskRecord, TaskRunRecord
from taskledger.domain.states import (
    EXIT_CODE_APPROVAL_REQUIRED,
    EXIT_CODE_INVALID_TRANSITION,
    EXIT_CODE_LOCK_CONFLICT,
)


@dataclass(frozen=True)
class Decision:
    """Immutable policy outcome.

    Effects:
    pure
    """

    allowed: bool
    code: str
    message: str
    blocking_refs: tuple[str, ...] = ()
    details: dict[str, object] = field(default_factory=dict)
    exit_code: int = 0

    @property
    def ok(self) -> bool:
        """Expose the decision's allowed state.

        Effects:
        pure

        post[]: __return__ == self.allowed
        """
        return self.allowed

    @property
    def reason(self) -> str:
        """Expose the decision message as its reason.

        Effects:
        pure

        post[]: __return__ == self.message
        """
        return self.message


PolicyDecision = Decision

_METADATA_EDIT_STAGES = frozenset({"draft", "plan_review", "approved"})
_IMPL_STAGES = frozenset({"approved", "failed_validation", "implementing"})


@dataclass(frozen=True)
class PolicyContext:
    """Inputs used to derive a task policy decision.

    Effects:
    pure
    """

    task: TaskRecord
    lock: TaskLock | None
    run: TaskRunRecord | None
    active_stage: str | None


def derive_active_stage(
    lock: TaskLock | None,
    runs: Iterable[TaskRunRecord],
) -> str | None:
    """Find the stage of a running run that matches the lock.

    Effects:
    pure

    post[]: __return__ is None or (lock is not None and __return__ == lock.run_type)
    """
    if lock is None:
        return None
    for run in runs:
        if (
            run.run_id == lock.run_id
            and run.run_type == lock.run_type
            and run.status == "running"
        ):
            return run.run_type
    return None


def build_policy_context(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    run: TaskRunRecord | None = None,
) -> PolicyContext:
    """Build a context while preserving the supplied records.

    Effects:
    pure

    post[]: __return__.task is task
    post[]: __return__.lock is lock
    post[]: __return__.run is run
    """
    active_stage = (
        (derive_active_stage(lock, (run,)) if run is not None else lock.run_type)
        if lock is not None
        else None
    )
    return PolicyContext(task=task, lock=lock, run=run, active_stage=active_stage)


def _policy_decision(ok: bool, reason: str, exit_code: int) -> Decision:
    return Decision(
        allowed=ok,
        code="OK" if ok else "POLICY_DENIED",
        message=reason,
        exit_code=exit_code,
    )


def _with_denial_code(decision: Decision, code: str) -> Decision:
    if decision.allowed:
        return decision
    return replace(decision, code=code)


def can_finish_implementation(
    task: TaskRecord,
    run: TaskRunRecord,
    ledger: object,
) -> Decision:
    """Check whether implementation can finish under its matching lock.

    Effects:
    pure
    """
    return _with_denial_code(
        implementation_mutation_decision(
            task,
            getattr(ledger, "lock", None),
            run=run,
            action="finish implementation",
        ),
        "RUN_LOCK_MISMATCH",
    )


def metadata_edit_decision(task: TaskRecord, lock: TaskLock | None) -> Decision:
    """Decide whether task metadata may be edited.

    Effects:
    pure

    post[]: not __return__.allowed or task.status_stage in _METADATA_EDIT_STAGES
    post[]: not __return__.allowed or lock is None
    """
    ctx = build_policy_context(task, lock)
    if ctx.task.status_stage not in _METADATA_EDIT_STAGES:
        return _policy_decision(
            False,
            "Task metadata can only be edited in draft, plan_review, or approved.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if ctx.active_stage is not None:
        return _policy_decision(
            False,
            (
                f"Task {ctx.task.id} is locked for {ctx.active_stage}. "
                "Break the lock explicitly before editing metadata."
            ),
            EXIT_CODE_LOCK_CONFLICT,
        )
    return _policy_decision(True, "Task metadata can be edited.", 0)


def todo_add_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    actor_role: str,
) -> Decision:
    """Decide whether a todo may be added in the current stage.

    Effects:
    pure

    post[]: __return__.allowed == (__return__.code == "OK")
    """
    ctx = build_policy_context(task, lock)
    if ctx.active_stage == "planning":
        return _active_stage_lock_decision(
            ctx,
            expected_stage="planning",
            action="add todos during planning",
        )
    if ctx.active_stage == "implementation" and ctx.task.status_stage in {
        "approved",
        "implementing",
        "failed_validation",
    }:
        return _active_stage_lock_decision(
            ctx,
            expected_stage="implementing",
            action="add todos during implementation",
        )
    if ctx.active_stage is not None or ctx.task.status_stage not in {
        "draft",
        "plan_review",
        "approved",
    }:
        return _policy_decision(
            False,
            "Todos can only be added before implementation starts.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return _policy_decision(True, f"{actor_role} can add a todo.", 0)


def todo_toggle_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    actor_role: str,
) -> Decision:
    """Decide whether a todo may be toggled by this actor.

    Effects:
    pure

    post[]: __return__.allowed == (__return__.code == "OK")
    """
    ctx = build_policy_context(task, lock)
    if ctx.active_stage == "implementation":
        return _active_stage_lock_decision(
            ctx,
            expected_stage="implementing",
            action="toggle todos during implementation",
        )
    if ctx.active_stage == "validation" or ctx.task.status_stage in {
        "cancelled",
        "done",
    }:
        return _policy_decision(
            False,
            f"Todos cannot be toggled while the task is {ctx.task.status_stage}.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if actor_role != "user":
        return _policy_decision(
            False,
            "Only the user may toggle todos outside implementation.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return _policy_decision(True, f"{actor_role} can toggle todos.", 0)


def question_add_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    actor_role: str,
) -> Decision:
    """Decide whether a question may be added during planning.

    Effects:
    pure

    post[]: __return__.allowed == (__return__.code == "OK")
    """
    ctx = build_policy_context(task, lock)
    if ctx.active_stage not in {None, "planning"} or ctx.task.status_stage not in {
        "draft",
        "plan_review",
    }:
        return _policy_decision(
            False,
            "Questions can only be added during planning or plan review.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if ctx.active_stage == "planning" and actor_role != "user":
        return _active_stage_lock_decision(
            ctx,
            expected_stage="planning",
            action="add questions during planning",
        )
    return _policy_decision(True, f"{actor_role} can add a question.", 0)


def question_mutation_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    actor_role: str,
) -> Decision:
    """Decide whether a question may be updated during planning.

    Effects:
    pure

    post[]: __return__.allowed == (__return__.code == "OK")
    """
    ctx = build_policy_context(task, lock)
    if ctx.active_stage not in {None, "planning"} or ctx.task.status_stage not in {
        "draft",
        "plan_review",
    }:
        return _policy_decision(
            False,
            "Questions can only be updated during planning or plan review.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if ctx.active_stage == "planning" and actor_role != "user":
        return _active_stage_lock_decision(
            ctx,
            expected_stage="planning",
            action="update questions during planning",
        )
    return _policy_decision(True, f"{actor_role} can update the question.", 0)


def plan_propose_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    run: TaskRunRecord | None,
) -> Decision:
    """Require a matching running planning run and lock for a proposal.

    Effects:
    pure

    post[]: not __return__.allowed or task.status_stage in {"draft", "plan_review"}
    post[]: not __return__.allowed or (lock is not None and run is not None)
    post[]: not __return__.allowed or run.status == "running"
    post[]: not __return__.allowed or run.run_type == lock.run_type == "planning"
    post[]: not __return__.allowed or lock.run_id == run.run_id
    """
    ctx = build_policy_context(task, lock, run=run)
    if (
        ctx.task.status_stage not in {"draft", "plan_review"}
        or ctx.active_stage != "planning"
    ):
        if ctx.task.status_stage == "plan_review" and ctx.active_stage is None:
            next_commands = (
                "taskledger plan check --file ./plan.md",
                "taskledger plan upsert --auto-revise --file ./plan.md",
            )
            return Decision(
                allowed=False,
                code="POLICY_DENIED",
                message=(
                    "Plan proposals require active planning.\n\n"
                    "This task is in plan_review and has no active planning run.\n"
                    "If the workspace draft is already edited, submit it safely with:\n"
                    "  taskledger plan check --file ./plan.md\n"
                    "  taskledger plan upsert --auto-revise --file ./plan.md\n\n"
                    "To start from the proposed plan, export it first to "
                    "a separate file:\n"
                    "  taskledger plan export --version latest --file "
                    "./plan.revision.md\n"
                    "  # edit and check ./plan.revision.md\n"
                    "  taskledger plan upsert --auto-revise --file "
                    "./plan.revision.md\n\n"
                    "Do not edit files under `.ledger/taskledger/` directly."
                ),
                details={
                    "remediation": (
                        "Check the edited workspace draft, then submit it with "
                        "`taskledger plan upsert --auto-revise --file ./plan.md`. "
                        "If starting from the stored plan, export to a separate "
                        "workspace path before editing."
                    ),
                    "next_commands": list(next_commands),
                },
                exit_code=EXIT_CODE_INVALID_TRANSITION,
            )
        return _policy_decision(
            False,
            "Plan proposals require active planning.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if ctx.run is None or ctx.run.run_type != "planning" or ctx.run.status != "running":
        return _policy_decision(
            False,
            "Plan proposals require an active planning run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return _active_stage_lock_decision(
        ctx,
        expected_stage="planning",
        action="propose a plan",
        expected_run_id=ctx.run.run_id,
    )


def plan_command_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    run: TaskRunRecord | None,
) -> Decision:
    """Require a matching running planning run and lock for a plan command.

    Effects:
    pure

    post[]: __return__.allowed == (__return__.code == "OK")
    """
    ctx = build_policy_context(task, lock, run=run)
    if (
        ctx.task.status_stage not in {"draft", "plan_review"}
        or ctx.active_stage != "planning"
    ):
        return _policy_decision(
            False,
            "Plan commands require active planning.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if ctx.run is None or ctx.run.run_type != "planning" or ctx.run.status != "running":
        return _policy_decision(
            False,
            "Plan commands require an active planning run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return _active_stage_lock_decision(
        ctx,
        expected_stage="planning",
        action="run a planning command",
        expected_run_id=ctx.run.run_id,
    )


def plan_approve_decision(task: TaskRecord, lock: TaskLock | None) -> Decision:
    """Decide whether the plan can enter approval.

    Effects:
    pure

    post[]: __return__.allowed == (task.status_stage == "plan_review" and lock is None)
    """
    ctx = build_policy_context(task, lock)
    if ctx.task.status_stage != "plan_review":
        return _policy_decision(
            False,
            "Plan approval requires plan_review state.",
            EXIT_CODE_APPROVAL_REQUIRED,
        )
    if ctx.active_stage is not None:
        return _policy_decision(
            False,
            (
                f"Task {ctx.task.id} still has a {ctx.active_stage} lock. "
                "Break it before plan review actions."
            ),
            EXIT_CODE_LOCK_CONFLICT,
        )
    return _policy_decision(True, "Plan can be approved.", 0)


def _plan_revision_ready(
    task: TaskRecord,
    lock: TaskLock | None,
    run: TaskRunRecord | None,
) -> bool:
    if task.status_stage == "plan_review":
        return lock is None
    return (
        task.status_stage == "implementing"
        and task.latest_implementation_run is not None
        and lock is not None
        and lock.stage == "implementing"
        and run is not None
        and run.task_id == task.id
        and run.run_id == task.latest_implementation_run
        and run.run_type == "implementation"
        and run.status == "running"
        and lock.run_id == run.run_id
    )


def plan_revise_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    run: TaskRunRecord | None = None,
) -> Decision:
    """Decide whether a proposed plan can be revised safely.

    Effects:
    pure

    post[]: __return__.allowed == _plan_revision_ready(task, lock, run)
    """
    ctx = build_policy_context(task, lock, run=run)
    if ctx.task.status_stage == "plan_review":
        if ctx.active_stage is not None:
            return _policy_decision(
                False,
                (
                    f"Task {ctx.task.id} still has a {ctx.active_stage} lock. "
                    "Break it before revising the plan."
                ),
                EXIT_CODE_LOCK_CONFLICT,
            )
        return _policy_decision(True, "Plan can be revised.", 0)
    if ctx.task.status_stage != "implementing":
        return _policy_decision(
            False,
            "Plan revision requires plan_review or active implementation state.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if (
        ctx.run is None
        or ctx.run.run_type != "implementation"
        or ctx.run.status != "running"
        or ctx.task.latest_implementation_run != ctx.run.run_id
    ):
        return _policy_decision(
            False,
            "Implementation plan revision requires the latest running "
            "implementation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if (
        ctx.lock is None
        or ctx.lock.stage != "implementing"
        or ctx.lock.run_id != ctx.run.run_id
    ):
        return _policy_decision(
            False,
            "Implementation plan revision requires its matching active lock.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    return _policy_decision(True, "Plan can be revised from implementation.", 0)


def implementation_mutation_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    run: TaskRunRecord | None,
    action: str,
) -> Decision:
    """Require a matching running implementation run and lock.

    Effects:
    pure

    post[]: not __return__.allowed or task.status_stage in _IMPL_STAGES
    post[]: not __return__.allowed or (lock is not None and run is not None)
    post[]: not __return__.allowed or run.status == "running"
    post[]: not __return__.allowed or run.run_type == lock.run_type == "implementation"
    post[]: not __return__.allowed or lock.run_id == run.run_id
    """
    ctx = build_policy_context(task, lock, run=run)
    if (
        ctx.task.status_stage not in _IMPL_STAGES
        or ctx.active_stage != "implementation"
    ):
        return _policy_decision(
            False,
            f"{action} requires active implementation.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if (
        ctx.run is None
        or ctx.run.run_type != "implementation"
        or ctx.run.status != "running"
    ):
        return _policy_decision(
            False,
            f"{action} requires an active implementation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return _active_stage_lock_decision(
        ctx,
        expected_stage="implementing",
        action=action,
        expected_run_id=ctx.run.run_id,
    )


def validation_check_decision(
    task: TaskRecord,
    lock: TaskLock | None,
    *,
    run: TaskRunRecord | None,
) -> Decision:
    """Require a matching running validation run and lock.

    Effects:
    pure

    post[]: not __return__.allowed or task.status_stage == "implemented"
    post[]: not __return__.allowed or (lock is not None and run is not None)
    post[]: not __return__.allowed or run.status == "running"
    post[]: not __return__.allowed or run.run_type == lock.run_type == "validation"
    post[]: not __return__.allowed or lock.run_id == run.run_id
    """
    ctx = build_policy_context(task, lock, run=run)
    if ctx.task.status_stage != "implemented" or ctx.active_stage != "validation":
        return _policy_decision(
            False,
            "Validation checks require active validation.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if (
        ctx.run is None
        or ctx.run.run_type != "validation"
        or ctx.run.status != "running"
    ):
        return _policy_decision(
            False,
            "Validation checks require an active validation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    return _active_stage_lock_decision(
        ctx,
        expected_stage="validating",
        action="record validation checks",
        expected_run_id=ctx.run.run_id,
    )


def _active_stage_lock_decision(
    ctx: PolicyContext,
    *,
    expected_stage: str,
    action: str,
    expected_run_id: str | None = None,
) -> Decision:
    if ctx.lock is None:
        return _policy_decision(
            False,
            f"Task {ctx.task.id} needs an active {expected_stage} lock to {action}.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    expected_run_type = {
        "planning": "planning",
        "implementing": "implementation",
        "validating": "validation",
    }[expected_stage]
    if ctx.lock.run_type != expected_run_type:
        return _policy_decision(
            False,
            f"Task {ctx.task.id} is locked for {ctx.lock.stage}, not {expected_stage}.",
            EXIT_CODE_LOCK_CONFLICT,
        )
    if expected_run_id is not None and ctx.lock.run_id != expected_run_id:
        return _policy_decision(
            False,
            (
                f"Task {ctx.task.id} has a {expected_stage} lock for "
                f"{ctx.lock.run_id}, "
                f"not {expected_run_id}."
            ),
            EXIT_CODE_LOCK_CONFLICT,
        )
    return _policy_decision(True, f"Task can {action}.", 0)


def require_known_actor_role(actor_role: str) -> str:
    """Validate and preserve a supported actor role.

    Effects:
    pure

    post[]: __return__ == actor_role
    """
    if actor_role not in {"planner", "implementer", "user"}:
        raise ValueError(f"Unsupported actor role: {actor_role}")
    return actor_role
