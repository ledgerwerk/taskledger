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


_EVENT_MAP_V2_SCHEMA_VERSION = 2
_BATCH_KEYS = {
    "group_id",
    "source_path",
    "source_fingerprint",
    "event_count",
    "event_ids_sha256",
}
_EVENT_MAP_SCHEMA_VERSION = 1
_EVENT_MAP_KEYS = {"schema_version", "ledger_ref", "mappings"}
_MAPPING_KEYS = {"event_id", "source_path", "source_fingerprint"}


@dataclass(frozen=True, slots=True)
class EventMapDecision:
    """Describe one reviewed source-to-event mapping.

    Effects:
    pure
    """

    event_id: str
    source_path: str
    source_fingerprint: str

    def to_dict(self) -> dict[str, str]:
        """Serialize the mapping's stable fields.

        Effects:
        pure
        """
        return {
            "event_id": self.event_id,
            "source_path": self.source_path,
            "source_fingerprint": self.source_fingerprint,
        }


@dataclass(frozen=True, slots=True)
class EventMapBatchDecision:
    """Describe a reviewed group of source events.

    Effects:
    pure
    """

    group_id: str
    source_path: str
    source_fingerprint: str
    event_count: int
    event_ids_sha256: str


@dataclass(frozen=True, slots=True)
class ReviewedEventMap:
    """Validated reviewed mappings and their source-content digest.

    Effects:
    pure
    """

    schema_version: int
    ledger_ref: str
    content_sha256: str
    mappings: tuple[EventMapDecision, ...]
    batches: tuple[EventMapBatchDecision, ...] = ()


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
    """Construct the stable invalid-event-map error.

    Effects:
    pure
    """
    return LaunchError(message, code="TASKLEDGER_EVENT_MAP_INVALID")


def load_reviewed_event_map(path: Path, *, ledger_ref: str) -> ReviewedEventMap:
    """Load and validate a reviewed event map for one ledger reference.

    Effects:
    filesystem-read
    """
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
    if not isinstance(payload, dict):
        raise event_map_error("Reviewed event map must be a mapping.")
    version = payload.get("schema_version")
    if (
        not isinstance(version, int)
        or isinstance(version, bool)
        or version not in {_EVENT_MAP_SCHEMA_VERSION, _EVENT_MAP_V2_SCHEMA_VERSION}
    ):
        raise event_map_error("Reviewed event map schema_version is unsupported.")
    expected_keys = (
        _EVENT_MAP_KEYS
        if version == _EVENT_MAP_SCHEMA_VERSION
        else {"schema_version", "ledger_ref", "batches", "mappings"}
    )
    if set(payload) != expected_keys:
        raise event_map_error(
            "Reviewed event map fields do not match its schema version."
        )
    if payload.get("ledger_ref") != ledger_ref:
        raise event_map_error(
            "Reviewed event map ledger_ref does not match the selected ledger."
        )
    raw_mappings = payload.get("mappings")
    if not isinstance(raw_mappings, list):
        raise event_map_error("Reviewed event map mappings must be a list.")

    batches: list[EventMapBatchDecision] = []
    seen_group_ids: set[str] = set()
    raw_batches = payload.get("batches", [])
    if not isinstance(raw_batches, list):
        raise event_map_error("Reviewed event map batches must be a list.")
    for row in raw_batches:
        if not isinstance(row, dict) or set(row) != _BATCH_KEYS:
            raise event_map_error(
                "Each reviewed event batch must contain only group_id, source_path, "
                "source_fingerprint, event_count, and event_ids_sha256."
            )
        group_id = row.get("group_id")
        source_path = row.get("source_path")
        source_fingerprint = row.get("source_fingerprint")
        event_count = row.get("event_count")
        event_ids_sha256 = row.get("event_ids_sha256")
        if (
            not is_sha256(group_id)
            or not isinstance(source_path, str)
            or not _valid_source_path(source_path)
            or not is_sha256(source_fingerprint)
            or not isinstance(event_count, int)
            or isinstance(event_count, bool)
            or event_count <= 0
            or not is_sha256(event_ids_sha256)
        ):
            raise event_map_error("Reviewed event map contains an invalid batch.")
        normalized_group_id = str(group_id)
        if normalized_group_id in seen_group_ids:
            raise event_map_error(
                f"Reviewed event map repeats group ID {normalized_group_id!r}."
            )
        seen_group_ids.add(normalized_group_id)
        batches.append(
            EventMapBatchDecision(
                group_id=normalized_group_id,
                source_path=source_path,
                source_fingerprint=str(source_fingerprint),
                event_count=event_count,
                event_ids_sha256=str(event_ids_sha256),
            )
        )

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
        schema_version=version,
        ledger_ref=ledger_ref,
        content_sha256=hashlib.sha256(contents).hexdigest(),
        mappings=tuple(mappings),
        batches=tuple(batches),
    )


