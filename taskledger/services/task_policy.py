"""Shared task lifecycle gates and policy error handling."""

from __future__ import annotations

from taskledger.domain.models import TaskRecord
from taskledger.domain.policies import Decision
from taskledger.domain.states import EXIT_CODE_INVALID_TRANSITION
from taskledger.domain.task import is_archived_task
from taskledger.errors import LaunchError, make_launch_error


def cli_error(message: str, exit_code: int) -> LaunchError:
    """Construct the policy error using the public exception taxonomy.

    Effects:
    pure
    """
    return make_launch_error(message, exit_code)


def enforce_decision(decision: Decision) -> None:
    """Raise the error represented by a denied policy decision.

    Effects:
    pure
    """
    if decision.ok:
        return
    error = cli_error(decision.reason, decision.exit_code)
    if decision.details:
        error.taskledger_data = dict(decision.details)
        next_commands = decision.details.get("next_commands")
        if isinstance(next_commands, list) and next_commands:
            error.taskledger_remediation = [
                str(item) for item in next_commands if str(item).strip()
            ]
    raise error


def ensure_not_archived(task: TaskRecord, *, operation: str) -> None:
    """Reject operations on archived tasks with a lifecycle error.

    Effects:
    pure
    """
    if not is_archived_task(task):
        return
    raise cli_error(
        (
            f"Cannot {operation} archived task {task.id}. "
            f"Use taskledger task unarchive {task.id} first."
        ),
        EXIT_CODE_INVALID_TRANSITION,
    )
