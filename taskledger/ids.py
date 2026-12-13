from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from ledgercore.ids import LedgerIdFormat, slugify_ref
from ledgercore.uuids import parse_uuid7 as _parse_uuid7
from ledgercore.uuids import uuid7 as _uuid7

TASK_ID_FORMAT = LedgerIdFormat(prefix="task", separator="-", width=4)


def parse_uuid7(value: str | UUID) -> UUID:
    """Parse a UUIDv7 value and reject other UUID versions.

    Effects:
    pure
    """
    return _parse_uuid7(value)


def uuid7() -> UUID:
    """Generate a UUIDv7 identifier.

    Effects:
    system-time
    system-random
    """
    return _uuid7()


def next_project_id(prefix: str, existing_ids: list[str]) -> str:
    """Allocate the next fixed-width numeric identifier for a prefix.

    Effects:
    pure
    """
    return LedgerIdFormat(prefix=prefix, separator="-", width=4).next(existing_ids)


def slugify_project_ref(value: str, *, empty: str = "item") -> str:
    """Normalize a project reference into a filesystem-safe slug.

    Effects:
    pure
    """
    return slugify_ref(value, empty=empty)


def unique_slug(value: str, existing: Iterable[str], *, empty: str) -> str:
    """Choose a unique slug by appending the first unused numeric suffix.

    Effects:
    pure
    """
    base = slugify_project_ref(value, empty=empty)
    taken = set(existing)
    if base not in taken:
        return base
    suffix = 2
    while f"{base}-{suffix}" in taken:
        suffix += 1
    return f"{base}-{suffix}"


def normalize_numeric_ref(ref: str, prefix: str) -> str:
    """Normalize a valid numeric reference while preserving other inputs.

    Effects:
    pure
    """
    fmt = LedgerIdFormat(prefix=prefix, separator="-", width=4)
    try:
        parts = fmt.parse_parts(ref)
    except ValueError:
        return ref
    return fmt.format(parts.number)


def numeric_id_sort_key(value: str, *, prefix: str) -> tuple[int, str]:
    """Sort numeric references by parsed number, with invalid refs last.

    Effects:
    pure
    """
    fmt = LedgerIdFormat(prefix=prefix, separator="-", width=4)
    try:
        return (fmt.parse_parts(value).number, value)
    except ValueError:
        return (10**9, value)
