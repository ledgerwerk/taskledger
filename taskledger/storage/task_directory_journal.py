from __future__ import annotations

import base64
import json
from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT, parse_uuid7
from taskledger.storage.atomic import atomic_write_text
from taskledger.storage.task_identity import (
    LEGACY_GAP_CREATED_AT,
    missing_legacy_task_ids,
)

_JOURNAL_NAME = "task-directory-migration-v5-to-v6.json"


def _parse_legacy_id(value: str, path: Path) -> tuple[str, int]:
    try:
        parts = TASK_ID_FORMAT.parse_parts(value)
    except ValueError as exc:
        raise LaunchError(
            f"Malformed legacy task allocation {path}: {value!r}."
        ) from exc
    canonical = TASK_ID_FORMAT.format(parts.number)
    if canonical != value:
        raise LaunchError(f"Non-canonical legacy task ID {value!r} at {path}.")
    if parts.number < 1:
        raise LaunchError(f"Legacy task ID {value!r} must be positive.")
    return canonical, parts.number


def _is_uuid_directory_name(value: str) -> bool:
    if len(value) != 36 or value.count("-") != 4:
        return False

    try:
        return str(parse_uuid7(value)) == value
    except ValueError:
        return False


def _journal_list(journal: dict[str, object], key: str) -> list[dict[str, object]]:
    value = journal.get(key)
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise LaunchError(f"Migration journal field {key!r} is invalid.")
    return value


def _validate_journal_entries(journal: dict[str, object]) -> None:
    task_entries = _journal_list(journal, "task_renames")
    tombstone_entries = _journal_list(journal, "tombstone_renames")
    legacy_ids: set[str] = set()
    task_uuids: set[str] = set()

    for item in task_entries:
        legacy_id = item.get("legacy_task_id")
        task_uuid = item.get("task_uuid")
        if not isinstance(legacy_id, str) or not isinstance(task_uuid, str):
            raise LaunchError("Migration journal contains an invalid task identity.")
        _parse_legacy_id(legacy_id, Path(legacy_id))
        if not _is_uuid_directory_name(task_uuid):
            raise LaunchError(
                f"Migration journal contains an invalid UUID: {task_uuid!r}."
            )
        if (
            item.get("old") != f"tasks/{legacy_id}"
            or item.get("new") != f"tasks/{task_uuid}"
            or legacy_id in legacy_ids
            or task_uuid in task_uuids
        ):
            raise LaunchError("Migration journal contains conflicting task paths.")
        legacy_ids.add(legacy_id)
        task_uuids.add(task_uuid)

    for item in tombstone_entries:
        legacy_id = item.get("legacy_task_id")
        task_uuid = item.get("task_uuid")
        encoded = item.get("original_contents_base64")
        document = item.get("document")
        if (
            not isinstance(legacy_id, str)
            or not isinstance(task_uuid, str)
            or not isinstance(encoded, str)
            or not isinstance(document, dict)
        ):
            raise LaunchError(
                "Migration journal contains an invalid tombstone identity."
            )
        _parse_legacy_id(legacy_id, Path(legacy_id))
        if not _is_uuid_directory_name(task_uuid):
            raise LaunchError(
                f"Migration journal contains an invalid UUID: {task_uuid!r}."
            )
        if (
            item.get("old") != f"tombstones/{legacy_id}.toml"
            or item.get("new") != f"tombstones/{task_uuid}.toml"
            or legacy_id in legacy_ids
            or task_uuid in task_uuids
            or document.get("schema_version") != 1
            or document.get("object_type") != "task_id_tombstone"
            or document.get("id") != legacy_id
            or not isinstance(document.get("reason"), str)
            or not isinstance(document.get("created_at"), str)
        ):
            raise LaunchError("Migration journal contains conflicting tombstone data.")
        try:
            base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise LaunchError(
                "Migration journal has invalid tombstone backup data."
            ) from exc
        legacy_ids.add(legacy_id)
        task_uuids.add(task_uuid)
    for item in _journal_list(journal, "reservation_creates"):
        legacy_id = item.get("legacy_task_id")
        task_uuid = item.get("task_uuid")
        document = item.get("document")
        if (
            not isinstance(legacy_id, str)
            or not isinstance(task_uuid, str)
            or not isinstance(document, dict)
        ):
            raise LaunchError("Migration journal contains an invalid gap reservation.")
        _parse_legacy_id(legacy_id, Path(legacy_id))
        if not _is_uuid_directory_name(task_uuid):
            raise LaunchError(
                f"Migration journal contains an invalid UUID: {task_uuid!r}."
            )
        if (
            item.get("new") != f"tombstones/{task_uuid}.toml"
            or legacy_id in legacy_ids
            or task_uuid in task_uuids
            or document.get("schema_version") != 2
            or document.get("object_type") != "task_identity_tombstone"
            or document.get("task_uuid") != task_uuid
            or document.get("legacy_task_id") != legacy_id
            or document.get("created_at") != LEGACY_GAP_CREATED_AT
            or not isinstance(document.get("reason"), str)
        ):
            raise LaunchError(
                "Migration journal contains conflicting gap reservation data."
            )
        legacy_ids.add(legacy_id)
        task_uuids.add(task_uuid)
    if missing_legacy_task_ids(legacy_ids):
        raise LaunchError(
            "Migration journal does not reserve every legacy ordinal gap."
        )
    relation_backfills = journal.get("relation_backfills", [])
    if not isinstance(relation_backfills, list) or not all(
        isinstance(item, dict) for item in relation_backfills
    ):
        raise LaunchError("Migration journal relation backfills are invalid.")
    for item in relation_backfills:
        relative_path = item.get("path")
        encoded = item.get("original_contents_base64")
        fields = item.get("fields")
        path = Path(relative_path) if isinstance(relative_path, str) else Path("/")
        if (
            not isinstance(relative_path, str)
            or path.is_absolute()
            or ".." in path.parts
            or len(path.parts) < 3
            or path.parts[0] != "tasks"
            or path.suffix != ".md"
            or not isinstance(encoded, str)
            or not isinstance(fields, list)
            or not all(
                isinstance(field, str)
                and field in {"parent_task_uuid", "required_task_uuid"}
                for field in fields
            )
        ):
            raise LaunchError(
                "Migration journal contains an invalid relation backfill."
            )
        try:
            base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise LaunchError(
                "Migration journal has invalid relation backup data."
            ) from exc


def _read_journal(path: Path) -> dict[str, object] | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaunchError(
            f"Invalid task-directory migration journal {path}: {exc}"
        ) from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or payload.get("object_type") != "task_directory_migration"
        or payload.get("from_layout") != 5
        or payload.get("to_layout") != 6
        or payload.get("status") not in {"prepared", "complete", "rolled_back"}
    ):
        raise LaunchError(
            f"Task-directory migration journal {path} has invalid schema."
        )
    _journal_list(payload, "task_renames")
    _journal_list(payload, "tombstone_renames")
    _journal_list(payload, "reservation_creates")
    _validate_journal_entries(payload)
    return payload


def _write_journal(path: Path, journal: dict[str, object]) -> None:
    atomic_write_text(path, json.dumps(journal, indent=2, sort_keys=True) + "\n")
