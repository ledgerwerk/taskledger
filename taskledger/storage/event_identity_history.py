from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT
from taskledger.storage.atomic import atomic_create_text
from taskledger.storage.common import is_sha256

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


class _EventHistoryPaths(Protocol):
    @property
    def ledger_dir(self) -> Path: ...


_HISTORY_DIRECTORY = "event-identity-history"
_MIGRATION_JOURNAL = "task-directory-migration-v5-to-v6.json"
_HISTORY_KEYS = {
    "schema_version",
    "object_type",
    "status",
    "transaction_id",
    "plan_id",
    "completed_at",
    "prior_receipt_sha256",
    "mappings",
}
_MAPPING_KEYS = {
    "event_id",
    "task_uuid",
    "task_id_at_recovery",
    "source_legacy_task_id",
    "basis",
}
_REVIEWED_MAPPING_KEYS = _MAPPING_KEYS | {
    "source_path",
    "source_fingerprint",
    "event_map_sha256",
    "event_map_schema_version",
}
_EVENT_ATTRIBUTION_KEYS = {
    "event_id",
    "event_ts",
    "stored_task_id",
    "stored_task_uuid",
    "resolved_task_uuid",
    "resolved_task_id",
    "source_legacy_task_id",
    "basis",
}
_REVIEWED_ATTRIBUTION_KEYS = _EVENT_ATTRIBUTION_KEYS | {
    "source_path",
    "source_fingerprint",
    "event_map_sha256",
    "event_map_schema_version",
}
_EVENT_BASES = {
    "explicit_uuid",
    "before_candidate_creation",
    "reviewed_candidate_boundary",
    "operator_reviewed_mapping",
    "candidate_generation_interval",
}


def _history_error(message: str, *, event_id: str | None = None) -> LaunchError:
    details = {"event_id": event_id} if event_id is not None else {}
    return LaunchError(
        message,
        code="TASKLEDGER_EVENT_IDENTITY_HISTORY_INVALID",
        details=details,
    )


