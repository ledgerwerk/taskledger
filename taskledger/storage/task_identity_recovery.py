"""Recovery-only identity claims from completed migration receipts."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING
from uuid import UUID

from taskledger.errors import LaunchError
from taskledger.storage.task_identity import (
    _IdentitySource,
    _parse_legacy_task_id,
    _parse_uuid,
)

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


def include_completed_receipt_claims(
    paths: TaskledgerStoragePaths,
    sources: list[_IdentitySource],
    receipt_claims: Iterable[tuple[UUID, str]],
) -> None:
    sources_by_uuid = {source.task_uuid: source for source in sources}
    source_indexes = {source.task_uuid: index for index, source in enumerate(sources)}
    sources_by_legacy = {
        source.legacy_task_id: source
        for source in sources
        if source.legacy_task_id is not None
    }
    for claimed_uuid, claimed_legacy_id in receipt_claims:
        task_uuid = _parse_uuid(claimed_uuid)
        legacy_task_id, _ = _parse_legacy_task_id(claimed_legacy_id, paths.ledger_dir)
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
                existing_uuid = _IdentitySource(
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
        claimed_source = _IdentitySource(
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
