from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT, parse_uuid7
from taskledger.storage.common import is_sha256
from taskledger.storage.recovery_transaction import (
    read_journal,
    safe_relative_path,
    write_journal,
)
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
        or not is_sha256(journal.get("plan_id"))
        or not isinstance(journal.get("reason"), str)
        or not str(journal.get("reason", "")).strip()
        or not is_sha256(journal.get("source_fingerprint"))
        or not is_sha256(journal.get("inventory_fingerprint"))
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
    fixed_paths = {
        "ledger_manifest",
        "storage_meta",
        "tasks",
        "tombstones",
        "event_logs",
    }
    for item in fingerprints:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not is_sha256(item.get("sha256"))
        ):
            raise LaunchError("Mixed-recovery journal source fingerprints are invalid.")
        path = item["path"]
        if path not in fixed_paths and safe_relative_path(path) is None:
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
            or not isinstance(old, str)
            or not isinstance(new, str)
            or old != f"tasks/{legacy_id}"
            or new != f"tasks/{task_uuid}"
            or item.get("status") not in {"pending", "complete"}
            or not is_sha256(item.get("source_fingerprint"))
            or (
                item.get("applied_fingerprint") is not None
                and not is_sha256(item.get("applied_fingerprint"))
            )
            or (
                item.get("protected_fingerprint") is not None
                and not is_sha256(item.get("protected_fingerprint"))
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
        path = safe_relative_path(path_text)
        if (
            path is None
            or len(path.parts) != 2
            or path.parts[0] != "tasks"
            or not isinstance(task_uuid, str)
            or path.parts[1] != task_uuid
            or not _is_uuid_directory_name(task_uuid)
            or not is_sha256(item.get("source_fingerprint"))
            or (legacy_id is not None and not isinstance(legacy_id, str))
            or (
                item.get("protected_fingerprint") is not None
                and not is_sha256(item.get("protected_fingerprint"))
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
            or not is_sha256(item.get("source_sha256"))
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
        path = safe_relative_path(item.get("path"))
        rollback_path = safe_relative_path(item.get("rollback_path"))
        fields = item.get("fields")
        values = item.get("values")
        if (
            path is None
            or rollback_path is None
            or len(path.parts) < 3
            or path.parts[0] != "tasks"
            or path.suffix != ".md"
            or not _valid_base64(item.get("original_contents_base64"))
            or not is_sha256(item.get("source_sha256"))
            or not is_sha256(item.get("expected_sha256"))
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
                if not is_sha256(owner.get("protected_fingerprint")):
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
            if not is_sha256(owner.get("protected_fingerprint")):
                raise LaunchError(
                    "Guarded native relation owner lacks a protected fingerprint."
                )


def _validate_recovery_backup_fields(journal: dict[str, object]) -> None:
    required = journal.get("backup_required")
    backup = journal.get("backup")
    if required is not None and not isinstance(required, bool):
        raise LaunchError("Mixed-recovery backup requirement is invalid.")
    if required is True and not isinstance(backup, dict):
        raise LaunchError("Mixed-recovery journal is missing its required backup.")
    if backup is None:
        return
    if not isinstance(backup, dict):
        raise LaunchError("Mixed-recovery backup metadata is invalid.")
    scope = backup.get("scope")
    file_count = backup.get("file_count")
    if (
        not isinstance(backup.get("path"), str)
        or not Path(str(backup.get("path"))).is_absolute()
        or not is_sha256(backup.get("sha256"))
        or not isinstance(backup.get("created_at"), str)
        or backup.get("verified") is not True
        or backup.get("schema_version") != 1
        or not isinstance(file_count, int)
        or isinstance(file_count, bool)
        or file_count < 0
        or not isinstance(scope, list)
        or not scope
        or not all(isinstance(item, str) for item in scope)
        or len(scope) != len(set(scope))
    ):
        raise LaunchError("Mixed-recovery backup metadata is invalid.")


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

    _validate_recovery_backup_fields(journal)


def _validate_reallocation_inventory(journal: dict[str, object]) -> dict[str, str]:
    inventory = journal.get("inventory_after")
    if not isinstance(inventory, list):
        raise LaunchError("Mixed-recovery final inventory is invalid.")
    task_uuids: set[str] = set()
    task_ids: set[str] = set()
    task_id_by_uuid: dict[str, str] = {}
    for row in inventory:
        if (
            not isinstance(row, list)
            or len(row) != 4
            or not isinstance(row[0], str)
            or not isinstance(row[1], str)
            or not isinstance(row[2], str)
            or (row[3] is not None and not isinstance(row[3], str))
        ):
            raise LaunchError("Mixed-recovery final inventory is invalid.")
        try:
            task_uuid = parse_uuid7(row[1])
            parts = TASK_ID_FORMAT.parse_parts(row[0])
        except ValueError as exc:
            raise LaunchError(
                "Mixed-recovery final inventory has invalid identity data."
            ) from exc
        if (
            str(task_uuid) != row[1]
            or TASK_ID_FORMAT.format(parts.number) != row[0]
            or row[1] in task_uuids
            or row[0] in task_ids
        ):
            raise LaunchError(
                "Mixed-recovery final inventory has conflicting identities."
            )
        task_uuids.add(row[1])
        task_ids.add(row[0])
        task_id_by_uuid[row[1]] = row[0]
    return task_id_by_uuid


def _validate_reallocation_reference_rows(
    journal: dict[str, object], final_task_ids: dict[str, str]
) -> None:
    for key in ("relationship_references", "active_references"):
        rows = journal.get(key)
        if not isinstance(rows, list):
            raise LaunchError(f"Mixed-recovery {key} are invalid.")
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("path"), str)
                or not isinstance(row.get("field"), str)
            ):
                raise LaunchError(f"Mixed-recovery {key} are invalid.")
            decision = row.get("decision")
            if key == "active_references" and row.get("field") == "decision":
                before = row.get("before_contents_base64")
                after = row.get("after_contents_base64")
                if (
                    row.get("path") != "active-task"
                    or decision not in {"clear", "rebind"}
                    or not is_sha256(row.get("source_sha256"))
                    or not _valid_base64(before)
                    or hashlib.sha256(
                        base64.b64decode(str(before), validate=True)
                    ).hexdigest()
                    != row.get("source_sha256")
                    or row.get("status") not in {"pending", "complete", "rolled_back"}
                    or (decision == "clear" and after is not None)
                    or (decision == "rebind" and not _valid_base64(after))
                ):
                    raise LaunchError("Mixed-recovery active-task decision is invalid.")
                continue
            allowed_decisions = {"stable", "backfill", "blocked"}
            if key == "active_references":
                allowed_decisions.update({"clear", "rebind"})
            if decision not in allowed_decisions:
                raise LaunchError(f"Mixed-recovery {key} are invalid.")
            if any(
                row.get(field) is not None and not isinstance(row.get(field), str)
                for field in ("stored_task_id", "stored_task_uuid")
            ):
                raise LaunchError(f"Mixed-recovery {key} are invalid.")
            if decision in {"stable", "backfill", "rebind"}:
                resolved_uuid = row.get("resolved_task_uuid")
                resolved_id = row.get("resolved_task_id")
                if (
                    not isinstance(resolved_uuid, str)
                    or not isinstance(resolved_id, str)
                    or final_task_ids.get(resolved_uuid) != resolved_id
                ):
                    raise LaunchError(f"Mixed-recovery {key} are invalid.")
            elif not isinstance(row.get("reason"), str):
                raise LaunchError(f"Mixed-recovery {key} are invalid.")
            source_sha256 = row.get("source_sha256")
            if source_sha256 is not None and not is_sha256(source_sha256):
                raise LaunchError(f"Mixed-recovery {key} are invalid.")


def _validate_reallocation_journal(journal: dict[str, object]) -> None:
    if journal.get("recovery_mode") != "completed_receipt_reallocation":
        raise LaunchError("Mixed-recovery schema-3 mode is invalid.")
    final_task_ids = _validate_reallocation_inventory(journal)
    prior_receipt = journal.get("prior_receipt")
    if not isinstance(prior_receipt, dict):
        raise LaunchError("Mixed-recovery predecessor receipt is invalid.")
    receipt_bytes = prior_receipt.get("contents_base64")
    if (
        prior_receipt.get("path") != _JOURNAL_NAME
        or prior_receipt.get("schema_version") != 1
        or not isinstance(prior_receipt.get("completed_at"), str)
        or not is_sha256(prior_receipt.get("sha256"))
        or not _valid_base64(receipt_bytes)
    ):
        raise LaunchError("Mixed-recovery predecessor receipt is invalid.")
    decoded_receipt = base64.b64decode(str(receipt_bytes), validate=True)
    if hashlib.sha256(decoded_receipt).hexdigest() != prior_receipt.get("sha256"):
        raise LaunchError("Mixed-recovery predecessor receipt checksum is invalid.")
    transaction_id = str(journal.get("transaction_id", ""))
    expected_archive = f"_recovery/predecessor-receipts/{transaction_id}.json"
    if prior_receipt.get("archive_path") != expected_archive:
        raise LaunchError("Mixed-recovery predecessor archive path is invalid.")

    actions = _journal_list(journal, "task_reallocations")
    if not actions:
        raise LaunchError("Mixed-recovery journal has no task reallocations.")
    old_paths: set[str] = set()
    new_paths: set[str] = set()
    for action in actions:
        old = action.get("old")
        new = action.get("new")
        alias = action.get("legacy_task_id")
        task_uuid = action.get("task_uuid")
        task_id = action.get("task_id")
        if (
            not isinstance(alias, str)
            or not isinstance(task_uuid, str)
            or not isinstance(task_id, str)
            or old != f"tasks/{alias}"
            or new != f"tasks/{task_uuid}"
            or not _is_uuid_directory_name(task_uuid)
            or not is_sha256(action.get("source_fingerprint"))
            or not is_sha256(action.get("edited_fingerprint"))
            or action.get("status")
            not in {
                "pending",
                "identity_metadata_written",
                "bundle_moved",
                "complete",
            }
            or not _valid_base64(action.get("edited_files_base64"))
        ):
            raise LaunchError(
                "Mixed-recovery journal has an invalid task reallocation."
            )
        _parse_legacy_id(alias, Path(alias))
        _parse_legacy_id(task_id, Path(task_id))
        if (
            old in old_paths
            or new in new_paths
            or final_task_ids.get(task_uuid) != task_id
        ):
            raise LaunchError("Mixed-recovery journal has conflicting reallocations.")
        old_paths.add(str(old))
        new_paths.add(str(new))
        try:
            edited_files = json.loads(
                base64.b64decode(str(action["edited_files_base64"]), validate=True)
            )
        except (ValueError, TypeError) as exc:
            raise LaunchError(
                "Mixed-recovery edited-file evidence is invalid."
            ) from exc
        if not isinstance(edited_files, list) or not edited_files:
            raise LaunchError("Mixed-recovery edited-file evidence is invalid.")
        file_paths: set[str] = set()
        for edited in edited_files:
            if not isinstance(edited, dict):
                raise LaunchError("Mixed-recovery edited-file evidence is invalid.")
            relative = safe_relative_path(edited.get("path"))
            original = edited.get("original_contents_base64")
            expected = edited.get("expected_contents_base64")
            if (
                relative is None
                or relative.suffix != ".md"
                or relative.as_posix() in file_paths
                or isinstance(edited.get("mode"), bool)
                or not isinstance(edited.get("mode"), int)
                or not 0 <= edited["mode"] <= 0o777
                or not _valid_base64(original)
                or not _valid_base64(expected)
                or not is_sha256(edited.get("source_sha256"))
                or not is_sha256(edited.get("expected_sha256"))
                or edited.get("status") not in {"pending", "complete"}
            ):
                raise LaunchError("Mixed-recovery edited-file evidence is invalid.")
            original_bytes = base64.b64decode(str(original), validate=True)
            expected_bytes = base64.b64decode(str(expected), validate=True)
            if hashlib.sha256(original_bytes).hexdigest() != edited.get(
                "source_sha256"
            ) or hashlib.sha256(expected_bytes).hexdigest() != edited.get(
                "expected_sha256"
            ):
                raise LaunchError("Mixed-recovery edited-file checksum is invalid.")
            file_paths.add(relative.as_posix())
        if "task.md" not in file_paths:
            raise LaunchError("Mixed-recovery reallocation does not edit task.md.")
    from taskledger.storage.event_identity_history import (
        validate_event_attribution_rows,
    )

    validate_event_attribution_rows(
        journal.get("event_attributions"),
        final_task_ids=final_task_ids,
        aliases={str(action["legacy_task_id"]) for action in actions},
    )
    _validate_reallocation_reference_rows(journal, final_task_ids)


def _read_journal(path: Path) -> dict[str, object] | None:
    if not path.exists():
        return None
    payload = read_journal(
        path, error_prefix="Invalid task-directory migration journal"
    )
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") not in {1, 2, 3}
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
    elif payload["schema_version"] == 2:
        _validate_mixed_journal(payload)
    else:
        _validate_mixed_journal(payload)
        _validate_reallocation_journal(payload)
    return payload


def _write_journal(path: Path, journal: dict[str, object]) -> None:
    write_journal(path, journal)
