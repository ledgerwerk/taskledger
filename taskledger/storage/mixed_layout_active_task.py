"""Reviewed active-task decisions for mixed-layout recovery."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from taskledger.errors import LaunchError
from taskledger.storage.atomic import atomic_write_text
from taskledger.storage.yaml_store import dump_yaml_object_text


def _prepare_active_task_references(
    paths: Any,
    plan: Any,
    plan_changed: Callable[[str, str | None], LaunchError],
) -> list[dict[str, object]]:
    active_references = list(plan.active_references)
    decision = plan.active_task_decision
    if decision is None:
        return active_references
    active_path = paths.active_task_path
    if active_path.is_symlink() or not active_path.is_file():
        raise plan_changed(plan.plan_id, None)
    before_bytes = active_path.read_bytes()
    source_sha256 = decision.get("source_sha256")
    if hashlib.sha256(before_bytes).hexdigest() != source_sha256:
        raise plan_changed(plan.plan_id, None)
    after_state = decision.get("after_state")
    if after_state is None:
        after_bytes = None
    elif isinstance(after_state, dict):
        after_bytes = dump_yaml_object_text(after_state).encode("utf-8")
    else:
        raise LaunchError("Reviewed active-task decision is invalid.")
    active_references.append(
        {
            "path": "active-task",
            "field": "decision",
            "decision": decision.get("decision"),
            "source_sha256": source_sha256,
            "before_contents_base64": base64.b64encode(before_bytes).decode("ascii"),
            "after_contents_base64": (
                base64.b64encode(after_bytes).decode("ascii")
                if after_bytes is not None
                else None
            ),
            "status": "pending",
        }
    )
    return active_references


def _active_task_candidate_details(
    action: dict[str, object],
) -> list[dict[str, object]]:
    candidate = action.get("candidate")
    historical = action.get("historical_owner")
    proposed = action.get("proposed")
    if not all(isinstance(item, dict) for item in (candidate, historical, proposed)):
        return []
    assert isinstance(candidate, dict)
    assert isinstance(historical, dict)
    assert isinstance(proposed, dict)
    return [
        {
            "generation": "historical",
            "task_uuid": historical.get("task_uuid"),
            "task_id": historical.get("task_id"),
            "title": historical.get("title"),
            "status_stage": historical.get("status_stage"),
            "created_at": historical.get("created_at"),
            "updated_at": historical.get("updated_at"),
            "path": historical.get("path"),
            "source_fingerprint": historical.get("bundle_fingerprint"),
        },
        {
            "generation": "later",
            "task_uuid": proposed.get("task_uuid"),
            "task_id": proposed.get("task_id"),
            "title": candidate.get("title"),
            "status_stage": candidate.get("status_stage"),
            "created_at": candidate.get("created_at"),
            "updated_at": candidate.get("updated_at"),
            "path": action.get("old"),
            "source_fingerprint": action.get("source_fingerprint"),
        },
    ]


def _plan_active_references(
    paths: Any,
    final_inventory: Any,
    reused_aliases: set[str],
    reallocations: list[dict[str, object]],
) -> tuple[tuple[dict[str, object], ...], tuple[dict[str, object], ...]]:
    from taskledger.storage.bundle_reads import read_active_task_state_raw

    actions_by_alias = {
        str(action["old_alias"]): action
        for action in reallocations
        if isinstance(action.get("old_alias"), str)
    }
    try:
        state = read_active_task_state_raw(paths)
    except LaunchError as exc:
        error_row: dict[str, object] = {
            "path": "active-task",
            "field": "state",
            "decision": "blocked",
            "reason": str(exc),
            "code": exc.code,
        }
        blocker: dict[str, object] = {
            "code": exc.code or "ACTIVE_TASK_STATE_UNREADABLE",
            "message": str(exc),
            "details": {"path": str(paths.active_task_path), "cause_code": exc.code},
        }
        return (error_row,), (blocker,)
    if state is None:
        return (), ()

    source_sha256 = hashlib.sha256(paths.active_task_path.read_bytes()).hexdigest()
    references: list[dict[str, object]] = []
    blockers: list[dict[str, object]] = []
    for field, task_id, task_uuid in (
        ("task_id", state.task_id, state.task_uuid),
        ("previous_task_id", state.previous_task_id, state.previous_task_uuid),
    ):
        if task_id is None and task_uuid is None:
            continue
        target: Any | None = None
        basis: str | None = None
        reason: str | None = None
        if task_uuid is not None:
            try:
                parsed_uuid = UUID(task_uuid)
            except ValueError:
                parsed_uuid = None
            if parsed_uuid is not None and str(parsed_uuid) == task_uuid:
                target = final_inventory.by_uuid.get(parsed_uuid)
            if target is None or target.state != "live":
                target = None
                reason = "explicit task UUID does not identify a proposed live task"
            else:
                basis = "explicit_uuid"
        elif task_id in reused_aliases:
            reason = (
                "ID-only active-task reference is ambiguous across reused identities"
            )
        else:
            target = final_inventory.by_task_id.get(task_id or "")
            if target is None or target.state != "live":
                target = None
                reason = "task ID does not identify a proposed live task"
            else:
                basis = "unique_legacy_claim"
        decision = "stable" if target is not None else "blocked"
        reference_row: dict[str, object] = {
            "path": "active-task",
            "field": field,
            "stored_task_id": task_id,
            "stored_task_uuid": task_uuid,
            "resolved_task_id": target.task_id if target is not None else None,
            "resolved_task_uuid": str(target.task_uuid) if target is not None else None,
            "decision": decision,
            "basis": basis,
            "source_sha256": source_sha256,
        }
        if reason is not None:
            reference_row["reason"] = reason
        references.append(reference_row)
        if decision == "blocked":
            ambiguous = task_uuid is None and task_id in reused_aliases
            code = (
                "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS"
                if ambiguous
                else "TASKLEDGER_ACTIVE_TASK_REFERENCE_INVALID"
            )
            active_details: dict[str, object] = {
                "path": str(paths.active_task_path),
                "field": field,
                "task_id": task_id,
                "task_uuid": task_uuid,
                "reason": reason,
                "remediation": (
                    "Review `--active-task clear` or "
                    "`--active-task-rebind <proposed-UUIDv7>`."
                ),
            }
            candidate_action = actions_by_alias.get(str(task_id))
            if candidate_action is not None:
                active_details["candidates"] = _active_task_candidate_details(
                    candidate_action
                )
            blockers.append(
                {
                    "code": code,
                    "message": f"Cannot safely resolve active-task reference {field}.",
                    "details": active_details,
                }
            )
    return tuple(references), tuple(blockers)


def _active_task_decision_blocked(
    paths: Any,
    active_references: tuple[dict[str, object], ...],
    active_blockers: tuple[dict[str, object], ...],
    message: str,
    *,
    details: dict[str, object] | None = None,
) -> tuple[
    tuple[dict[str, object], ...],
    tuple[dict[str, object], ...],
    None,
]:
    blocker: dict[str, object] = {
        "code": "TASKLEDGER_ACTIVE_TASK_DECISION_INVALID",
        "message": message,
        "details": details or {"path": str(paths.active_task_path)},
    }
    return active_references, (*active_blockers, blocker), None


def _active_task_protected_paths(
    paths: Any,
    active_references: tuple[dict[str, object], ...],
    reallocations: list[dict[str, object]],
    ambiguous_fields: set[str],
) -> tuple[set[Path], str | None]:
    actions_by_alias = {
        str(action["old_alias"]): action
        for action in reallocations
        if isinstance(action.get("old_alias"), str)
    }
    protected_paths: set[Path] = set()
    for reference in active_references:
        if reference.get("field") not in ambiguous_fields:
            continue
        action = actions_by_alias.get(str(reference.get("stored_task_id")))
        if action is None:
            return (
                protected_paths,
                "An ambiguous active task has no recovery identity action.",
            )
        old = action.get("old")
        historical_owner = action.get("historical_owner")
        if isinstance(old, str):
            protected_paths.add(paths.ledger_dir / old)
        if isinstance(historical_owner, dict) and isinstance(
            historical_owner.get("path"), str
        ):
            protected_paths.add(paths.ledger_dir / str(historical_owner["path"]))
    return protected_paths, None


def _active_task_rebind_target(
    final_inventory: Any,
    reallocations: list[dict[str, object]],
    active_task_rebind_uuid: str,
    ambiguous_fields: set[str],
) -> tuple[Any | None, str | None]:
    try:
        parsed_uuid = UUID(active_task_rebind_uuid)
    except ValueError:
        return None, "--active-task-rebind must be a live UUIDv7 task identity."
    if (
        str(parsed_uuid) != active_task_rebind_uuid
        or parsed_uuid.version != 7
        or ambiguous_fields != {"task_id"}
    ):
        return None, (
            "Rebinding requires one ambiguous primary task pointer and a canonical "
            "UUIDv7."
        )
    proposed_uuids = {
        str(proposed["task_uuid"])
        for action in reallocations
        if isinstance((proposed := action.get("proposed")), dict)
        and isinstance(proposed.get("task_uuid"), str)
    }
    target_identity = final_inventory.by_uuid.get(parsed_uuid)
    if (
        target_identity is None
        or target_identity.state != "live"
        or str(parsed_uuid) not in proposed_uuids
    ):
        return None, "--active-task-rebind must identify a proposed live task."
    return target_identity, None


def _active_task_running_runs(
    paths: Any, protected_paths: set[Path]
) -> tuple[list[dict[str, str]], str | None]:
    from taskledger.storage.physical_runs import list_physical_runs_from_paths

    active_runs: list[dict[str, str]] = []
    try:
        for task_directory in sorted(protected_paths):
            for run in list_physical_runs_from_paths(paths, task_directory):
                if run.status == "running":
                    active_runs.append(
                        {
                            "task_path": task_directory.relative_to(
                                paths.ledger_dir
                            ).as_posix(),
                            "run_id": run.run_id,
                        }
                    )
    except LaunchError as exc:
        return [], f"Cannot verify active run protection: {exc}."
    return active_runs, None


def _review_active_task_references(
    active_references: tuple[dict[str, object], ...],
    active_blockers: tuple[dict[str, object], ...],
    decision: str,
    target_task_id: str | None,
    target_task_uuid: str | None,
) -> tuple[tuple[dict[str, object], ...], tuple[dict[str, object], ...]]:
    references: list[dict[str, object]] = []
    for reference in active_references:
        row = dict(reference)
        if decision == "clear":
            row.update(
                {
                    "decision": "clear",
                    "basis": "operator_reviewed_clear",
                    "resolved_task_id": None,
                    "resolved_task_uuid": None,
                    "reason": "active-task pointer will be cleared by explicit review",
                }
            )
        elif row.get("field") == "task_id":
            row.update(
                {
                    "decision": "rebind",
                    "basis": "operator_reviewed_rebind",
                    "resolved_task_id": target_task_id,
                    "resolved_task_uuid": target_task_uuid,
                }
            )
        references.append(row)
    if decision == "clear":
        blockers = tuple(
            blocker
            for blocker in active_blockers
            if blocker.get("code")
            not in {
                "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS",
                "TASKLEDGER_ACTIVE_TASK_REFERENCE_INVALID",
            }
        )
    else:
        blockers = tuple(
            blocker
            for blocker in active_blockers
            if not (
                blocker.get("code")
                == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS"
                and isinstance((details := blocker.get("details")), dict)
                and details.get("field") == "task_id"
            )
        )
    return tuple(references), blockers


def _plan_active_task_decision(
    paths: Any,
    final_inventory: Any,
    reallocations: list[dict[str, object]],
    active_references: tuple[dict[str, object], ...],
    active_blockers: tuple[dict[str, object], ...],
    *,
    active_task: str | None,
    active_task_rebind_uuid: str | None,
) -> tuple[
    tuple[dict[str, object], ...],
    tuple[dict[str, object], ...],
    dict[str, object] | None,
]:
    from dataclasses import replace

    from taskledger.storage.bundle_reads import read_active_task_state_raw

    if active_task is None and active_task_rebind_uuid is None:
        return active_references, active_blockers, None
    if (active_task is not None) == (active_task_rebind_uuid is not None):
        return _active_task_decision_blocked(
            paths,
            active_references,
            active_blockers,
            "Choose only one active-task decision: clear or rebind.",
        )
    if active_task is not None and active_task != "clear":
        return _active_task_decision_blocked(
            paths,
            active_references,
            active_blockers,
            "The only supported --active-task value is clear.",
        )
    try:
        state = read_active_task_state_raw(paths)
    except LaunchError as exc:
        return _active_task_decision_blocked(
            paths,
            active_references,
            active_blockers,
            f"Cannot review an unreadable active-task pointer: {exc}.",
        )
    if state is None:
        return _active_task_decision_blocked(
            paths,
            active_references,
            active_blockers,
            "There is no active-task pointer to resolve.",
        )
    try:
        before_bytes = paths.active_task_path.read_bytes()
    except OSError as exc:
        return _active_task_decision_blocked(
            paths,
            active_references,
            active_blockers,
            f"Cannot read active-task pointer bytes: {exc}.",
        )
    source_sha256 = hashlib.sha256(before_bytes).hexdigest()
    if any(item.get("source_sha256") != source_sha256 for item in active_references):
        return _active_task_decision_blocked(
            paths,
            active_references,
            active_blockers,
            "Active-task pointer changed while recovery was being planned.",
        )
    ambiguous_fields = {
        str(details.get("field"))
        for blocker in active_blockers
        if blocker.get("code") == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS"
        and isinstance((details := blocker.get("details")), dict)
    }
    if not ambiguous_fields:
        return _active_task_decision_blocked(
            paths,
            active_references,
            active_blockers,
            "An active-task decision is only valid for a reused-ID ambiguity.",
        )
    protected_paths, error = _active_task_protected_paths(
        paths, active_references, reallocations, ambiguous_fields
    )
    if error is not None:
        return _active_task_decision_blocked(
            paths, active_references, active_blockers, error
        )
    target_identity = None
    if active_task_rebind_uuid is not None:
        target_identity, error = _active_task_rebind_target(
            final_inventory,
            reallocations,
            active_task_rebind_uuid,
            ambiguous_fields,
        )
        if error is not None:
            return _active_task_decision_blocked(
                paths, active_references, active_blockers, error
            )
        assert target_identity is not None
        protected_paths.add(target_identity.path)
    active_runs, error = _active_task_running_runs(paths, protected_paths)
    if error is not None:
        return _active_task_decision_blocked(
            paths, active_references, active_blockers, error
        )
    if active_runs:
        blocker: dict[str, object] = {
            "code": "TASKLEDGER_REUSED_TASK_ID_ACTIVE_RUN",
            "message": "Active-task recovery is blocked by a running task run.",
            "details": {
                "path": str(paths.active_task_path),
                "runs": active_runs,
                "remediation": (
                    "Finish or explicitly recover the listed runs before retrying."
                ),
            },
        }
        return active_references, (*active_blockers, blocker), None

    decision = "clear" if active_task == "clear" else "rebind"
    target_task_id = target_identity.task_id if target_identity is not None else None
    target_task_uuid = (
        str(target_identity.task_uuid) if target_identity is not None else None
    )
    after_state = None
    if target_identity is not None:
        after_state = replace(
            state,
            task_id=target_identity.task_id,
            task_uuid=str(target_identity.task_uuid),
        ).to_dict()
    references, blockers = _review_active_task_references(
        active_references,
        active_blockers,
        decision,
        target_task_id,
        target_task_uuid,
    )
    reviewed_decision: dict[str, object] = {
        "decision": decision,
        "source_sha256": source_sha256,
        "before_task_id": state.task_id,
        "before_task_uuid": state.task_uuid,
        "target_task_id": target_task_id,
        "target_task_uuid": target_task_uuid,
        "after_state": after_state,
    }
    return references, blockers, reviewed_decision


def _active_task_decision_rows(journal: dict[str, object]) -> list[dict[str, object]]:
    active_references = journal.get("active_references")
    if not isinstance(active_references, list):
        return []
    return [
        item
        for item in active_references
        if isinstance(item, dict) and item.get("field") == "decision"
    ]


def _active_task_bytes(path: Path) -> bytes | None:
    if path.is_symlink():
        raise LaunchError(f"Active-task recovery refuses symlink: {path}.")
    if not path.exists():
        return None
    if not path.is_file():
        raise LaunchError(f"Active-task recovery path is not a file: {path}.")
    return path.read_bytes()


def _apply_active_task_decision(
    paths: Any,
    journal_path: Path,
    journal: dict[str, object],
) -> None:
    from taskledger.storage.task_directory_journal import _write_journal

    for item in _active_task_decision_rows(journal):
        before = base64.b64decode(str(item["before_contents_base64"]), validate=True)
        encoded_after = item.get("after_contents_base64")
        after = (
            base64.b64decode(str(encoded_after), validate=True)
            if isinstance(encoded_after, str)
            else None
        )
        current = _active_task_bytes(paths.active_task_path)
        if current == after:
            item["status"] = "complete"
            _write_journal(journal_path, journal)
            continue
        if current != before:
            raise LaunchError(
                "Active-task pointer changed after recovery review.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        if after is None:
            paths.active_task_path.unlink()
        else:
            atomic_write_text(paths.active_task_path, after.decode("utf-8"))
        if _active_task_bytes(paths.active_task_path) != after:
            raise LaunchError("Active-task decision verification failed.")
        item["status"] = "complete"
        _write_journal(journal_path, journal)


def _restore_active_task_decision(
    paths: Any,
    journal_path: Path,
    journal: dict[str, object],
) -> None:
    from taskledger.storage.task_directory_journal import _write_journal

    for item in reversed(_active_task_decision_rows(journal)):
        before = base64.b64decode(str(item["before_contents_base64"]), validate=True)
        encoded_after = item.get("after_contents_base64")
        after = (
            base64.b64decode(str(encoded_after), validate=True)
            if isinstance(encoded_after, str)
            else None
        )
        current = _active_task_bytes(paths.active_task_path)
        if current == before:
            item["status"] = "rolled_back"
            _write_journal(journal_path, journal)
            continue
        if current != after:
            raise LaunchError(
                "Cannot roll back a changed active-task pointer.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        atomic_write_text(paths.active_task_path, before.decode("utf-8"))
        if _active_task_bytes(paths.active_task_path) != before:
            raise LaunchError("Active-task rollback did not restore exact bytes.")
        item["status"] = "rolled_back"
        _write_journal(journal_path, journal)