def _is_uuid7(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = UUID(value)
    except ValueError:
        return False
    return str(parsed) == value and parsed.version == 7


def _is_task_id(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parts = TASK_ID_FORMAT.parse_parts(value)
    except ValueError:
        return False
    return parts.number > 0 and TASK_ID_FORMAT.format(parts.number) == value


def _is_aware_timestamp(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _is_source_path(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("tasks/") or "\\" in value:
        return False
    path = PurePosixPath(value)
    return (
        not path.is_absolute()
        and path.as_posix() == value
        and all(part not in {"", ".", ".."} for part in path.parts)
    )


def validate_event_attribution_rows(
    rows: object,
    *,
    final_task_ids: dict[str, str],
    aliases: set[str],
) -> None:
    """Validate event attribution rows against final task identities.

    Effects:
    pure
    """
    if not isinstance(rows, list):
        raise _history_error("Mixed-recovery event attributions are invalid.")
    seen_event_ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise _history_error("Mixed-recovery event attribution is invalid.")
        event_id = row.get("event_id")
        event_ts = row.get("event_ts")
        stored_task_id = row.get("stored_task_id")
        stored_task_uuid = row.get("stored_task_uuid")
        resolved_task_uuid = row.get("resolved_task_uuid")
        resolved_task_id = row.get("resolved_task_id")
        source_legacy_task_id = row.get("source_legacy_task_id")
        basis = row.get("basis")
        if (
            not isinstance(event_id, str)
            or not event_id.strip()
            or event_id in seen_event_ids
            or not _is_aware_timestamp(event_ts)
            or not isinstance(stored_task_id, str)
            or not isinstance(source_legacy_task_id, str)
            or source_legacy_task_id not in aliases
            or stored_task_id != source_legacy_task_id
            or (stored_task_uuid is not None and not _is_uuid7(stored_task_uuid))
            or not _is_uuid7(resolved_task_uuid)
            or not isinstance(resolved_task_id, str)
            or final_task_ids.get(str(resolved_task_uuid)) != resolved_task_id
            or not isinstance(basis, str)
            or basis not in _EVENT_BASES
            or (basis == "explicit_uuid" and stored_task_uuid != resolved_task_uuid)
            or (basis != "explicit_uuid" and stored_task_uuid is not None)
            or (
                basis == "operator_reviewed_mapping"
                and (
                    set(row) != _REVIEWED_ATTRIBUTION_KEYS
                    or not _is_source_path(row.get("source_path"))
                    or not is_sha256(row.get("source_fingerprint"))
                    or not is_sha256(row.get("event_map_sha256"))
                    or row.get("event_map_schema_version") not in {1, 2}
                    or isinstance(row.get("event_map_schema_version"), bool)
                )
            )
            or (
                basis != "operator_reviewed_mapping"
                and set(row) != _EVENT_ATTRIBUTION_KEYS
            )
        ):
            raise _history_error(
                "Mixed-recovery event attribution is invalid.",
                event_id=event_id if isinstance(event_id, str) else None,
            )
        if not _is_task_id(source_legacy_task_id):
            raise _history_error(
                "Mixed-recovery event attribution has an invalid source task ID.",
                event_id=event_id,
            )
        seen_event_ids.add(event_id)


def _validate_history_mapping(
    mapping: object, *, schema_version: int
) -> dict[str, object]:
    if not isinstance(mapping, dict):
        raise _history_error("Event identity history mapping is invalid.")
    basis = mapping.get("basis")
    expected_keys = (
        _REVIEWED_MAPPING_KEYS
        if basis == "operator_reviewed_mapping"
        else _MAPPING_KEYS
    )
    if set(mapping) != expected_keys:
        raise _history_error("Event identity history mapping is invalid.")
    event_id = mapping.get("event_id")
    task_uuid = mapping.get("task_uuid")
    task_id = mapping.get("task_id_at_recovery")
    source_legacy_task_id = mapping.get("source_legacy_task_id")
    if (
        not isinstance(event_id, str)
        or not event_id.strip()
        or not _is_uuid7(task_uuid)
        or not _is_task_id(task_id)
        or not _is_task_id(source_legacy_task_id)
        or not isinstance(basis, str)
        or basis not in _EVENT_BASES
        or (basis == "operator_reviewed_mapping" and schema_version != 2)
    ):
        raise _history_error(
            "Event identity history mapping is invalid.",
            event_id=event_id if isinstance(event_id, str) else None,
        )
    result: dict[str, object] = {
        "event_id": event_id,
        "task_uuid": str(task_uuid),
        "task_id_at_recovery": str(task_id),
        "source_legacy_task_id": str(source_legacy_task_id),
        "basis": str(basis),
    }
    if basis == "operator_reviewed_mapping":
        source_path = mapping.get("source_path")
        source_fingerprint = mapping.get("source_fingerprint")
        event_map_sha256 = mapping.get("event_map_sha256")
        event_map_schema_version = mapping.get("event_map_schema_version")
        if (
            not _is_source_path(source_path)
            or not is_sha256(source_fingerprint)
            or not is_sha256(event_map_sha256)
            or not isinstance(event_map_schema_version, int)
            or isinstance(event_map_schema_version, bool)
            or event_map_schema_version not in {1, 2}
        ):
            raise _history_error(
                "Reviewed event identity history provenance is invalid.",
                event_id=event_id,
            )
        result.update(
            {
                "source_path": source_path,
                "source_fingerprint": source_fingerprint,
                "event_map_sha256": event_map_sha256,
                "event_map_schema_version": event_map_schema_version,
            }
        )
    return result


def _validate_history_payload(
    payload: object, *, transaction_id: str
) -> dict[str, object]:
    if not isinstance(payload, dict) or set(payload) != _HISTORY_KEYS:
        raise _history_error("Event identity history record is invalid.")
    schema_version = payload.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version not in {1, 2}
        or payload.get("object_type") != "task_event_identity_attribution"
        or payload.get("status") != "complete"
        or payload.get("transaction_id") != transaction_id
        or not _is_uuid7(transaction_id)
        or not is_sha256(payload.get("plan_id"))
        or not is_sha256(payload.get("prior_receipt_sha256"))
        or not _is_aware_timestamp(payload.get("completed_at"))
        or not isinstance(payload.get("mappings"), list)
    ):
        raise _history_error("Event identity history metadata is invalid.")
    mappings: list[dict[str, object]] = []
    seen_event_ids: set[str] = set()
    for item in payload["mappings"]:
        mapping = _validate_history_mapping(item, schema_version=schema_version)
        event_id = str(mapping["event_id"])
        if event_id in seen_event_ids:
            raise _history_error(
                "Event identity history contains a duplicate event ID.",
                event_id=event_id,
            )
        seen_event_ids.add(event_id)
        mappings.append(mapping)
    has_reviewed_mapping = any(
        item["basis"] == "operator_reviewed_mapping" for item in mappings
    )
    if (schema_version == 2) != has_reviewed_mapping:
        raise _history_error(
            "Event identity history schema version does not match its mappings."
        )
    return {**payload, "mappings": mappings}


def event_attribution_history_path(
    paths: _EventHistoryPaths, transaction_id: str
) -> Path:
    """Return the durable history path for a recovery transaction.

    Effects:
    pure
    """
    return (
        paths.ledger_dir / "_recovery" / _HISTORY_DIRECTORY / f"{transaction_id}.json"
    )


def _history_payload(journal: dict[str, object]) -> dict[str, object] | None:
    rows = journal.get("event_attributions")
    if not isinstance(rows, list):
        raise _history_error("Mixed-recovery event attributions are invalid.")
    if not rows:
        return None
    prior_receipt = journal.get("prior_receipt")
    if not isinstance(prior_receipt, dict):
        raise _history_error("Mixed-recovery predecessor receipt metadata is invalid.")
    transaction_id = journal.get("transaction_id")
    plan_id = journal.get("plan_id")
    completed_at = journal.get("completed_at")
    receipt_sha256 = prior_receipt.get("sha256")
    if (
        not isinstance(transaction_id, str)
        or not isinstance(plan_id, str)
        or not isinstance(completed_at, str)
        or not isinstance(receipt_sha256, str)
    ):
        raise _history_error("Mixed-recovery event history metadata is incomplete.")
    mappings: list[dict[str, object]] = []
    has_reviewed_mapping = False
    for row in rows:
        if not isinstance(row, dict):
            raise _history_error("Mixed-recovery event attribution is invalid.")
        mapping: dict[str, object] = {
            "event_id": row.get("event_id"),
            "task_uuid": row.get("resolved_task_uuid"),
            "task_id_at_recovery": row.get("resolved_task_id"),
            "source_legacy_task_id": row.get("source_legacy_task_id"),
            "basis": row.get("basis"),
        }
        if row.get("basis") == "operator_reviewed_mapping":
            has_reviewed_mapping = True
            mapping.update(
                {
                    "source_path": row.get("source_path"),
                    "source_fingerprint": row.get("source_fingerprint"),
                    "event_map_sha256": row.get("event_map_sha256"),
                    "event_map_schema_version": row.get("event_map_schema_version"),
                }
            )
        mappings.append(mapping)
    payload = {
        "schema_version": 2 if has_reviewed_mapping else 1,
        "object_type": "task_event_identity_attribution",
        "status": "complete",
        "transaction_id": transaction_id,
        "plan_id": plan_id,
        "completed_at": completed_at,
        "prior_receipt_sha256": receipt_sha256,
        "mappings": mappings,
    }
    return _validate_history_payload(payload, transaction_id=transaction_id)


def _encode_history(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _safe_history_directory(paths: _EventHistoryPaths, *, create: bool) -> Path:
    recovery_root = paths.ledger_dir / "_recovery"
    history_directory = recovery_root / _HISTORY_DIRECTORY
    for directory in (recovery_root, history_directory):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise _history_error(
                f"Unsafe event identity history directory: {directory}."
            )
    if create:
        history_directory.mkdir(parents=True, exist_ok=True)
    return history_directory


def persist_event_attribution_history(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> Path | None:
    """Persist and verify a completed transaction's event attribution history.

    Effects:
    filesystem-read
    filesystem-write
    """
    payload = _history_payload(journal)
    if payload is None:
        return None
    transaction_id = str(payload["transaction_id"])
    target = event_attribution_history_path(paths, transaction_id)
    _safe_history_directory(paths, create=True)
    expected = _encode_history(payload)
    if target.is_symlink():
        raise _history_error(f"Event identity history is a symlink: {target}.")
    if target.exists():
        if not target.is_file() or target.read_bytes() != expected:
            raise _history_error(f"Event identity history conflicts: {target}.")
    else:
        atomic_create_text(target, expected.decode("utf-8"))
    if target.read_bytes() != expected:
        raise _history_error(f"Event identity history verification failed: {target}.")
    return target


def remove_event_attribution_history(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    """Remove verified event history as part of transaction rollback.

    Effects:
    filesystem-read
    filesystem-write
    """
    rows = journal.get("event_attributions")
    if not isinstance(rows, list) or not rows:
        return
    transaction_id = journal.get("transaction_id")
    if not isinstance(transaction_id, str):
        raise _history_error("Mixed-recovery transaction ID is invalid.")
    target = event_attribution_history_path(paths, transaction_id)
    _safe_history_directory(paths, create=False)
    if not target.exists() and not target.is_symlink():
        return
    payload = _history_payload(journal)
    if payload is None:
        raise _history_error("Event identity history has no completed payload.")
    if target.is_symlink() or not target.is_file():
        raise _history_error(f"Unsafe event identity history file: {target}.")
    if target.read_bytes() != _encode_history(payload):
        raise _history_error(
            f"Event identity history changed during rollback: {target}."
        )
    target.unlink()
    if target.exists() or target.is_symlink():
        raise _history_error(f"Event identity history rollback failed: {target}.")


def validate_completed_event_attribution_history(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    """Verify that persisted history matches a completed journal.

    Effects:
    filesystem-read
    """
    payload = _history_payload(journal)
    if payload is None:
        return
    target = event_attribution_history_path(paths, str(payload["transaction_id"]))
    _safe_history_directory(paths, create=False)
    if target.is_symlink() or not target.is_file():
        raise _history_error(f"Completed event identity history is missing: {target}.")
    if target.read_bytes() != _encode_history(payload):
        raise _history_error(f"Completed event identity history differs: {target}.")


def _transaction_status(paths: _EventHistoryPaths, transaction_id: str) -> str:
    from taskledger.storage.task_directory_journal import _read_journal

    archive = (
        paths.ledger_dir
        / "_recovery"
        / "mixed-layout-journals"
        / f"{transaction_id}.json"
    )
    if archive.is_symlink():
        raise _history_error(f"Recovery journal archive is a symlink: {archive}.")
    if archive.exists():
        archived = _read_journal(archive)
        if archived is None or archived.get("transaction_id") != transaction_id:
            raise _history_error(f"Recovery journal archive is invalid: {archive}.")
        status = archived.get("status")
        if isinstance(status, str):
            return status
        raise _history_error(f"Recovery journal archive has no status: {archive}.")

    active = paths.ledger_dir / _MIGRATION_JOURNAL
    if active.is_symlink():
        raise _history_error(f"Migration journal is a symlink: {active}.")
    if active.exists():
        try:
            raw = json.loads(active.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise _history_error(f"Migration journal is invalid: {active}.") from exc
        if isinstance(raw, dict) and raw.get("transaction_id") == transaction_id:
            journal = _read_journal(active)
            if journal is None or journal.get("transaction_id") != transaction_id:
                raise _history_error(f"Migration journal is invalid: {active}.")
            status = journal.get("status")
            if isinstance(status, str):
                return status
            raise _history_error(f"Migration journal has no status: {active}.")
    return "replaced"


def load_event_identity_attributions(
    paths: _EventHistoryPaths,
) -> dict[str, dict[str, object]]:
    """Load validated event attributions from completed recovery histories.

    Effects:
    filesystem-read
    """
    directory = _safe_history_directory(paths, create=False)
    if not directory.exists():
        return {}
    attributions: dict[str, dict[str, object]] = {}
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            raise _history_error(f"Unsafe event identity history file: {path}.")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise _history_error(
                f"Event identity history is unreadable: {path}."
            ) from exc
        transaction_id = path.stem
        validated = _validate_history_payload(payload, transaction_id=transaction_id)
        if _transaction_status(paths, transaction_id) in {
            "prepared",
            "rollback_in_progress",
            "rollback_incomplete",
            "rolled_back",
        }:
            continue
        mappings = validated["mappings"]
        assert isinstance(mappings, list)
        for mapping in mappings:
            assert isinstance(mapping, dict)
            event_id = str(mapping["event_id"])
            existing = attributions.get(event_id)
            if existing is not None and existing["task_uuid"] != mapping["task_uuid"]:
                raise _history_error(
                    "Conflicting event identity history mappings were found.",
                    event_id=event_id,
                )
            attributions[event_id] = mapping
    return attributions
