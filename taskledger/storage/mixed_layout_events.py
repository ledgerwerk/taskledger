"""Event attribution proof logic for mixed-layout recovery."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from taskledger.errors import LaunchError
from taskledger.storage.event_map import ReviewedEventMap, load_reviewed_event_map
from taskledger.storage.task_identity import TaskIdentityInventory

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


@dataclass(frozen=True, slots=True)
class EventAttributionAssessment:
    resolved: tuple[dict[str, object], ...]
    unresolved: tuple[dict[str, object], ...]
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


def _resolve_reviewed_event_map(
    reviewed_event_map: ReviewedEventMap,
    *,
    by_alias: dict[str, dict[str, object]],
    existing_history: dict[str, dict[str, object]],
    attributions: list[dict[str, object]],
    unresolved: list[dict[str, object]],
    known_event_ids: set[str],
    affected_event_ids: set[str],
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    from taskledger.storage.event_map import event_map_error

    unresolved_by_id = {
        str(item["event_id"]): item
        for item in unresolved
        if isinstance(item.get("event_id"), str)
    }
    resolved_ids = {str(item["event_id"]) for item in attributions}
    reviewed_attributions: list[dict[str, object]] = []
    normalized_mappings: list[dict[str, object]] = []
    for mapping in reviewed_event_map.mappings:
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
        load_reviewed_event_map(event_map_path, ledger_ref=paths.ledger_ref)
        if event_map_path is not None
        else None
    )
    by_alias: dict[str, dict[str, object]] = {}
    proposed_by_uuid: dict[str, tuple[str, str]] = {}
    for action_row in reallocations:
        alias = action_row.get("old_alias")
        candidate_action = action_row.get("candidate")
        historical_action = action_row.get("historical_owner")
        proposed_action = action_row.get("proposed")
        if (
            not isinstance(alias, str)
            or not isinstance(candidate_action, dict)
            or not isinstance(historical_action, dict)
            or not isinstance(proposed_action, dict)
            or not isinstance(proposed_action.get("task_uuid"), str)
            or not isinstance(proposed_action.get("task_id"), str)
        ):
            raise LaunchError("Completed-receipt event identity plan is invalid.")
        by_alias[alias] = action_row
        proposed_by_uuid[str(proposed_action["task_uuid"])] = (
            str(proposed_action["task_uuid"]),
            str(proposed_action["task_id"]),
        )

    existing_history = load_event_identity_attributions(paths)
    attributions: list[dict[str, object]] = []
    unresolved: list[dict[str, object]] = []
    events = load_events(paths.events_dir)
    known_event_ids = {event.event_id for event in events}
    affected_event_ids: set[str] = set()
    for event in events:
        event_action = by_alias.get(event.task_id)
        if event_action is None:
            continue
        affected_event_ids.add(event.event_id)
        event_candidate = event_action.get("candidate")
        event_historical = event_action.get("historical_owner")
        event_proposed = event_action.get("proposed")
        if (
            not isinstance(event_candidate, dict)
            or not isinstance(event_historical, dict)
            or not isinstance(event_proposed, dict)
        ):
            raise LaunchError("Completed-receipt event identity plan is invalid.")
        alias = str(event_action["old_alias"])

        def add_unresolved(
            reason: str,
            event: Any = event,
            event_action: dict[str, object] = event_action,
            event_candidate: dict[str, object] = event_candidate,
            event_historical: dict[str, object] = event_historical,
            event_proposed: dict[str, object] = event_proposed,
        ) -> None:
            unresolved.append(
                {
                    "event_id": event.event_id,
                    "stored_task_id": event.task_id,
                    "stored_task_uuid": event.task_uuid,
                    "event": event.event,
                    "timestamp": event.ts,
                    "reason": reason,
                    "candidates": [
                        {
                            "generation": "historical",
                            "source_path": event_historical.get("path"),
                            "source_fingerprint": event_historical.get(
                                "bundle_fingerprint"
                            ),
                            "task_uuid": event_historical.get("task_uuid"),
                            "task_id": event_historical.get("task_id"),
                            "slug": event_historical.get("slug"),
                            "title": event_historical.get("title"),
                        },
                        {
                            "generation": "later",
                            "source_path": event_action.get("old"),
                            "source_fingerprint": event_action.get(
                                "source_fingerprint"
                            ),
                            "task_uuid": event_proposed.get("task_uuid"),
                            "task_id": event_proposed.get("task_id"),
                            "slug": event_candidate.get("slug"),
                            "title": event_candidate.get("title"),
                        },
                    ],
                }
            )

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
            basis = "explicit_uuid"
            if target is None or target[0] != event.task_uuid:
                add_unresolved("explicit task UUID is missing")
                continue
        else:
            old_mapping = existing_history.get(event.event_id)
            if old_mapping is not None:
                target_uuid = str(old_mapping["task_uuid"])
                target = (target_uuid, str(old_mapping["task_id_at_recovery"]))
                basis = "existing_durable_history"
            else:
                try:
                    event_time = _parse_aware_datetime(
                        event.ts,
                        label=f"Event {event.event_id} timestamp",
                        blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                    )
                    candidate_time = _parse_aware_datetime(
                        event_candidate.get("created_at"),
                        label=f"Candidate {alias} created_at",
                        blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                    )
                except LaunchError as exc:
                    add_unresolved(str(exc))
                    continue
                if event_time < candidate_time:
                    target = (
                        str(event_historical["task_uuid"]),
                        str(event_historical["task_id"]),
                    )
                    basis = "before_candidate_creation"
                else:
                    candidate_identity = (
                        event_candidate.get("slug"),
                        event_candidate.get("title"),
                    )
                    historical_identity = (
                        event_historical.get("slug"),
                        event_historical.get("title"),
                    )
                    event_identity = (
                        event.data.get("slug"),
                        event.data.get("title"),
                    )
                    if (
                        event.event == "task.created"
                        and candidate_identity != historical_identity
                        and event_identity == candidate_identity
                    ):
                        target = (
                            str(event_proposed["task_uuid"]),
                            str(event_proposed["task_id"]),
                        )
                        basis = "reviewed_candidate_boundary"
                    else:
                        add_unresolved(
                            "event has no unique owner after candidate creation"
                        )
                        continue

        if event.event_id in existing_history:
            if str(existing_history[event.event_id]["task_uuid"]) != target[0]:
                add_unresolved("event conflicts with existing durable identity history")
            continue
        attributions.append(
            {
                "event_id": event.event_id,
                "event_ts": event.ts,
                "stored_task_id": event.task_id,
                "stored_task_uuid": event.task_uuid,
                "resolved_task_uuid": target[0],
                "resolved_task_id": target[1],
                "source_legacy_task_id": alias,
                "basis": basis,
            }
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
    unresolved.sort(key=lambda item: str(item["event_id"]))
    return EventAttributionAssessment(
        resolved=tuple(attributions),
        unresolved=tuple(unresolved),
        event_mapping=event_mapping,
    )
