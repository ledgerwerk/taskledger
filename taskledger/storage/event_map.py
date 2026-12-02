from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError
from taskledger.storage.common import is_sha256

if TYPE_CHECKING:
    from collections.abc import Sequence


_EVENT_MAP_SCHEMA_VERSION = 1
_EVENT_MAP_KEYS = {"schema_version", "ledger_ref", "mappings"}
_MAPPING_KEYS = {"event_id", "source_path", "source_fingerprint"}


@dataclass(frozen=True, slots=True)
class EventMapDecision:
    event_id: str
    source_path: str
    source_fingerprint: str

    def to_dict(self) -> dict[str, str]:
        return {
            "event_id": self.event_id,
            "source_path": self.source_path,
            "source_fingerprint": self.source_fingerprint,
        }


@dataclass(frozen=True, slots=True)
class ReviewedEventMap:
    schema_version: int
    ledger_ref: str
    content_sha256: str
    mappings: tuple[EventMapDecision, ...]


def _valid_source_path(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        value.startswith("tasks/")
        and "\\" not in value
        and not path.is_absolute()
        and path.as_posix() == value
        and all(part not in {"", ".", ".."} for part in path.parts)
    )


def event_map_error(message: str) -> LaunchError:
    return LaunchError(message, code="TASKLEDGER_EVENT_MAP_INVALID")


def load_reviewed_event_map(path: Path, *, ledger_ref: str) -> ReviewedEventMap:
    from taskledger.storage.yaml_store import load_yaml_object_bytes

    if path.is_symlink() or not path.is_file():
        raise event_map_error(f"Reviewed event map must be a regular file: {path}.")
    try:
        contents = path.read_bytes()
    except OSError as exc:
        raise event_map_error(f"Cannot read reviewed event map {path}: {exc}.") from exc
    try:
        payload = load_yaml_object_bytes(contents, "reviewed event map", path)
    except LaunchError as exc:
        raise event_map_error(f"Reviewed event map is invalid YAML: {path}.") from exc
    if not isinstance(payload, dict) or set(payload) != _EVENT_MAP_KEYS:
        raise event_map_error(
            "Reviewed event map must contain only "
            "schema_version, ledger_ref, and mappings."
        )
    version = payload.get("schema_version")
    if (
        not isinstance(version, int)
        or isinstance(version, bool)
        or version != _EVENT_MAP_SCHEMA_VERSION
    ):
        raise event_map_error("Reviewed event map schema_version is unsupported.")
    if payload.get("ledger_ref") != ledger_ref:
        raise event_map_error(
            "Reviewed event map ledger_ref does not match the selected ledger."
        )
    raw_mappings = payload.get("mappings")
    if not isinstance(raw_mappings, list):
        raise event_map_error("Reviewed event map mappings must be a list.")

    mappings: list[EventMapDecision] = []
    seen_event_ids: set[str] = set()
    for row in raw_mappings:
        if not isinstance(row, dict) or set(row) != _MAPPING_KEYS:
            raise event_map_error(
                "Each reviewed event mapping must contain only event_id, source_path, "
                "and source_fingerprint."
            )
        event_id = row.get("event_id")
        source_path = row.get("source_path")
        source_fingerprint = row.get("source_fingerprint")
        if (
            not isinstance(event_id, str)
            or not event_id.strip()
            or not isinstance(source_path, str)
            or not _valid_source_path(source_path)
            or not is_sha256(source_fingerprint)
        ):
            raise event_map_error("Reviewed event map contains an invalid mapping.")
        if event_id in seen_event_ids:
            raise event_map_error(f"Reviewed event map repeats event ID {event_id!r}.")
        seen_event_ids.add(event_id)
        mappings.append(
            EventMapDecision(
                event_id=event_id,
                source_path=source_path,
                source_fingerprint=str(source_fingerprint),
            )
        )
    return ReviewedEventMap(
        schema_version=_EVENT_MAP_SCHEMA_VERSION,
        ledger_ref=ledger_ref,
        content_sha256=hashlib.sha256(contents).hexdigest(),
        mappings=tuple(mappings),
    )


def render_event_map_template(
    ledger_ref: str, unresolved_events: Sequence[dict[str, object]]
) -> str:
    lines = ["schema_version: 1", f"ledger_ref: {json.dumps(ledger_ref)}", "mappings:"]
    if not unresolved_events:
        lines.append("  []")
        return "\n".join(lines) + "\n"

    for event in unresolved_events:
        event_id = str(event.get("event_id", ""))
        lines.extend(
            [
                f"  - event_id: {json.dumps(event_id)}",
                '    source_path: ""',
                '    source_fingerprint: ""',
            ]
        )
        stored_task_id = event.get("stored_task_id")
        name = event.get("event")
        timestamp = event.get("timestamp")
        lines.append(
            "    # Review "
            f"{_comment_value(stored_task_id)} {_comment_value(name)} "
            f"at {_comment_value(timestamp)} and choose one candidate below."
        )
        candidates = event.get("candidates")
        if isinstance(candidates, list):
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                generation = _comment_value(candidate.get("generation"))
                source_path = _comment_value(candidate.get("source_path"))
                fingerprint = _comment_value(candidate.get("source_fingerprint"))
                task_uuid = _comment_value(candidate.get("task_uuid"))
                title = _comment_value(candidate.get("title"))
                lines.append(
                    "    # candidate "
                    f"{generation}: {source_path} sha256={fingerprint} "
                    f"task_uuid={task_uuid} title={title}"
                )
    return "\n".join(lines) + "\n"


def _comment_value(value: object) -> str:
    return " ".join(str(value if value is not None else "").split())


def write_event_map_template(path: Path, contents: str) -> None:
    from taskledger.storage.atomic import atomic_create_text

    if path.exists() or path.is_symlink():
        raise LaunchError(f"Event map template already exists: {path}.")
    try:
        atomic_create_text(path, contents)
    except LaunchError as exc:
        if path.exists() or path.is_symlink():
            raise LaunchError(f"Event map template already exists: {path}.") from exc
        raise