def render_event_map_template(
    ledger_ref: str,
    unresolved_events: Sequence[dict[str, object]],
    unresolved_groups: Sequence[dict[str, object]] | None = None,
) -> str:
    """Render a review template for unresolved event mappings.

    Effects:
    pure
    """
    if unresolved_groups is None:
        return _render_v1_event_map_template(ledger_ref, unresolved_events)
    lines = [
        "schema_version: 2",
        f"ledger_ref: {json.dumps(ledger_ref)}",
        "batches:",
    ]
    if not unresolved_groups:
        lines.append("  []")
    for group in unresolved_groups:
        group_id = str(group.get("group_id", ""))
        lines.extend(
            [
                f"  - group_id: {json.dumps(group_id)}",
                '    source_path: ""',
                '    source_fingerprint: ""',
                f"    event_count: {group.get('event_count', 0)}",
                (
                    "    event_ids_sha256: "
                    f"{json.dumps(str(group.get('event_ids_sha256', '')))}"
                ),
                (
                    "    # Review "
                    f"{_comment_value(group.get('stored_task_id'))}: "
                    f"{group.get('event_count', 0)} events, "
                    f"{_comment_value(group.get('first_timestamp'))} .. "
                    f"{_comment_value(group.get('last_timestamp'))}; "
                    f"reason: {_comment_value(group.get('reason'))}"
                ),
            ]
        )
        candidates = group.get("candidates")
        if isinstance(candidates, list):
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                lines.append(
                    "    # candidate "
                    f"{_comment_value(candidate.get('generation'))}: "
                    f"{_comment_value(candidate.get('source_path'))} "
                    f"sha256={_comment_value(candidate.get('source_fingerprint'))} "
                    f"task_uuid={_comment_value(candidate.get('task_uuid'))} "
                    f"title={_comment_value(candidate.get('title'))}"
                )
    lines.extend(["mappings:", "  []"])
    if unresolved_events:
        lines.append(
            "# Individual mappings may be added for events not covered by a batch."
        )
    return "\n".join(lines) + "\n"


def _render_v1_event_map_template(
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
        lines.append(
            "    # Review "
            f"{_comment_value(event.get('stored_task_id'))} "
            f"{_comment_value(event.get('event'))} "
            f"at {_comment_value(event.get('timestamp'))} "
            "and choose one candidate below."
        )
        candidates = event.get("candidates")
        if isinstance(candidates, list):
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                lines.append(
                    "    # candidate "
                    f"{_comment_value(candidate.get('generation'))}: "
                    f"{_comment_value(candidate.get('source_path'))} "
                    f"sha256={_comment_value(candidate.get('source_fingerprint'))} "
                    f"task_uuid={_comment_value(candidate.get('task_uuid'))} "
                    f"title={_comment_value(candidate.get('title'))}"
                )
    return "\n".join(lines) + "\n"


def _comment_value(value: object) -> str:
    return " ".join(str(value if value is not None else "").split())


def write_event_map_template(path: Path, contents: str) -> None:
    """Create a reviewed event-map template without overwriting a file.

    Effects:
    filesystem-read
    filesystem-write
    """
    from taskledger.storage.atomic import atomic_create_text

    if path.exists() or path.is_symlink():
        raise LaunchError(f"Event map template already exists: {path}.")
    try:
        atomic_create_text(path, contents)
    except LaunchError as exc:
        if path.exists() or path.is_symlink():
            raise LaunchError(f"Event map template already exists: {path}.") from exc
        raise
