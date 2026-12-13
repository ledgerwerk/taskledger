"""Identity claims read from completed task-directory migration receipts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT, parse_uuid7
from taskledger.storage.task_directory_journal import _journal_list


def _validate_completed_receipt_header(journal: dict[str, object]) -> None:
    if (
        journal.get("schema_version") != 1
        or journal.get("object_type") != "task_directory_migration"
        or journal.get("from_layout") != 5
        or journal.get("to_layout") != 6
        or journal.get("status") != "complete"
    ):
        raise LaunchError(
            "Completed-receipt provenance requires a complete schema-1 "
            "v5-to-v6 receipt."
        )


@dataclass(frozen=True, slots=True)
class CompletedMigrationIdentityClaim:
    """Auditable identity claim recovered from a completed migration.

    Effects:
    pure
    """

    claim_kind: Literal["task", "tombstone", "reservation"]
    legacy_task_id: str
    task_uuid: str
    receipt_path: str

    def to_dict(self) -> dict[str, str]:
        """Serialize the provenance claim with stable field names.

        Effects:
        pure
        """
        return {
            "claim_kind": self.claim_kind,
            "legacy_task_id": self.legacy_task_id,
            "task_uuid": self.task_uuid,
            "receipt_path": self.receipt_path,
        }


def completed_migration_identity_claims(
    journal: dict[str, object],
) -> tuple[CompletedMigrationIdentityClaim, ...]:
    """Normalize claims from a completed receipt after provenance validation.

    Effects:
    pure
    """
    _validate_completed_receipt_header(journal)
    claims: list[CompletedMigrationIdentityClaim] = []
    seen_legacy_ids: set[str] = set()
    seen_task_uuids: set[str] = set()
    collections: tuple[tuple[str, Literal["task", "tombstone", "reservation"]], ...] = (
        ("task_renames", "task"),
        ("tombstone_renames", "tombstone"),
        ("reservation_creates", "reservation"),
    )
    for collection, claim_kind in collections:
        for item in _journal_list(journal, collection):
            legacy_task_id = item.get("legacy_task_id")
            task_uuid = item.get("task_uuid")
            receipt_path = item.get("new")
            if (
                not isinstance(legacy_task_id, str)
                or not isinstance(task_uuid, str)
                or not isinstance(receipt_path, str)
            ):
                raise LaunchError(
                    "Completed migration receipt has an invalid identity claim.",
                    code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                )
            try:
                TASK_ID_FORMAT.parse_parts(legacy_task_id)
                parsed_uuid = parse_uuid7(task_uuid)
            except ValueError as exc:
                raise LaunchError(
                    "Completed migration receipt has an invalid identity claim.",
                    code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                ) from exc
            expected_path = (
                f"tasks/{task_uuid}"
                if claim_kind == "task"
                else f"tombstones/{task_uuid}.toml"
            )
            if (
                parsed_uuid is None
                or str(parsed_uuid) != task_uuid
                or receipt_path != expected_path
                or legacy_task_id in seen_legacy_ids
                or task_uuid in seen_task_uuids
            ):
                raise LaunchError(
                    "Completed migration receipt has duplicate or inconsistent "
                    "identity claims.",
                    code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                )
            seen_legacy_ids.add(legacy_task_id)
            seen_task_uuids.add(task_uuid)
            claims.append(
                CompletedMigrationIdentityClaim(
                    claim_kind=claim_kind,
                    legacy_task_id=legacy_task_id,
                    task_uuid=task_uuid,
                    receipt_path=receipt_path,
                )
            )
    return tuple(
        sorted(
            claims,
            key=lambda claim: (
                TASK_ID_FORMAT.parse_parts(claim.legacy_task_id).number,
                claim.task_uuid,
            ),
        )
    )
