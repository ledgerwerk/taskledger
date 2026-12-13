"""Event attribution proof logic for mixed-layout recovery."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from taskledger.errors import LaunchError
from taskledger.storage.event_map import (
    EventMapDecision,
    ReviewedEventMap,
    load_reviewed_event_map,
)
from taskledger.storage.task_identity import TaskIdentityInventory

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


@dataclass(frozen=True, slots=True)
class EventAttributionAssessment:
    """Resolved and unresolved event identity evidence for recovery review.

    Effects:
    pure
    """

    resolved: tuple[dict[str, object], ...]
    unresolved: tuple[dict[str, object], ...]
    unresolved_groups: tuple[dict[str, object], ...] = ()
    event_mapping: dict[str, object] | None = None


def _parse_aware_datetime(value: object, *, label: str, blocker_code: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise LaunchError(
                f"{label} is not a valid ISO-8601 timestamp.",
                code=blocker_code,
            ) from exc
    else:
        parsed = None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        raise LaunchError(
            f"{label} must be a timezone-aware ISO-8601 timestamp.",
            code=blocker_code,
        )
    return parsed.astimezone(timezone.utc)


def _expand_reviewed_batches(
    reviewed_event_map: ReviewedEventMap,
    unresolved_groups: tuple[dict[str, object], ...],
) -> list[EventMapDecision]:
    from taskledger.storage.event_map import event_map_error

    groups_by_id: dict[str, list[dict[str, object]]] = {}
    for group in unresolved_groups:
        group_id = group.get("group_id")
        if isinstance(group_id, str):
            groups_by_id.setdefault(group_id, []).append(group)
    expanded: list[EventMapDecision] = []
    covered_event_ids: set[str] = set()
    for batch in reviewed_event_map.batches:
        matches = groups_by_id.get(batch.group_id, [])
        if len(matches) != 1:
            raise event_map_error(
                f"Reviewed event batch {batch.group_id!r} is stale or unknown."
            )
        group = matches[0]
        event_ids = group.get("event_ids")
        if not isinstance(event_ids, list) or not all(
            isinstance(event_id, str) for event_id in event_ids
        ):
            raise event_map_error(
                "Current unresolved event group has invalid event IDs."
            )
        encoded_event_ids = json.dumps(event_ids, separators=(",", ":")).encode("utf-8")
        current_event_ids_sha256 = hashlib.sha256(encoded_event_ids).hexdigest()
        if (
            len(event_ids) != batch.event_count
            or current_event_ids_sha256 != batch.event_ids_sha256
        ):
            raise event_map_error(
                f"Reviewed event batch {batch.group_id!r} has stale event coverage."
            )
        candidates = group.get("candidates")
        matching_candidates = (
            [
                candidate
                for candidate in candidates
                if isinstance(candidate, dict)
                and candidate.get("source_path") == batch.source_path
                and candidate.get("source_fingerprint") == batch.source_fingerprint
            ]
            if isinstance(candidates, list)
            else []
        )
        if len(matching_candidates) != 1:
            raise event_map_error(
                f"Reviewed event batch {batch.group_id!r} selects a stale candidate."
            )
        for event_id in event_ids:
            if event_id in covered_event_ids:
                raise event_map_error(
                    f"Reviewed event batches overlap at event {event_id!r}."
                )
            covered_event_ids.add(event_id)
            expanded.append(
                EventMapDecision(
                    event_id=event_id,
                    source_path=batch.source_path,
                    source_fingerprint=batch.source_fingerprint,
                )
            )
    return expanded


def _resolve_reviewed_event_map(
    reviewed_event_map: ReviewedEventMap,
    *,
    by_alias: dict[str, dict[str, object]],
    existing_history: dict[str, dict[str, object]],
    attributions: list[dict[str, object]],
    unresolved: list[dict[str, object]],
    known_event_ids: set[str],
    affected_event_ids: set[str],
    unresolved_groups: tuple[dict[str, object], ...] = (),
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    from taskledger.storage.event_map import event_map_error

    unresolved_by_id = {
        str(item["event_id"]): item
        for item in unresolved
        if isinstance(item.get("event_id"), str)
    }
    batch_decisions = _expand_reviewed_batches(reviewed_event_map, unresolved_groups)
    batch_event_ids = {mapping.event_id for mapping in batch_decisions}
    individual_event_ids = {mapping.event_id for mapping in reviewed_event_map.mappings}
    if batch_event_ids.intersection(individual_event_ids):
        raise event_map_error("Reviewed event map covers an event more than once.")
    decisions = [*batch_decisions, *reviewed_event_map.mappings]
    resolved_ids = {str(item["event_id"]) for item in attributions}
    reviewed_attributions: list[dict[str, object]] = []
    normalized_mappings: list[dict[str, object]] = []
    for mapping in decisions:
        event_id = mapping.event_id
        if event_id not in known_event_ids:
            raise event_map_error(
                f"Reviewed event map references unknown event {event_id!r}."
            )
        if event_id not in affected_event_ids:
            raise event_map_error(
                f"Reviewed event {event_id!r} is not affected by reused task IDs."
            )
        if event_id in existing_history:
            raise event_map_error(
                f"Reviewed event {event_id!r} conflicts with "
                "existing durable event history."
            )
        event = unresolved_by_id.get(event_id)
        if event is None:
            detail = (
                "already has an explicit or automatic attribution"
                if event_id in resolved_ids
                else "is not unresolved"
            )
            raise event_map_error(
                f"Reviewed event {event_id!r} {detail}; mappings cannot override it."
            )
        if event.get("stored_task_uuid") is not None:
            raise event_map_error(
                f"Reviewed event {event_id!r} cannot override its explicit task UUID."
            )

        candidates = event.get("candidates")
        matching_candidates = (
            [
                item
                for item in candidates
                if isinstance(item, dict)
                and item.get("source_path") == mapping.source_path
            ]
            if isinstance(candidates, list)
            else []
        )
        if len(matching_candidates) != 1:
            raise event_map_error(
                f"Reviewed event {event_id!r} must select exactly one "
                "source generation from the current recovery plan."
            )
        candidate = matching_candidates[0]
        if candidate.get("source_fingerprint") != mapping.source_fingerprint:
            raise event_map_error(
                f"Reviewed event {event_id!r} has a stale source fingerprint."
            )
        alias = event.get("stored_task_id")
        action = by_alias.get(str(alias))
        if action is None:
            raise event_map_error(
                f"Reviewed event {event_id!r} has no reallocation action."
            )
        generation = candidate.get("generation")
        if generation not in {"historical", "later"}:
            raise event_map_error(
                f"Reviewed event {event_id!r} has an unknown source generation."
            )
        owner_key = "historical_owner" if generation == "historical" else "proposed"
        owner = action.get(owner_key)
        if not isinstance(owner, dict):
            raise event_map_error(
                f"Reviewed event {event_id!r} has an invalid source owner."
            )
        target_uuid = owner.get("task_uuid")
        target_task_id = owner.get("task_id")
        if not isinstance(target_uuid, str) or not isinstance(target_task_id, str):
            raise event_map_error(
                f"Reviewed event {event_id!r} has an invalid target identity."
            )

        row: dict[str, object] = {
            "event_id": event_id,
            "event_ts": event.get("timestamp"),
            "stored_task_id": alias,
            "stored_task_uuid": None,
            "resolved_task_uuid": target_uuid,
            "resolved_task_id": target_task_id,
            "source_legacy_task_id": alias,
            "basis": "operator_reviewed_mapping",
            "source_path": mapping.source_path,
            "source_fingerprint": mapping.source_fingerprint,
            "event_map_sha256": reviewed_event_map.content_sha256,
            "event_map_schema_version": reviewed_event_map.schema_version,
        }
        reviewed_attributions.append(row)
        normalized_mappings.append(
            {
                "event_id": event_id,
                "source_generation": generation,
                "source_path": mapping.source_path,
                "source_fingerprint": mapping.source_fingerprint,
                "resolved_task_uuid": target_uuid,
                "resolved_task_id": target_task_id,
            }
        )
    mapped_ids = {str(item["event_id"]) for item in reviewed_attributions}
    remaining = [
        item for item in unresolved if str(item.get("event_id")) not in mapped_ids
    ]
    return remaining, reviewed_attributions, normalized_mappings


def _source_ordered_events(events_dir: Path, events: list[Any]) -> list[Any]:
    positions: dict[str, int] = {}
    position = 0
    for path in sorted(events_dir.glob("*.ndjson")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise LaunchError(f"Failed to read event log {path}: {exc}") from exc
        for line in lines:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LaunchError(f"Failed to read event log {path}: {exc}") from exc
            event_id = payload.get("event_id") if isinstance(payload, dict) else None
            if isinstance(event_id, str):
                positions[event_id] = position
            position += 1
    return sorted(events, key=lambda event: positions.get(event.event_id, position))


def _candidate_interval_context(
    action: dict[str, object],
) -> tuple[dict[str, object], dict[str, object], dict[str, object], datetime] | None:
    candidate = action.get("candidate")
    historical = action.get("historical_owner")
    proposed = action.get("proposed")
    if not all(isinstance(item, dict) for item in (candidate, historical, proposed)):
        return None
    assert isinstance(candidate, dict)
    assert isinstance(historical, dict)
    assert isinstance(proposed, dict)
    if historical.get("status_stage") != "done":
        return None
    if (candidate.get("slug"), candidate.get("title")) == (
        historical.get("slug"),
        historical.get("title"),
    ):
        return None
    if not isinstance(proposed.get("task_uuid"), str):
        return None
    if not isinstance(historical.get("task_uuid"), str):
        return None
    try:
        candidate_time = _parse_aware_datetime(
            candidate.get("created_at"),
            label=f"Candidate {action.get('old_alias')} created_at",
            blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
        )
        candidate_updated = _parse_aware_datetime(
            candidate.get("updated_at"),
            label=f"Candidate {action.get('old_alias')} updated_at",
            blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
        )
        historical_updated = _parse_aware_datetime(
            historical.get("updated_at"),
            label=f"Historical owner {action.get('old_alias')} updated_at",
            blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
        )
    except LaunchError:
        return None
    if historical_updated > candidate_time or candidate_updated < candidate_time:
        return None
    return candidate, historical, proposed, candidate_time


def _find_candidate_creation_boundary(
    alias_events: list[Any],
    candidate: dict[str, object],
    candidate_time: datetime,
    *,
    alias: str,
) -> tuple[int, datetime] | None:
    candidate_identity = (candidate.get("slug"), candidate.get("title"))
    matching_boundaries: list[tuple[int, datetime]] = []
    for index, event in enumerate(alias_events):
        if event.event != "task.created":
            continue
        event_identity = (event.data.get("slug"), event.data.get("title"))
        if event_identity != candidate_identity:
            continue
        try:
            boundary_time = _parse_aware_datetime(
                event.ts,
                label=f"Candidate {alias} creation event timestamp",
                blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
            )
        except LaunchError:
            return None
        if boundary_time < candidate_time:
            return None
        matching_boundaries.append((index, boundary_time))
    if len(matching_boundaries) != 1:
        return None
    return matching_boundaries[0]


def _has_pre_boundary_conflict(
    alias_events: list[Any],
    boundary_index: int,
    candidate_time: datetime,
    *,
    proposed_uuid: str,
    historical_uuid: str,
    existing_history: dict[str, dict[str, object]],
) -> bool:
    for event in alias_events[:boundary_index]:
        try:
            event_time = _parse_aware_datetime(
                event.ts,
                label=f"Event {event.event_id} timestamp",
                blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
            )
        except LaunchError:
            return True
        prior_mapping = existing_history.get(event.event_id)
        prior_uuid = (
            prior_mapping.get("task_uuid") if prior_mapping is not None else None
        )
        if event.task_uuid is not None and event.task_uuid not in {
            proposed_uuid,
            historical_uuid,
        }:
            return True
        if prior_uuid is not None and prior_uuid not in {
            proposed_uuid,
            historical_uuid,
        }:
            return True
        if event.task_uuid == proposed_uuid or prior_uuid == proposed_uuid:
            return True
        if event_time < candidate_time:
            continue
        if event.event == "task.created":
            return True
        if event.task_uuid is not None and event.task_uuid != proposed_uuid:
            return True
        if prior_uuid is not None and prior_uuid != proposed_uuid:
            return True
    return False


def _post_boundary_interval_event_ids(
    alias_events: list[Any],
    boundary_index: int,
    boundary_time: datetime,
    *,
    proposed_uuid: str,
    existing_history: dict[str, dict[str, object]],
) -> set[str]:
    interval_event_ids: set[str] = set()
    previous_time = boundary_time
    for event in alias_events[boundary_index + 1 :]:
        try:
            event_time = _parse_aware_datetime(
                event.ts,
                label=f"Event {event.event_id} timestamp",
                blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
            )
        except LaunchError:
            break
        if event_time < previous_time or event.event == "task.created":
            break
        previous_time = event_time
        if event.task_uuid is not None:
            if event.task_uuid != proposed_uuid:
                break
            continue
        prior_mapping = existing_history.get(event.event_id)
        if prior_mapping is not None:
            if prior_mapping.get("task_uuid") != proposed_uuid:
                break
            continue
        interval_event_ids.add(event.event_id)
    return interval_event_ids


def _candidate_interval_event_ids(
    alias_events: list[Any],
    action: dict[str, object],
    *,
    existing_history: dict[str, dict[str, object]],
) -> set[str]:
    context = _candidate_interval_context(action)
    if context is None:
        return set()
    candidate, historical, proposed, candidate_time = context
    alias = str(action.get("old_alias"))
    boundary = _find_candidate_creation_boundary(
        alias_events, candidate, candidate_time, alias=alias
    )
    if boundary is None:
        return set()
    boundary_index, boundary_time = boundary
    if _has_pre_boundary_conflict(
        alias_events,
        boundary_index,
        candidate_time,
        proposed_uuid=str(proposed["task_uuid"]),
        historical_uuid=str(historical["task_uuid"]),
        existing_history=existing_history,
    ):
        return set()
    return _post_boundary_interval_event_ids(
        alias_events,
        boundary_index,
        boundary_time,
        proposed_uuid=str(proposed["task_uuid"]),
        existing_history=existing_history,
    )


def _reallocation_indexes(
    reallocations: list[dict[str, object]],
) -> tuple[dict[str, dict[str, object]], dict[str, tuple[str, str]]]:
    by_alias: dict[str, dict[str, object]] = {}
    proposed_by_uuid: dict[str, tuple[str, str]] = {}
    for action in reallocations:
        alias = action.get("old_alias")
        candidate = action.get("candidate")
        historical = action.get("historical_owner")
        proposed = action.get("proposed")
        if (
            not isinstance(alias, str)
            or not isinstance(candidate, dict)
            or not isinstance(historical, dict)
            or not isinstance(proposed, dict)
            or not isinstance(proposed.get("task_uuid"), str)
            or not isinstance(proposed.get("task_id"), str)
        ):
            raise LaunchError("Completed-receipt event identity plan is invalid.")
        by_alias[alias] = action
        proposed_uuid = str(proposed["task_uuid"])
        proposed_by_uuid[proposed_uuid] = (proposed_uuid, str(proposed["task_id"]))
    return by_alias, proposed_by_uuid


def _unresolved_event_attribution(
    event: Any,
    action: dict[str, object],
    reason: str,
) -> dict[str, object]:
    candidate = action.get("candidate")
    historical = action.get("historical_owner")
    proposed = action.get("proposed")
    if not all(isinstance(item, dict) for item in (candidate, historical, proposed)):
        raise LaunchError("Completed-receipt event identity plan is invalid.")
    assert isinstance(candidate, dict)
    assert isinstance(historical, dict)
    assert isinstance(proposed, dict)
    return {
        "event_id": event.event_id,
        "stored_task_id": event.task_id,
        "stored_task_uuid": event.task_uuid,
        "event": event.event,
        "timestamp": event.ts,
        "reason": reason,
        "candidates": [
            {
                "generation": "historical",
                "source_path": historical.get("path"),
                "source_fingerprint": historical.get("bundle_fingerprint"),
                "task_uuid": historical.get("task_uuid"),
                "task_id": historical.get("task_id"),
                "slug": historical.get("slug"),
                "title": historical.get("title"),
            },
            {
                "generation": "later",
                "source_path": action.get("old"),
                "source_fingerprint": action.get("source_fingerprint"),
                "task_uuid": proposed.get("task_uuid"),
                "task_id": proposed.get("task_id"),
                "slug": candidate.get("slug"),
                "title": candidate.get("title"),
            },
        ],
    }


def _resolve_event_attribution(
    event: Any,
    action: dict[str, object],
    *,
    base_inventory: TaskIdentityInventory,
    proposed_by_uuid: dict[str, tuple[str, str]],
    existing_history: dict[str, dict[str, object]],
    interval_event_ids: set[str],
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    candidate = action.get("candidate")
    historical = action.get("historical_owner")
    proposed = action.get("proposed")
    if not all(isinstance(item, dict) for item in (candidate, historical, proposed)):
        raise LaunchError("Completed-receipt event identity plan is invalid.")
    assert isinstance(candidate, dict)
    assert isinstance(historical, dict)
    assert isinstance(proposed, dict)
    alias = str(action["old_alias"])
    target: tuple[str, str] | None = None
    basis: str | None = None

    if event.task_uuid is not None:
        try:
            explicit_uuid = UUID(event.task_uuid)
        except ValueError:
            explicit_uuid = None
        identity = (
            base_inventory.by_uuid.get(explicit_uuid)
            if explicit_uuid is not None and str(explicit_uuid) == event.task_uuid
            else None
        )
        if identity is not None:
            target = (str(identity.task_uuid), identity.task_id)
        else:
            target = proposed_by_uuid.get(event.task_uuid)
        proposed_uuid = str(proposed["task_uuid"])
        if target is not None and target[0] == proposed_uuid:
            try:
                event_time = _parse_aware_datetime(
                    event.ts,
                    label=f"Event {event.event_id} timestamp",
                    blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                )
                candidate_time = _parse_aware_datetime(
                    candidate.get("created_at"),
                    label=f"Candidate {alias} created_at",
                    blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                )
            except LaunchError as exc:
                return None, _unresolved_event_attribution(event, action, str(exc))
            if event_time < candidate_time:
                return None, _unresolved_event_attribution(
                    event,
                    action,
                    "later-generation UUID predates candidate creation metadata",
                )
        basis = "explicit_uuid"
        if target is None or target[0] != event.task_uuid:
            return None, _unresolved_event_attribution(
                event, action, "explicit task UUID is missing"
            )
    else:
        old_mapping = existing_history.get(event.event_id)
        if old_mapping is not None:
            target = (
                str(old_mapping["task_uuid"]),
                str(old_mapping["task_id_at_recovery"]),
            )
            basis = "existing_durable_history"
        else:
            try:
                event_time = _parse_aware_datetime(
                    event.ts,
                    label=f"Event {event.event_id} timestamp",
                    blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                )
                candidate_time = _parse_aware_datetime(
                    candidate.get("created_at"),
                    label=f"Candidate {alias} created_at",
                    blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                )
            except LaunchError as exc:
                return None, _unresolved_event_attribution(event, action, str(exc))
            candidate_identity = (candidate.get("slug"), candidate.get("title"))
            historical_identity = (historical.get("slug"), historical.get("title"))
            event_identity = (event.data.get("slug"), event.data.get("title"))
            matching_candidate_created = (
                event.event == "task.created"
                and candidate_identity != historical_identity
                and event_identity == candidate_identity
            )
            if matching_candidate_created and event_time < candidate_time:
                return None, _unresolved_event_attribution(
                    event,
                    action,
                    "candidate creation event predates candidate creation metadata",
                )
            if event_time < candidate_time:
                target = (str(historical["task_uuid"]), str(historical["task_id"]))
                basis = "before_candidate_creation"
            elif matching_candidate_created:
                target = (str(proposed["task_uuid"]), str(proposed["task_id"]))
                basis = "reviewed_candidate_boundary"
            elif event.event_id in interval_event_ids:
                target = (str(proposed["task_uuid"]), str(proposed["task_id"]))
                basis = "candidate_generation_interval"
            else:
                return None, _unresolved_event_attribution(
                    event,
                    action,
                    "event has no unique owner after candidate creation",
                )

    if event.event_id in existing_history:
        if str(existing_history[event.event_id]["task_uuid"]) != target[0]:
            return None, _unresolved_event_attribution(
                event, action, "event conflicts with existing durable identity history"
            )
        return None, None
    return {
        "event_id": event.event_id,
        "event_ts": event.ts,
        "stored_task_id": event.task_id,
        "stored_task_uuid": event.task_uuid,
        "resolved_task_uuid": target[0],
        "resolved_task_id": target[1],
        "source_legacy_task_id": alias,
        "basis": basis,
    }, None


def _unresolved_group_signature(row: dict[str, object]) -> str:
    signature = {
        "stored_task_id": row.get("stored_task_id"),
        "reason": row.get("reason"),
        "candidates": row.get("candidates"),
    }
    return json.dumps(signature, sort_keys=True, separators=(",", ":"))


def _make_unresolved_event_group(
    ledger_ref: str,
    alias: str,
    rows: list[dict[str, object]],
    *,
    boundary_before: str | None,
    boundary_after: str | None,
) -> dict[str, object]:
    event_ids = [str(row["event_id"]) for row in rows]
    candidates = rows[0].get("candidates")
    reason = rows[0].get("reason")
    event_ids_encoded = json.dumps(event_ids, separators=(",", ":")).encode("utf-8")
    event_ids_sha256 = hashlib.sha256(event_ids_encoded).hexdigest()
    payload = {
        "ledger_ref": ledger_ref,
        "stored_task_id": alias,
        "candidates": candidates,
        "reason": reason,
        "event_ids": event_ids,
        "boundary_before_event_id": boundary_before,
        "boundary_after_event_id": boundary_after,
    }
    group_id = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "group_id": group_id,
        "stored_task_id": alias,
        "event_count": len(rows),
        "first_event_id": event_ids[0],
        "last_event_id": event_ids[-1],
        "first_timestamp": rows[0].get("timestamp"),
        "last_timestamp": rows[-1].get("timestamp"),
        "reason": reason,
        "event_ids": event_ids,
        "event_ids_sha256": event_ids_sha256,
        "candidates": candidates,
        "boundary_before_event_id": boundary_before,
        "boundary_after_event_id": boundary_after,
    }


def _build_unresolved_event_groups(
    ledger_ref: str,
    events_by_alias: dict[str, list[Any]],
    unresolved: list[dict[str, object]],
) -> tuple[dict[str, object], ...]:
    unresolved_by_id = {str(row["event_id"]): row for row in unresolved}
    groups: list[dict[str, object]] = []
    for alias in sorted(events_by_alias):
        pending: list[dict[str, object]] = []
        pending_signature: str | None = None
        pending_before: str | None = None
        previous_event_id: str | None = None
        previous_time: datetime | None = None
        for event in events_by_alias[alias]:
            row = unresolved_by_id.get(event.event_id)
            try:
                event_time = _parse_aware_datetime(
                    event.ts,
                    label=f"Event {event.event_id} timestamp",
                    blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                )
            except LaunchError:
                event_time = None
            out_of_order = (
                event_time is not None
                and previous_time is not None
                and event_time < previous_time
            )
            barrier = (
                event_time is None
                or out_of_order
                or event.event == "task.created"
                or event.task_uuid is not None
            )
            signature = _unresolved_group_signature(row) if row is not None else None
            if pending and (barrier or row is None or signature != pending_signature):
                groups.append(
                    _make_unresolved_event_group(
                        ledger_ref,
                        alias,
                        pending,
                        boundary_before=pending_before,
                        boundary_after=event.event_id,
                    )
                )
                pending = []
                pending_signature = None
            if row is not None:
                if barrier:
                    groups.append(
                        _make_unresolved_event_group(
                            ledger_ref,
                            alias,
                            [row],
                            boundary_before=previous_event_id,
                            boundary_after=event.event_id,
                        )
                    )
                else:
                    if not pending:
                        pending_before = previous_event_id
                        pending_signature = signature
                    pending.append(row)
            previous_event_id = event.event_id
            previous_time = event_time
        if pending:
            groups.append(
                _make_unresolved_event_group(
                    ledger_ref,
                    alias,
                    pending,
                    boundary_before=pending_before,
                    boundary_after=None,
                )
            )
    return tuple(groups)


def _plan_event_attributions(
    paths: TaskledgerStoragePaths,
    base_inventory: TaskIdentityInventory,
    reallocations: list[dict[str, object]],
    event_map_path: Path | None,
) -> EventAttributionAssessment:
    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
    )
    from taskledger.storage.events import load_events

    reviewed_event_map = (
        load_reviewed_event_map(
            event_map_path, ledger_ref=paths.source_ledger_ref or "project"
        )
        if event_map_path is not None
        else None
    )
    by_alias, proposed_by_uuid = _reallocation_indexes(reallocations)
    existing_history = load_event_identity_attributions(paths)
    events = _source_ordered_events(paths.events_dir, load_events(paths.events_dir))
    known_event_ids = {event.event_id for event in events}
    events_by_alias: dict[str, list[Any]] = {alias: [] for alias in by_alias}
    for event in events:
        if event.task_id in events_by_alias:
            events_by_alias[event.task_id].append(event)
    interval_event_ids_by_alias = {
        alias: _candidate_interval_event_ids(
            alias_events,
            by_alias[alias],
            existing_history=existing_history,
        )
        for alias, alias_events in events_by_alias.items()
    }

    attributions: list[dict[str, object]] = []
    unresolved: list[dict[str, object]] = []
    affected_event_ids: set[str] = set()
    for event in events:
        action = by_alias.get(event.task_id)
        if action is None:
            continue
        affected_event_ids.add(event.event_id)
        attribution, unresolved_row = _resolve_event_attribution(
            event,
            action,
            base_inventory=base_inventory,
            proposed_by_uuid=proposed_by_uuid,
            existing_history=existing_history,
            interval_event_ids=interval_event_ids_by_alias.get(event.task_id, set()),
        )
        if unresolved_row is not None:
            unresolved.append(unresolved_row)
        elif attribution is not None:
            attributions.append(attribution)

    unresolved_groups = _build_unresolved_event_groups(
        paths.source_ledger_ref or "project", events_by_alias, unresolved
    )

    event_mapping: dict[str, object] | None = None
    if reviewed_event_map is not None:
        unresolved, reviewed_attributions, normalized_mappings = (
            _resolve_reviewed_event_map(
                reviewed_event_map,
                by_alias=by_alias,
                existing_history=existing_history,
                attributions=attributions,
                unresolved=unresolved,
                known_event_ids=known_event_ids,
                affected_event_ids=affected_event_ids,
                unresolved_groups=unresolved_groups,
            )
        )
        attributions.extend(reviewed_attributions)
        event_mapping = {
            "schema_version": reviewed_event_map.schema_version,
            "content_sha256": reviewed_event_map.content_sha256,
            "normalized_mappings": sorted(
                normalized_mappings, key=lambda item: str(item["event_id"])
            ),
        }
        unresolved_groups = _build_unresolved_event_groups(
            paths.source_ledger_ref or "project", events_by_alias, unresolved
        )
    unresolved.sort(key=lambda item: str(item["event_id"]))
    return EventAttributionAssessment(
        resolved=tuple(attributions),
        unresolved=tuple(unresolved),
        unresolved_groups=unresolved_groups,
        event_mapping=event_mapping,
    )
