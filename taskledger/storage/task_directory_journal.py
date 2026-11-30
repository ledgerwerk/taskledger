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


_RELATION_BACKFILL_FIELD_ORDER = (
    "parent_task_id",
    "parent_task_uuid",
    "task_id",
    "required_task_id",
    "required_task_uuid",
)
_RELATION_BACKFILL_FIELDS = frozenset(_RELATION_BACKFILL_FIELD_ORDER)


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


def _valid_relation_field_value(field: str, value: object) -> bool:
    if not isinstance(value, str):
        return False
    if field in {"parent_task_id", "task_id", "required_task_id"}:
        try:
            parts = TASK_ID_FORMAT.parse_parts(value)
        except ValueError:
            return False
        return parts.number >= 1 and TASK_ID_FORMAT.format(parts.number) == value
    if field in {"parent_task_uuid", "required_task_uuid"}:
        try:
            return str(parse_uuid7(value)) == value
        except ValueError:
            return False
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
                isinstance(field, str) and field in _RELATION_BACKFILL_FIELDS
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


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _safe_relative_path(value: object) -> Path | None:
    if not isinstance(value, str):
        return None
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts or "." in path.parts:
        return None
    return path


def _valid_base64(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return False
    return True


def _validate_mixed_metadata(journal: dict[str, object]) -> None:
    guard_version = journal.get("relation_guard_version")
    if (
        journal.get("mode") != "mixed_reconciliation"
        or journal.get("status")
        not in {
            "prepared",
            "complete",
            "rolled_back",
            "rollback_incomplete",
            "rollback_in_progress",
        }
        or not _is_sha256(journal.get("plan_id"))
        or not isinstance(journal.get("reason"), str)
        or not str(journal.get("reason", "")).strip()
        or not _is_sha256(journal.get("source_fingerprint"))
        or not _is_sha256(journal.get("inventory_fingerprint"))
        or not isinstance(journal.get("prepared_at"), str)
        or not _is_uuid_directory_name(str(journal.get("transaction_id", "")))
        or (
            guard_version is not None
            and (isinstance(guard_version, bool) or guard_version != 1)
        )
    ):
        raise LaunchError("Mixed-recovery journal has invalid metadata.")


def _validate_mixed_inventory(journal: dict[str, object]) -> None:
    inventory = journal.get("inventory_before")
    if not isinstance(inventory, list):
        raise LaunchError("Mixed-recovery journal identity inventory is invalid.")
    for row in inventory:
        if (
            not isinstance(row, list)
            or len(row) != 4
            or not isinstance(row[0], str)
            or not isinstance(row[1], str)
            or not isinstance(row[2], str)
            or (row[3] is not None and not isinstance(row[3], str))
        ):
            raise LaunchError("Mixed-recovery journal identity inventory is invalid.")


def _validate_mixed_fingerprints(journal: dict[str, object]) -> None:
    fingerprints = journal.get("source_fingerprints")
    if not isinstance(fingerprints, list):
        raise LaunchError("Mixed-recovery journal source fingerprints are invalid.")
    fixed_paths = {"ledger_manifest", "storage_meta", "tasks", "tombstones"}
    for item in fingerprints:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not _is_sha256(item.get("sha256"))
        ):
            raise LaunchError("Mixed-recovery journal source fingerprints are invalid.")
        path = item["path"]
        if path not in fixed_paths and _safe_relative_path(path) is None:
            raise LaunchError("Mixed-recovery journal contains an unsafe source path.")


