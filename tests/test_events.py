from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from taskledger.domain.models import ActorRef, TaskEvent
from taskledger.errors import LaunchError
from taskledger.storage.events import (
    append_event,
    load_event_records,
    load_events,
    load_recent_events,
)


# specmason: req=REQ-0020 ac=AC-0283
def test_task_event_default_ids_are_unique() -> None:
    actor = ActorRef(actor_type="agent", actor_name="taskledger")
    first = TaskEvent(
        ts="2026-04-24T08:45:00+00:00",
        event="task.updated",
        task_id="task-1",
        actor=actor,
    )
    second = TaskEvent(
        ts="2026-04-24T08:45:00+00:00",
        event="task.updated",
        task_id="task-1",
        actor=actor,
    )

    assert first.event_id != second.event_id


def test_load_events_sorts_by_timestamp_and_event_id(tmp_path: Path) -> None:
    events_dir = tmp_path / "events"
    actor = ActorRef(actor_type="agent", actor_name="taskledger")
    append_event(
        events_dir,
        TaskEvent(
            ts="2026-04-24T08:45:00+00:00",
            event="plan.proposed",
            task_id="task-1",
            actor=actor,
            event_id="evt-20260424T084500Z-000002",
        ),
    )
    append_event(
        events_dir,
        TaskEvent(
            ts="2026-04-24T08:44:00+00:00",
            event="plan.started",
            task_id="task-1",
            actor=actor,
            event_id="evt-20260424T084400Z-000001",
        ),
    )
    append_event(
        events_dir,
        TaskEvent(
            ts="2026-04-24T08:45:00+00:00",
            event="plan.approved",
            task_id="task-1",
            actor=actor,
            event_id="evt-20260424T084500Z-000001",
        ),
    )

    events = load_events(events_dir)

    assert [event.event_id for event in events] == [
        "evt-20260424T084400Z-000001",
        "evt-20260424T084500Z-000001",
        "evt-20260424T084500Z-000002",
    ]


# specmason: req=REQ-0020 ac=AC-0282
def test_load_events_rejects_duplicate_event_ids(tmp_path: Path) -> None:
    events_dir = tmp_path / "events"
    events_dir.mkdir(parents=True)
    payload = {
        "schema_version": 1,
        "object_type": "event",
        "file_version": "v2",
        "event_id": "evt-20260424T084500Z-000001",
        "ts": "2026-04-24T08:45:00+00:00",
        "event": "plan.proposed",
        "task_id": "task-1",
        "actor": {"actor_type": "agent", "actor_name": "taskledger"},
        "data": {},
    }
    log_path = events_dir / "2026-04-24.ndjson"
    log_path.write_text(
        json.dumps(payload) + "\n" + json.dumps(payload) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(LaunchError, match="Duplicate event id"):
        load_events(events_dir)


# specmason: req=REQ-0020 ac=AC-0284
def test_load_recent_events_returns_chronological_task_tail(tmp_path: Path) -> None:
    events_dir = tmp_path / "events"
    actor = ActorRef(actor_type="agent", actor_name="taskledger")
    append_event(
        events_dir,
        TaskEvent(
            ts="2026-04-24T08:44:00+00:00",
            event="plan.started",
            task_id="task-1",
            actor=actor,
            event_id="evt-20260424T084400Z-000001",
        ),
    )
    append_event(
        events_dir,
        TaskEvent(
            ts="2026-04-24T08:45:00+00:00",
            event="plan.approved",
            task_id="task-2",
            actor=actor,
            event_id="evt-20260424T084500Z-000002",
        ),
    )
    append_event(
        events_dir,
        TaskEvent(
            ts="2026-04-24T08:46:00+00:00",
            event="implement.started",
            task_id="task-1",
            actor=actor,
            event_id="evt-20260424T084600Z-000003",
        ),
    )
    append_event(
        events_dir,
        TaskEvent(
            ts="2026-04-24T08:47:00+00:00",
            event="implement.finished",
            task_id="task-1",
            actor=actor,
            event_id="evt-20260424T084700Z-000004",
        ),
    )

    events = load_recent_events(events_dir, task_id="task-1", limit=2)

    assert [event.event_id for event in events] == [
        "evt-20260424T084600Z-000003",
        "evt-20260424T084700Z-000004",
    ]


def test_event_task_uuid_round_trips(tmp_path: Path) -> None:
    events_dir = tmp_path / "events"
    task_uuid = "019f0000-0000-7000-8000-000000000001"
    event = TaskEvent(
        ts="2026-04-24T08:48:00+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(actor_type="agent", actor_name="taskledger"),
        event_id="evt-20260424T084800Z-000001",
        task_uuid=task_uuid,
    )
    append_event(events_dir, event)

    loaded = load_events(events_dir)

    assert len(loaded) == 1
    assert loaded[0].task_id == "task-0001"
    assert loaded[0].task_uuid == task_uuid
    assert loaded[0].to_dict()["task_uuid"] == task_uuid


def test_load_event_records_preserve_exact_source_location_and_hash(
    tmp_path: Path,
) -> None:
    events_dir = tmp_path / "events"
    events_dir.mkdir()
    first = TaskEvent(
        ts="2026-04-24T08:45:00+00:00",
        event="plan.proposed",
        task_id="task-1",
        actor=ActorRef(),
        event_id="evt-first",
    )
    second = TaskEvent(
        ts="2026-04-24T08:44:00+00:00",
        event="plan.started",
        task_id="task-1",
        actor=ActorRef(),
        event_id="evt-second",
    )
    first_line = json.dumps(first.to_dict(), separators=(",", ":")).encode()
    second_line = json.dumps(second.to_dict(), separators=(",", ":")).encode()
    source = events_dir / "2026-04-24.ndjson"
    source.write_bytes(first_line + b"\r\n\n" + second_line)

    records = load_event_records(events_dir)

    assert [(record.line_number, record.event.event_id) for record in records] == [
        (1, "evt-first"),
        (3, "evt-second"),
    ]
    assert all(record.path == source for record in records)
    assert records[0].raw_sha256 == hashlib.sha256(first_line + b"\r\n").hexdigest()
    assert records[1].raw_sha256 == hashlib.sha256(second_line).hexdigest()
    assert load_events(events_dir) == [second, first]

    source.write_bytes(first_line + b"\r\n\n " + second_line)
    changed_records = load_event_records(events_dir)
    assert changed_records[1].raw_sha256 != records[1].raw_sha256
