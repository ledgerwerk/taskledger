from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from taskledger.domain.models import TaskEvent
from taskledger.errors import LaunchError


@dataclass(frozen=True, slots=True)
class EventLogRecord:
    """Identify a decoded event by its source location and raw line digest.

    Effects:
    pure
    """

    event: TaskEvent
    path: Path
    line_number: int
    raw_sha256: str


def append_event(events_dir: Path, event: TaskEvent) -> Path:
    """Append a serialized event to its timestamp-selected log file.

    Effects:
    filesystem-write
    """
    path = event_log_path(events_dir, event.ts)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.to_dict(), sort_keys=True) + "\n")
    except OSError as exc:
        raise LaunchError(f"Failed to append event {path}: {exc}") from exc
    return path


def iter_event_records(events_dir: Path) -> Iterator[EventLogRecord]:
    """Iterate validated event records in chronological file order.

    Effects:
    filesystem-read
    """
    if not events_dir.exists():
        return
    seen_ids: set[str] = set()
    for path in sorted(events_dir.glob("*.ndjson")):
        try:
            with path.open("rb") as handle:
                for line_number, raw_line in enumerate(handle, start=1):
                    if not raw_line.strip():
                        continue
                    try:
                        payload = json.loads(raw_line)
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        raise LaunchError(
                            f"Failed to read event log {path}: {exc}"
                        ) from exc
                    if not isinstance(payload, dict):
                        continue
                    event = TaskEvent.from_dict(payload)
                    if event.event_id in seen_ids:
                        raise LaunchError(
                            f"Duplicate event id detected: {event.event_id}"
                        )
                    seen_ids.add(event.event_id)
                    yield EventLogRecord(
                        event=event,
                        path=path,
                        line_number=line_number,
                        raw_sha256=hashlib.sha256(raw_line).hexdigest(),
                    )
        except OSError as exc:
            raise LaunchError(f"Failed to read event log {path}: {exc}") from exc


def load_event_records(events_dir: Path) -> list[EventLogRecord]:
    """Materialize all validated event records from the event log.

    Effects:
    filesystem-read
    """
    return list(iter_event_records(events_dir))


def load_events(events_dir: Path) -> list[TaskEvent]:
    """Load events ordered by timestamp and stable event ID.

    Effects:
    filesystem-read
    """
    return sorted(
        (record.event for record in load_event_records(events_dir)),
        key=lambda item: (item.ts, item.event_id),
    )


def load_recent_events(
    events_dir: Path,
    *,
    task_id: str | None = None,
    limit: int = 50,
) -> list[TaskEvent]:
    """Read recent events, optionally limited to one task.

    Effects:
    filesystem-read
    """
    if limit <= 0 or not events_dir.exists():
        return []
    matches: list[TaskEvent] = []
    for path in sorted(events_dir.glob("*.ndjson"), reverse=True):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise LaunchError(f"Failed to read event log {path}: {exc}") from exc
        for line in reversed(lines):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LaunchError(f"Failed to read event log {path}: {exc}") from exc
            if not isinstance(payload, dict):
                continue
            event = TaskEvent.from_dict(payload)
            if task_id is not None and event.task_id != task_id:
                continue
            matches.append(event)
            if len(matches) >= limit:
                return list(reversed(matches))
    return list(reversed(matches))


def next_event_id(events_dir: Path, timestamp: str) -> str:
    """Create a timestamp-prefixed event ID with a random suffix.

    Effects:
    system-random
    """
    from uuid import uuid4

    suffix = uuid4().hex[:12]
    normalized = (
        timestamp.replace(":", "")
        .replace("-", "")
        .replace("+00:00", "Z")
        .replace(".", "")
    )
    return f"evt-{normalized}-{suffix}"


def event_log_path(events_dir: Path, timestamp: str) -> Path:
    """Return the daily event-log path for a timestamp.

    Effects:
    pure
    """
    return events_dir / f"{timestamp[:10]}.ndjson"


__all__ = [
    "EventLogRecord",
    "append_event",
    "event_log_path",
    "iter_event_records",
    "load_event_records",
    "load_events",
    "load_recent_events",
    "next_event_id",
]
