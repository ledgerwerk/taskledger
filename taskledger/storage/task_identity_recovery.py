"""Recovery-only identity claims from completed migration receipts."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar
from uuid import UUID

from taskledger.errors import LaunchError

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


class _IdentitySourceLike(Protocol):
    @property
    def task_uuid(self) -> UUID: ...

    @property
    def path(self) -> Path: ...

    @property
    def state(self) -> str: ...

    @property
    def source_kind(self) -> str: ...

    @property
    def legacy_task_id(self) -> str | None: ...


T = TypeVar("T", bound=_IdentitySourceLike)


def include_completed_receipt_claims(
    paths: TaskledgerStoragePaths,
    sources: list[T],
    receipt_claims: Iterable[tuple[UUID, str]],
    *,
    source_factory: Callable[..., T],
    parse_uuid: Callable[[UUID | str], UUID],
    parse_legacy_task_id: Callable[[str, Path], tuple[str, int]],
) -> None:
    """Merge validated completed-migration identity claims into the scan.

    Effects:
    in-memory-mutation
    """
    sources_by_uuid = {source.task_uuid: source for source in sources}
    source_indexes = {source.task_uuid: index for index, source in enumerate(sources)}
    sources_by_legacy = {
        source.legacy_task_id: source
        for source in sources
        if source.legacy_task_id is not None
    }
    for claimed_uuid, claimed_legacy_id in receipt_claims:
        task_uuid = parse_uuid(claimed_uuid)
        legacy_task_id, _ = parse_legacy_task_id(claimed_legacy_id, paths.ledger_dir)
        existing_uuid = sources_by_uuid.get(task_uuid)
        existing_legacy = sources_by_legacy.get(legacy_task_id)
        if existing_legacy is not None and existing_legacy.task_uuid != task_uuid:
            raise LaunchError(
                "Completed migration receipt identity claim conflicts with another "
                "physical task identity.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
            )
        if existing_uuid is not None:
            if (
                existing_uuid.legacy_task_id is not None
                and existing_uuid.legacy_task_id != legacy_task_id
            ):
                raise LaunchError(
                    "Completed migration receipt identity claim conflicts with the "
                    "physical UUID source.",
                    code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                )
            if existing_uuid.legacy_task_id is None:
                existing_uuid = source_factory(
                    task_uuid=existing_uuid.task_uuid,
                    path=existing_uuid.path,
                    state=existing_uuid.state,
                    source_kind=existing_uuid.source_kind,
                    legacy_task_id=legacy_task_id,
                )
                sources[source_indexes[task_uuid]] = existing_uuid
                sources_by_uuid[task_uuid] = existing_uuid
                sources_by_legacy[legacy_task_id] = existing_uuid
            continue
        claimed_source = source_factory(
            task_uuid=task_uuid,
            path=paths.ledger_dir / "tombstones" / f"{task_uuid}.toml",
            state="reserved",
            source_kind="tombstone",
            legacy_task_id=legacy_task_id,
        )
        source_indexes[task_uuid] = len(sources)
        sources.append(claimed_source)
        sources_by_uuid[task_uuid] = claimed_source
        sources_by_legacy[legacy_task_id] = claimed_source
