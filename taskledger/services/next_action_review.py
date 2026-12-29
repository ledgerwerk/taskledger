from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from taskledger.domain.models import TaskLock
from taskledger.services.actors import resolve_effective_identity
from taskledger.storage.task_store import list_handoffs


@dataclass(frozen=True, slots=True)
class _ReviewHandoffAction:
    reason: str
    next_item: dict[str, object]
    progress: dict[str, object]
    lock_warning: str | None


def _claimed_review_handoff_action(
    workspace_root: Path,
    task_id: str,
    lock: TaskLock | None,
) -> _ReviewHandoffAction | None:
    actor, harness = resolve_effective_identity(workspace_root, cwd=workspace_root)
    for handoff in reversed(list_handoffs(workspace_root, task_id)):
        if handoff.status != "claimed" or handoff.mode != "review":
            continue
        if handoff.claimed_by is None or handoff.claimed_in_harness is None:
            continue
        if (handoff.claimed_by.actor_type, handoff.claimed_by.actor_name) != (
            actor.actor_type,
            actor.actor_name,
        ):
            continue
        if (
            handoff.claimed_by.session_id
            and handoff.claimed_by.session_id != actor.session_id
        ):
            continue
        if handoff.claimed_in_harness.name != harness.name:
            continue
        if (
            handoff.claimed_in_harness.session_id
            and handoff.claimed_in_harness.session_id != harness.session_id
        ):
            continue
        run_id = handoff.focus_run_id or "latest implementation run"
        progress: dict[str, object] = {
            "review_handoff": {
                "handoff_id": handoff.handoff_id,
                "run_id": handoff.focus_run_id,
            }
        }
        return _ReviewHandoffAction(
            reason=(
                f"Review handoff {handoff.handoff_id} is claimed; implementation "
                "ownership remains with its current holder."
            ),
            next_item={
                "kind": "handoff",
                "id": handoff.handoff_id,
                "handoff_id": handoff.handoff_id,
                "mode": "review",
                "context_for": handoff.context_for or "reviewer",
                "scope": handoff.scope,
                "run_id": handoff.focus_run_id,
                "todo_id": handoff.todo_id,
            },
            progress=progress,
            lock_warning=(
                f"Implementation run {run_id} may remain locked by another harness; "
                "this does not block read-only review."
                if lock is not None
                else None
            ),
        )
    return None


def _lock_warning_for_action(
    lock: TaskLock | None,
    diagnostics_dict: dict[str, object] | None,
) -> str | None:
    if lock is None or diagnostics_dict is None:
        return None
    classification = diagnostics_dict.get("classification")
    if classification in {
        "active_dead_local_process",
        "expired",
        "active_current_execution",
        "active_same_actor",
    }:
        return None
    holder = lock.holder
    pid_part = f" pid={holder.pid}" if holder.pid else ""
    host_part = f" host={holder.host}" if holder.host else ""
    return (
        f"Warning: task has an active lock held by "
        f"{holder.actor_type}:{holder.actor_name}{host_part}{pid_part}. "
        "Do not take over from another live holder; inspect with "
        "taskledger lock show or use a handoff."
    )