def _validate_mixed_task_sources(
    journal: dict[str, object],
) -> tuple[set[str], set[str], dict[str, str], set[str]]:
    legacy_ids: set[str] = set()
    task_uuids: set[str] = set()
    task_paths: set[str] = set()
    rename_roots: dict[str, str] = {}
    preexisting_uuid_roots: set[str] = set()
    for item in _journal_list(journal, "task_renames"):
        legacy_id = item.get("legacy_task_id")
        task_uuid = item.get("task_uuid")
        old = item.get("old")
        new = item.get("new")
        if (
            not isinstance(legacy_id, str)
            or not isinstance(task_uuid, str)
            or not _is_uuid_directory_name(task_uuid)
            or old != f"tasks/{legacy_id}"
            or new != f"tasks/{task_uuid}"
            or item.get("status") not in {"pending", "complete"}
            or not _is_sha256(item.get("source_fingerprint"))
            or (
                item.get("applied_fingerprint") is not None
                and not _is_sha256(item.get("applied_fingerprint"))
            )
            or (
                item.get("protected_fingerprint") is not None
                and not _is_sha256(item.get("protected_fingerprint"))
            )
        ):
            raise LaunchError("Mixed-recovery journal contains an invalid task rename.")
        _parse_legacy_id(legacy_id, Path(legacy_id))
        if legacy_id in legacy_ids or task_uuid in task_uuids or new in task_paths:
            raise LaunchError(
                "Mixed-recovery journal contains conflicting task identities."
            )
        legacy_ids.add(legacy_id)
        task_uuids.add(task_uuid)
        task_paths.add(new)
        rename_roots[new] = old

    for item in _journal_list(journal, "preexisting_uuid_sources"):
        path_text = item.get("path")
        task_uuid = item.get("task_uuid")
        legacy_id = item.get("legacy_task_id")
        path = _safe_relative_path(path_text)
        if (
            path is None
            or len(path.parts) != 2
            or path.parts[0] != "tasks"
            or not isinstance(task_uuid, str)
            or path.parts[1] != task_uuid
            or not _is_uuid_directory_name(task_uuid)
            or not _is_sha256(item.get("source_fingerprint"))
            or (legacy_id is not None and not isinstance(legacy_id, str))
            or (
                item.get("protected_fingerprint") is not None
                and not _is_sha256(item.get("protected_fingerprint"))
            )
        ):
            raise LaunchError("Mixed-recovery journal contains an invalid UUID source.")
        if task_uuid in task_uuids or path_text in task_paths:
            raise LaunchError(
                "Mixed-recovery journal contains conflicting UUID sources."
            )
        if isinstance(legacy_id, str):
            _parse_legacy_id(legacy_id, path)
            if legacy_id in legacy_ids:
                raise LaunchError(
                    "Mixed-recovery journal contains duplicate legacy IDs."
                )
            legacy_ids.add(legacy_id)
        task_uuids.add(task_uuid)
        task_paths.add(str(path_text))
        preexisting_uuid_roots.add(path.as_posix())
    return legacy_ids, task_uuids, rename_roots, preexisting_uuid_roots


def _validate_mixed_tombstones(
    journal: dict[str, object], legacy_ids: set[str], task_uuids: set[str]
) -> None:
    for item in _journal_list(journal, "tombstone_conversions"):
        legacy_id = item.get("legacy_task_id")
        task_uuid = item.get("task_uuid")
        document = item.get("document")
        if (
            not isinstance(legacy_id, str)
            or not isinstance(task_uuid, str)
            or not _is_uuid_directory_name(task_uuid)
            or item.get("old") != f"tombstones/{legacy_id}.toml"
            or item.get("new") != f"tombstones/{task_uuid}.toml"
            or not isinstance(document, dict)
            or not _valid_base64(item.get("original_contents_base64"))
            or not _is_sha256(item.get("source_sha256"))
            or item.get("status") not in {"pending", "destination_written", "complete"}
        ):
            raise LaunchError(
                "Mixed-recovery journal contains an invalid tombstone conversion."
            )
        _parse_legacy_id(legacy_id, Path(legacy_id))
        if legacy_id in legacy_ids or task_uuid in task_uuids:
            raise LaunchError(
                "Mixed-recovery journal contains conflicting tombstone identities."
            )
        if (
            document.get("schema_version") != 2
            or document.get("object_type") != "task_identity_tombstone"
            or document.get("task_uuid") != task_uuid
            or document.get("legacy_task_id") != legacy_id
            or not isinstance(document.get("reason"), str)
            or not isinstance(document.get("created_at"), str)
        ):
            raise LaunchError("Mixed-recovery journal tombstone document is invalid.")
        legacy_ids.add(legacy_id)
        task_uuids.add(task_uuid)


def _validate_mixed_reservations(
    journal: dict[str, object], legacy_ids: set[str], task_uuids: set[str]
) -> None:
    for item in _journal_list(journal, "reservation_creates"):
        legacy_id = item.get("legacy_task_id")
        task_uuid = item.get("task_uuid")
        document = item.get("document")
        if (
            not isinstance(legacy_id, str)
            or not isinstance(task_uuid, str)
            or not _is_uuid_directory_name(task_uuid)
            or item.get("new") != f"tombstones/{task_uuid}.toml"
            or not isinstance(document, dict)
            or item.get("status") not in {"pending", "complete"}
        ):
            raise LaunchError(
                "Mixed-recovery journal contains an invalid gap reservation."
            )
        _parse_legacy_id(legacy_id, Path(legacy_id))
        if legacy_id in legacy_ids or task_uuid in task_uuids:
            raise LaunchError(
                "Mixed-recovery journal contains conflicting gap reservations."
            )
        if (
            document.get("schema_version") != 2
            or document.get("object_type") != "task_identity_tombstone"
            or document.get("task_uuid") != task_uuid
            or document.get("legacy_task_id") != legacy_id
            or not isinstance(document.get("reason"), str)
            or not isinstance(document.get("created_at"), str)
        ):
            raise LaunchError("Mixed-recovery journal gap document is invalid.")
        legacy_ids.add(legacy_id)
        task_uuids.add(task_uuid)


