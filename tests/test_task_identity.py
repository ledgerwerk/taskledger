from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib

import pytest
from ledgercore import parse_uuid7

from taskledger.errors import LaunchError
from taskledger.services.task_lifecycle import create_task
from taskledger.storage.frontmatter import (
    read_markdown_front_matter,
    write_markdown_front_matter,
)
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.task_identity import (
    LEGACY_UUID7_EPOCH_MS,
    allocate_task_identity,
    deterministic_legacy_task_uuid,
    inspect_task_identity_sources,
    legacy_task_identity_for_ref,
    scan_task_identity_inventory,
)
from taskledger.storage.task_ids import write_task_id_tombstone
from taskledger.storage.task_store import resolve_taskledger_paths


def _init(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    init_canonical_project_state(project, create_sibling_store=True)
    return project


def _migrated_task_37_fixture(tmp_path: Path):
    project = _init(tmp_path)
    created = create_task(
        project, title="Migrated task 37", description="", slug="migrated-37"
    )
    paths = resolve_taskledger_paths(project)
    task_dir = paths.tasks_dir / str(created.task_uuid)
    task_path = task_dir / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(task_path, metadata, body)

    live_uuid = UUID("00dc6acf-ac25-76b7-9c95-3e6e51ff322d")
    task_dir.rename(paths.tasks_dir / str(live_uuid))
    # A physical reservation beyond task 37 causes legacy-gap synthesis to
    # represent earlier missing ordinals in the pre-fix inventory.
    (paths.tasks_dir / "task-0038").mkdir()
    return project, paths, live_uuid


def test_deterministic_legacy_uuid7_is_stable_valid_and_ordered() -> None:
    args = {
        "project_uuid": "d1fb158a-6755-4b26-8fbe-aef47f5a6d3a",
        "ledger_ref": "main",
        "created_at": "2026-06-01T10:00:00+00:00",
    }
    first = deterministic_legacy_task_uuid(legacy_task_id="task-0001", **args)
    same = deterministic_legacy_task_uuid(legacy_task_id="task-0001", **args)
    second = deterministic_legacy_task_uuid(legacy_task_id="task-0002", **args)

    assert first == same
    assert parse_uuid7(first) == first
    assert first.version == 7
    assert first.variant == UUID("00000000-0000-0000-8000-000000000000").variant
    assert first.int >> 80 == LEGACY_UUID7_EPOCH_MS + 1
    assert first < second


def test_deterministic_legacy_uuid7_distinguishes_divergent_creation_times() -> None:
    common = {
        "project_uuid": "d1fb158a-6755-4b26-8fbe-aef47f5a6d3a",
        "ledger_ref": "main",
        "legacy_task_id": "task-0034",
    }
    first = deterministic_legacy_task_uuid(
        created_at="2026-06-01T10:00:00+00:00", **common
    )
    second = deterministic_legacy_task_uuid(
        created_at="2026-06-01T10:00:01+00:00", **common
    )
    assert first != second
    assert first.int >> 80 == second.int >> 80


def test_deterministic_reallocated_uuid7_is_stable_and_uses_supplied_timestamp() -> (
    None
):
    from taskledger.storage.task_identity import deterministic_reallocated_task_uuid

    args = {
        "project_uuid": "d1fb158a-6755-4b26-8fbe-aef47f5a6d3a",
        "ledger_ref": "main",
        "source_legacy_task_id": "task-0001",
        "source_path": "tasks/task-0001",
        "source_fingerprint": "a" * 64,
        "timestamp_ms": 1_800_000_000_000,
    }

    first = deterministic_reallocated_task_uuid(**args)
    same = deterministic_reallocated_task_uuid(**args)
    different = deterministic_reallocated_task_uuid(
        **{**args, "source_fingerprint": "b" * 64}
    )

    assert first == same
    assert first != different
    assert first.version == 7
    assert first.int >> 80 == args["timestamp_ms"]


def test_deterministic_legacy_uuid7_rejects_noncanonical_task_ids() -> None:
    with pytest.raises(LaunchError, match="Non-canonical"):
        deterministic_legacy_task_uuid(
            project_uuid="d1fb158a-6755-4b26-8fbe-aef47f5a6d3a",
            ledger_ref="main",
            legacy_task_id="task-34",
            created_at="2026-06-01T10:00:00+00:00",
        )


def test_identity_inventory_derives_aliases_for_new_tasks(
    tmp_path: Path,
) -> None:
    project = _init(tmp_path)
    create_task(project, title="one", description="", slug="one")
    create_task(project, title="two", description="", slug="two")
    paths = resolve_taskledger_paths(project)

    inventory = scan_task_identity_inventory(paths)

    assert [entry.task_id for entry in inventory.entries] == ["task-0001", "task-0002"]
    assert [entry.state for entry in inventory.entries] == ["live", "live"]
    assert all(UUID(entry.path.name).version == 7 for entry in inventory.entries)
    assert inventory.next_task_id == "task-0003"


def test_migrated_uuid_task_id_prevents_duplicate_legacy_gap(
    tmp_path: Path,
) -> None:
    _project, paths, live_uuid = _migrated_task_37_fixture(tmp_path)

    inventory = scan_task_identity_inventory(paths)
    legacy_timestamp = LEGACY_UUID7_EPOCH_MS + 37
    matching = tuple(
        entry
        for entry in inventory.entries
        if entry.task_uuid.int >> 80 == legacy_timestamp
    )

    assert [(entry.task_uuid, entry.state) for entry in matching] == [
        (live_uuid, "live")
    ]
    assert legacy_task_identity_for_ref(paths, "task-0037").task_uuid == live_uuid


def test_live_migrated_task_and_legacy_tombstone_report_identity_conflict(
    tmp_path: Path,
) -> None:
    _project, paths, live_uuid = _migrated_task_37_fixture(tmp_path)
    write_task_id_tombstone(
        paths,
        "task-0037",
        reason="Conflicting identity fixture.",
        quarantined_path=paths.tasks_dir / "quarantined-task-0037",
    )

    raw_sources = inspect_task_identity_sources(paths)
    matching_sources = tuple(
        source for source in raw_sources if source.legacy_task_id == "task-0037"
    )
    assert {source.source_kind for source in matching_sources} == {
        "uuid_task",
        "tombstone",
    }
    with pytest.raises(LaunchError) as inventory_error:
        scan_task_identity_inventory(paths)
    assert inventory_error.value.code == "TASKLEDGER_TASK_IDENTITY_CONFLICT"

    with pytest.raises(LaunchError) as caught:
        legacy_task_identity_for_ref(paths, "task-0037")

    assert caught.value.code == "TASKLEDGER_TASK_IDENTITY_CONFLICT"
    assert caught.value.details["legacy_task_id"] == "task-0037"
    sources = caught.value.details["sources"]
    assert isinstance(sources, list)
    assert any(
        isinstance(source, dict)
        and source.get("kind") == "uuid_task"
        and source.get("task_uuid") == str(live_uuid)
        for source in sources
    )
    assert any(
        isinstance(source, dict) and source.get("kind") == "tombstone"
        for source in sources
    )


def test_loading_uuid_bundle_ignores_stale_numeric_display_id(tmp_path: Path) -> None:
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.task_store import resolve_task

    project = _init(tmp_path)
    created = create_task(project, title="merged", description="", slug="merged")
    paths = resolve_taskledger_paths(project)
    task_path = paths.tasks_dir / str(created.task_uuid) / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["id"] = "task-0099"
    write_markdown_front_matter(task_path, metadata, body)

    resolved = resolve_task(project, "task-0001")

    assert resolved.id == "task-0001"
    assert resolved.task_uuid == created.task_uuid
    assert task_path.is_file()


def test_uuid_identity_allocation_is_unique_and_inventory_backed(
    tmp_path: Path,
) -> None:
    project = _init(tmp_path)
    paths = resolve_taskledger_paths(project)

    with ThreadPoolExecutor(max_workers=4) as executor:
        allocations = list(
            executor.map(lambda _: allocate_task_identity(paths), range(4))
        )

    assert len({allocation.task_uuid for allocation in allocations}) == 4
    assert len({allocation.path for allocation in allocations}) == 4
    assert all(
        allocation.path.name == str(allocation.task_uuid) for allocation in allocations
    )
    assert all(
        parse_uuid7(allocation.path.name) == allocation.task_uuid
        for allocation in allocations
    )
    inventory = scan_task_identity_inventory(paths)
    assert len(inventory.entries) == 4
    assert len({entry.task_id for entry in inventory.entries}) == 4
    assert all(entry.state == "reserved" for entry in inventory.entries)


def test_legacy_task_directory_allocation_error_has_migration_details(
    tmp_path: Path,
) -> None:
    project = _init(tmp_path)
    paths = resolve_taskledger_paths(project)
    (paths.tasks_dir / "task-0001").mkdir()

    with pytest.raises(LaunchError) as caught:
        allocate_task_identity(paths)

    assert caught.value.code == "TASKLEDGER_TASK_DIRECTORY_MIGRATION_REQUIRED"
    assert caught.value.exit_code == 4
    assert caught.value.details == {
        "source_ledger_ref": None,
        "tasks_dir": str(paths.tasks_dir),
    }
    assert caught.value.remediation == [
        "Run `taskledger migrate status`.",
        "Run `taskledger migrate apply`.",
        "Run `taskledger doctor schema` if migration does not converge.",
    ]


def test_legacy_tombstone_canonicalization_preserves_identity_and_provenance(
    tmp_path: Path,
) -> None:
    from taskledger.storage.task_identity import canonicalize_legacy_tombstones

    project = _init(tmp_path)
    paths = resolve_taskledger_paths(project)
    quarantine = (
        paths.ledger_dir / "_recovery" / "incomplete-task-allocations" / "task-0077"
    )
    quarantine.mkdir(parents=True)
    source = write_task_id_tombstone(
        paths,
        "task-0077",
        reason="Quarantine incomplete allocations found during doctor repair.",
        quarantined_path=quarantine,
        transaction_id="repair-transaction-0077",
    )
    original = tomllib.loads(source.read_text(encoding="utf-8"))
    before = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    expected_uuid = deterministic_legacy_task_uuid(
        project_uuid=str(paths.project_uuid),
        ledger_ref=paths.source_ledger_ref or "project",
        legacy_task_id="task-0077",
        created_at=original["created_at"],
    )
    destination = paths.ledger_dir / "tombstones" / f"{expected_uuid}.toml"

    canonicalize_legacy_tombstones(paths, apply=True)

    assert not source.exists()
    assert destination.is_file()
    canonical = tomllib.loads(destination.read_text(encoding="utf-8"))
    assert canonical["schema_version"] == 2
    assert canonical["object_type"] == "task_identity_tombstone"
    assert canonical["task_uuid"] == str(expected_uuid)
    assert canonical["legacy_task_id"] == "task-0077"
    assert canonical["reason"] == original["reason"]
    assert canonical["created_at"] == original["created_at"]
    assert canonical["quarantined_path"] == original["quarantined_path"]
    assert canonical["transaction_id"] == original["transaction_id"]
    after = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    assert after == before


def test_legacy_tombstone_canonicalization_collision_refuses_without_mutation(
    tmp_path: Path,
) -> None:
    from taskledger.storage.task_identity import (
        canonicalize_legacy_tombstones,
        write_task_identity_tombstone,
    )

    project = _init(tmp_path)
    paths = resolve_taskledger_paths(project)
    quarantine = paths.ledger_dir / "_recovery" / "task-0077"
    quarantine.mkdir(parents=True)
    source = write_task_id_tombstone(
        paths,
        "task-0077",
        reason="Original legacy reservation.",
        quarantined_path=quarantine,
    )
    legacy_document = tomllib.loads(source.read_text(encoding="utf-8"))
    expected_uuid = deterministic_legacy_task_uuid(
        project_uuid=str(paths.project_uuid),
        ledger_ref=paths.source_ledger_ref or "project",
        legacy_task_id="task-0077",
        created_at=legacy_document["created_at"],
    )
    collision = write_task_identity_tombstone(
        paths,
        expected_uuid,
        reason="Conflicting UUID reservation.",
        quarantined_path="_recovery/conflict",
    )
    source_bytes = source.read_bytes()

    for apply in (False, True):
        with pytest.raises(LaunchError):
            canonicalize_legacy_tombstones(paths, apply=apply)

    assert source.read_bytes() == source_bytes
    assert collision.is_file()
