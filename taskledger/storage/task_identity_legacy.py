"""Deterministic identities for legacy task allocations."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from uuid import UUID

from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT, parse_uuid7

LEGACY_UUID7_EPOCH_MS = 946_684_800_000  # 2000-01-01T00:00:00Z
_UUID7_RANDOM_BITS = 74


def deterministic_legacy_task_uuid(
    *,
    project_uuid: str,
    ledger_ref: str,
    legacy_task_id: str,
    created_at: str,
) -> UUID:
    """Build an order-preserving UUIDv7 for a legacy numeric allocation.

    This deterministic packing is migration-only. The synthetic timestamp keeps
    legacy task numbers ordered before normal UUIDv7 allocations; stable hash
    entropy distinguishes divergent tasks that reused the same legacy number.

    Effects:
    pure
    """
    try:
        project = str(UUID(project_uuid))
        parsed_id = TASK_ID_FORMAT.parse_parts(legacy_task_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise LaunchError(
            "Invalid project UUID or legacy task ID for migration."
        ) from exc
    if TASK_ID_FORMAT.format(parsed_id.number) != legacy_task_id:
        raise LaunchError(f"Non-canonical legacy task ID {legacy_task_id!r}.")
    if parsed_id.number < 1:
        raise LaunchError("Legacy task numbers must be positive.")
    if not ledger_ref.strip() or not created_at.strip():
        raise LaunchError(
            "Legacy task UUID migration requires ledger_ref and created_at."
        )

    timestamp_ms = LEGACY_UUID7_EPOCH_MS + parsed_id.number
    if timestamp_ms >= 1 << 48:
        raise LaunchError("Legacy task number exceeds UUIDv7 timestamp capacity.")
    seed = f"{project}\0{ledger_ref}\0{legacy_task_id}\0{created_at}".encode()
    entropy = int.from_bytes(hashlib.sha256(seed).digest(), "big") & (
        (1 << _UUID7_RANDOM_BITS) - 1
    )
    rand_a = entropy >> 62
    rand_b = entropy & ((1 << 62) - 1)
    value = (timestamp_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return parse_uuid7(UUID(int=value))


def deterministic_reallocated_task_uuid(
    *,
    project_uuid: str,
    ledger_ref: str,
    source_legacy_task_id: str,
    source_path: str,
    source_fingerprint: str,
    timestamp_ms: int,
) -> UUID:
    """Build a deterministic UUIDv7 after the existing identity inventory.

    Effects:
    pure
    """
    try:
        project = str(UUID(project_uuid))
        parts = TASK_ID_FORMAT.parse_parts(source_legacy_task_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise LaunchError(
            "Invalid project UUID or source legacy task ID for reallocation."
        ) from exc
    if TASK_ID_FORMAT.format(parts.number) != source_legacy_task_id:
        raise LaunchError(f"Non-canonical legacy task ID {source_legacy_task_id!r}.")
    if parts.number < 1:
        raise LaunchError("Legacy task numbers must be positive.")
    if not ledger_ref.strip() or not source_path.strip():
        raise LaunchError("Task UUID reallocation requires ledger and source identity.")
    if len(source_fingerprint) != 64 or any(
        character not in "0123456789abcdef" for character in source_fingerprint
    ):
        raise LaunchError(
            "Task UUID reallocation requires a SHA-256 source fingerprint."
        )
    if isinstance(timestamp_ms, bool) or not 0 <= timestamp_ms < 1 << 48:
        raise LaunchError("Task UUID reallocation timestamp exceeds UUIDv7 capacity.")
    seed = (
        f"{project}\0{ledger_ref}\0{source_legacy_task_id}\0"
        f"{source_path}\0{source_fingerprint}"
    ).encode()
    entropy = int.from_bytes(hashlib.sha256(seed).digest(), "big") & (
        (1 << _UUID7_RANDOM_BITS) - 1
    )
    rand_a = entropy >> 62
    rand_b = entropy & ((1 << 62) - 1)
    value = (timestamp_ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return parse_uuid7(UUID(int=value))


def missing_legacy_task_ids(existing_ids: Iterable[str]) -> tuple[str, ...]:
    """Return unrepresented numeric slots below the highest legacy allocation.

    Effects:
    pure
    """
    existing_numbers: set[int] = set()
    for task_id in existing_ids:
        try:
            parts = TASK_ID_FORMAT.parse_parts(task_id)
        except ValueError as exc:
            raise LaunchError(f"Invalid legacy task ID {task_id!r}.") from exc
        if parts.number < 1:
            raise LaunchError("Legacy task numbers must be positive.")
        if TASK_ID_FORMAT.format(parts.number) != task_id:
            raise LaunchError(f"Non-canonical legacy task ID {task_id!r}.")
        existing_numbers.add(parts.number)
    if not existing_numbers:
        return ()
    highest_number = max(existing_numbers)
    missing_count = highest_number - len(existing_numbers)
    if missing_count > 10_000:
        raise LaunchError(
            "Legacy task identity inventory has more than 10,000 "
            "unrecorded numeric slots; "
            "repair the allocation history before migration."
        )
    return tuple(
        TASK_ID_FORMAT.format(number)
        for number in range(1, max(existing_numbers) + 1)
        if number not in existing_numbers
    )