def _validate_mixed_relations(
    journal: dict[str, object],
    rename_roots: dict[str, str],
    preexisting_uuid_roots: set[str],
) -> None:

    guard_version = journal.get("relation_guard_version")
    for item in _journal_list(journal, "relation_backfills"):
        path = _safe_relative_path(item.get("path"))
        rollback_path = _safe_relative_path(item.get("rollback_path"))
        fields = item.get("fields")
        values = item.get("values")
        if (
            path is None
            or rollback_path is None
            or len(path.parts) < 3
            or path.parts[0] != "tasks"
            or path.suffix != ".md"
            or not _valid_base64(item.get("original_contents_base64"))
            or not _is_sha256(item.get("source_sha256"))
            or not _is_sha256(item.get("expected_sha256"))
            or item.get("status") not in {"pending", "complete"}
            or not isinstance(fields, list)
            or not fields
            or not all(
                isinstance(field, str) and field in _RELATION_BACKFILL_FIELDS
                for field in fields
            )
            or len(fields) != len(set(fields))
            or fields
            != [field for field in _RELATION_BACKFILL_FIELD_ORDER if field in fields]
            or not isinstance(values, dict)
            or set(values) != set(fields)
            or any(
                not _valid_relation_field_value(field, value)
                for field, value in values.items()
            )
        ):
            raise LaunchError(
                "Mixed-recovery journal contains an invalid relation backfill."
            )

        relative_path = path.as_posix()
        legacy_matches = [
            root for root in rename_roots if relative_path.startswith(f"{root}/")
        ]
        native_matches = [
            root
            for root in preexisting_uuid_roots
            if relative_path.startswith(f"{root}/")
        ]
        if len(legacy_matches) + len(native_matches) != 1:
            raise LaunchError(
                "Mixed-recovery relation is outside its recorded task sources.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={"source": relative_path},
            )

        if legacy_matches:
            rename_root = legacy_matches[0]
            expected_rollback_path = (
                f"{rename_roots[rename_root]}{relative_path[len(rename_root) :]}"
            )
            if rollback_path.as_posix() != expected_rollback_path:
                raise LaunchError("Mixed-recovery relation rollback path is invalid.")
            if guard_version == 1:
                owner = next(
                    item
                    for item in _journal_list(journal, "task_renames")
                    if item.get("new") == rename_root
                )
                if not _is_sha256(owner.get("protected_fingerprint")):
                    raise LaunchError(
                        "Guarded mixed-recovery relation owner lacks a "
                        "protected fingerprint."
                    )
        else:
            native_root = native_matches[0]
            if guard_version != 1 or rollback_path.as_posix() != relative_path:
                raise LaunchError(
                    "Native mixed-recovery relations require guarded in-place paths."
                )
            owner = next(
                item
                for item in _journal_list(journal, "preexisting_uuid_sources")
                if item.get("path") == native_root
            )
            if not _is_sha256(owner.get("protected_fingerprint")):
                raise LaunchError(
                    "Guarded native relation owner lacks a protected fingerprint."
                )


def _validate_mixed_journal(journal: dict[str, object]) -> None:
    _validate_mixed_metadata(journal)
    _validate_mixed_inventory(journal)
    _validate_mixed_fingerprints(journal)
    legacy_ids, task_uuids, rename_roots, preexisting_uuid_roots = (
        _validate_mixed_task_sources(journal)
    )
    _validate_mixed_tombstones(journal, legacy_ids, task_uuids)
    _validate_mixed_reservations(journal, legacy_ids, task_uuids)
    _validate_mixed_relations(journal, rename_roots, preexisting_uuid_roots)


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
        or payload.get("schema_version") not in {1, 2}
        or payload.get("object_type") != "task_directory_migration"
        or payload.get("from_layout") != 5
        or payload.get("to_layout") != 6
    ):
        raise LaunchError(
            f"Task-directory migration journal {path} has invalid schema."
        )

    if payload["schema_version"] == 1:
        if payload.get("status") not in {"prepared", "complete", "rolled_back"}:
            raise LaunchError(
                f"Task-directory migration journal {path} has invalid schema."
            )
        _journal_list(payload, "task_renames")
        _journal_list(payload, "tombstone_renames")
        _journal_list(payload, "reservation_creates")
        _validate_journal_entries(payload)
    else:
        _validate_mixed_journal(payload)
    return payload


def _write_journal(path: Path, journal: dict[str, object]) -> None:
    atomic_write_text(path, json.dumps(journal, indent=2, sort_keys=True) + "\n")
