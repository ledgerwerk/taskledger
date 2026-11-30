from __future__ import annotations

from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib

import pytest

from taskledger.domain.actor import ActorRef
from taskledger.domain.lock import TaskLock
from taskledger.domain.models import DependencyRequirement, TaskRecord
from taskledger.errors import LaunchError
from taskledger.services.task_lifecycle import create_task
from taskledger.storage.frontmatter import write_markdown_front_matter
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.locks import write_lock
from taskledger.storage.meta import StorageMeta, read_storage_meta, write_storage_meta
from taskledger.storage.migrations import apply_layout_migrations
from taskledger.storage.project_context import load_project_context
from taskledger.storage.task_identity import (
    deterministic_legacy_task_uuid,
    scan_task_identity_inventory,
)
from taskledger.storage.task_store import (
    TaskledgerStoragePaths,
    resolve_taskledger_paths,
    taskledger_paths_for_ledger_ref,
)

PROJECT_UUID = "d1fb158a-6755-4b26-8fbe-aef47f5a6d3a"


def _legacy_project(root: Path) -> tuple[Path, TaskledgerStoragePaths]:
    root.mkdir(parents=True, exist_ok=True)
    init_canonical_project_state(
        root,
        project_uuid=PROJECT_UUID,
        external_root=f"../{root.parent.name}-{root.name}-ledger",
    )
    paths = resolve_taskledger_paths(root)
    write_storage_meta(root, StorageMeta(storage_layout_version=5))
    return root, paths


def _add_task(paths: TaskledgerStoragePaths, task_id: str, created_at: str) -> bytes:
    task = TaskRecord(
        id=task_id,
        slug=f"slug-{task_id}",
        title=f"Title {task_id}",
        body=f"Body {task_id}",
        status_stage="draft",
        created_at=created_at,
    )
    metadata = task.to_dict()
    body = metadata.pop("body", "")
    assert isinstance(body, str)
    task_dir = paths.tasks_dir / task_id
    task_dir.mkdir(parents=True)
    task_path = task_dir / "task.md"
    write_markdown_front_matter(task_path, metadata, body)
    sidecar = task_dir / "plans" / "legacy.md"
    sidecar.parent.mkdir()
    sidecar.write_text("preserved sidecar\n", encoding="utf-8")
    return task_path.read_bytes()


def _migrate(root: Path) -> list[str]:
    return apply_layout_migrations(root, 5, dry_run=False)


def _storage_version(root: Path) -> int:
    metadata = read_storage_meta(root)
    assert metadata is not None
    return metadata.storage_layout_version


def test_layout5_migration_renames_bundles_and_preserves_order_and_contents(
    tmp_path: Path,
) -> None:
    root, paths = _legacy_project(tmp_path / "project")
    created_at_1 = "2024-01-01T10:00:00+00:00"
    created_at_2 = "2024-02-01T10:00:00+00:00"
    first_bytes = _add_task(paths, "task-0002", created_at_1)
    second_bytes = _add_task(paths, "task-0007", created_at_2)

    assert _migrate(root) == ["uuidv7-task-directories"]

    inventory = scan_task_identity_inventory(resolve_taskledger_paths(root))
    assert [entry.task_id for entry in inventory.entries] == [
        f"task-{number:04d}" for number in range(1, 8)
    ]
    expected_first = deterministic_legacy_task_uuid(
        project_uuid=PROJECT_UUID,
        ledger_ref="main",
        legacy_task_id="task-0002",
        created_at=created_at_1,
    )
    expected_second = deterministic_legacy_task_uuid(
        project_uuid=PROJECT_UUID,
        ledger_ref="main",
        legacy_task_id="task-0007",
        created_at=created_at_2,
    )
    first_identity = inventory.by_uuid[expected_first]
    second_identity = inventory.by_uuid[expected_second]
    assert first_identity.task_id == "task-0002"
    assert second_identity.task_id == "task-0007"
    assert (first_identity.path / "task.md").read_bytes() == first_bytes
    assert (second_identity.path / "task.md").read_bytes() == second_bytes
    assert (first_identity.path / "plans" / "legacy.md").read_text() == (
        "preserved sidecar\n"
    )
    assert all(entry.path.stem == str(entry.task_uuid) for entry in inventory.entries)
    assert not (paths.tasks_dir / "task-0002").exists()
    assert not (paths.tasks_dir / "task-0007").exists()
    assert _storage_version(root) == 6


def test_layout5_migration_converts_tombstones_and_incomplete_allocations(
    tmp_path: Path,
) -> None:
    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2024-01-01T10:00:00+00:00")
    incomplete_dir = paths.tasks_dir / "task-0003"
    incomplete_dir.mkdir()
    (incomplete_dir / "allocation.marker").write_text("reserved", encoding="utf-8")
    tombstones_dir = paths.ledger_dir / "tombstones"
    tombstones_dir.mkdir(exist_ok=True)
    (tombstones_dir / "task-0002.toml").write_text(
        'schema_version = 1\nobject_type = "task_id_tombstone"\n'
        'id = "task-0002"\nreason = "deleted"\n'
        'created_at = "2024-01-02T10:00:00+00:00"\n',
        encoding="utf-8",
    )

    _migrate(root)

    inventory = scan_task_identity_inventory(resolve_taskledger_paths(root))
    assert [entry.task_id for entry in inventory.entries] == [
        "task-0001",
        "task-0002",
        "task-0003",
    ]
    assert [entry.state for entry in inventory.entries] == [
        "live",
        "tombstone",
        "incomplete",
    ]
    tombstone_path = (
        paths.ledger_dir / "tombstones" / f"{inventory.entries[1].task_uuid}.toml"
    )
    tombstone = tombstone_path.read_text(encoding="utf-8")
    assert "schema_version = 2" in tombstone
    assert f'task_uuid = "{inventory.entries[1].task_uuid}"' in tombstone
    assert 'legacy_task_id = "task-0002"' in tombstone
    assert (inventory.entries[2].path / "allocation.marker").read_text() == "reserved"
    assert not (paths.tasks_dir / "task-0003").exists()
    assert not (tombstones_dir / "task-0002.toml").exists()


def test_layout5_mapping_is_deterministic_across_copies_and_diverges_safely(
    tmp_path: Path,
) -> None:
    first_root, first_paths = _legacy_project(tmp_path / "branch-a" / "project")
    second_root, second_paths = _legacy_project(tmp_path / "branch-b" / "project")
    common_time = "2024-03-01T10:00:00+00:00"
    divergent_time = "2024-03-03T10:00:00+00:00"
    _add_task(first_paths, "task-0001", common_time)
    _add_task(second_paths, "task-0001", common_time)
    _add_task(first_paths, "task-0002", "2024-03-02T10:00:00+00:00")
    _add_task(second_paths, "task-0002", divergent_time)

    _migrate(first_root)
    _migrate(second_root)

    first_inventory = scan_task_identity_inventory(resolve_taskledger_paths(first_root))
    second_inventory = scan_task_identity_inventory(
        resolve_taskledger_paths(second_root)
    )
    assert first_inventory.entries[0].task_uuid == second_inventory.entries[0].task_uuid
    assert first_inventory.entries[1].task_uuid != second_inventory.entries[1].task_uuid
    assert first_inventory.entries[0].task_uuid != first_inventory.entries[1].task_uuid


def test_layout5_migration_rolls_back_renames_when_index_rebuild_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2024-03-31T10:00:00+00:00")
    _add_task(paths, "task-0002", "2024-04-01T10:00:00+00:00")
    child_path = paths.tasks_dir / "task-0002" / "task.md"
    metadata, body = read_markdown_front_matter(child_path)
    metadata["parent_task_id"] = "task-0001"
    write_markdown_front_matter(child_path, metadata, body)
    original = child_path.read_bytes()

    def fail_rebuild(_paths: TaskledgerStoragePaths) -> None:
        raise RuntimeError("injected rebuild failure")

    monkeypatch.setattr(
        "taskledger.storage.task_directory_migration._mark_and_rebuild_indexes",
        fail_rebuild,
    )
    with pytest.raises(LaunchError, match="migration failed"):
        _migrate(root)

    assert child_path.read_bytes() == original
    assert sorted(path.name for path in paths.tasks_dir.iterdir()) == [
        "task-0001",
        "task-0002",
    ]
    assert not list((paths.ledger_dir / "tombstones").glob("*.toml"))
    assert _storage_version(root) == 5
    journal = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert '"status": "rolled_back"' in journal.read_text(encoding="utf-8")


def test_read_only_access_does_not_migrate_but_mutation_does(tmp_path: Path) -> None:
    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0004", "2024-05-01T10:00:00+00:00")

    from taskledger.storage.task_store import list_tasks_from_paths

    assert [task.id for task in list_tasks_from_paths(paths)] == ["task-0004"]
    assert (paths.tasks_dir / "task-0004").is_dir()
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()

    create_task(root, title="new", description="", slug="new")

    assert not (paths.tasks_dir / "task-0004").exists()
    assert _storage_version(root) == 6
    inventory = scan_task_identity_inventory(resolve_taskledger_paths(root))
    assert [entry.task_id for entry in inventory.entries] == [
        f"task-{number:04d}" for number in range(1, 6)
    ]


def test_layout5_migration_refuses_mixed_layout_and_existing_locks(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, paths = _legacy_project(tmp_path / "mixed")
    _add_task(paths, "task-0001", "2024-06-01T10:00:00+00:00")
    (paths.tasks_dir / "0190a5e0-0000-7000-8000-000000000001").mkdir()

    mixed_plan = plan_mixed_layout_recovery(paths)
    assert mixed_plan.apply_safe is False
    assert (
        mixed_plan.blockers[0]["code"]
        == "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
    )
    with pytest.raises(LaunchError, match="Mixed numeric and UUID"):
        _migrate(root)

    lock_root = tmp_path / "locked"
    locked_root, locked_paths = _legacy_project(lock_root)
    _add_task(locked_paths, "task-0001", "2024-06-02T10:00:00+00:00")
    (locked_paths.tasks_dir / "task-0001" / "lock.yaml").write_text(
        "active: true\n", encoding="utf-8"
    )
    with pytest.raises(LaunchError, match="migration is blocked"):
        _migrate(locked_root)


def test_layout5_migration_allows_and_preserves_expired_lock(
    tmp_path: Path,
) -> None:
    root, paths = _legacy_project(tmp_path / "expired-lock")
    _add_task(paths, "task-0001", "2024-06-02T10:00:00+00:00")
    lock_path = paths.tasks_dir / "task-0001" / "lock.yaml"
    write_lock(
        lock_path,
        TaskLock(
            lock_id="lock-expired",
            task_id="task-0001",
            stage="implementing",
            run_id="run-0001",
            created_at="2020-01-01T00:00:00+00:00",
            expires_at="2020-01-01T02:00:00+00:00",
            reason="expired legacy lock",
            holder=ActorRef.from_dict(
                {
                    "actor_type": "agent",
                    "actor_name": "former-agent",
                    "host": "old-host",
                    "pid": 123,
                }
            ),
        ),
    )
    original_lock = lock_path.read_bytes()

    _migrate(root)

    migrated = scan_task_identity_inventory(resolve_taskledger_paths(root)).entries[0]
    assert (migrated.path / "lock.yaml").read_bytes() == original_lock
    assert _storage_version(root) == 6


def test_layout5_migration_recovers_a_prepared_partial_rename(
    tmp_path: Path,
) -> None:
    from typer.testing import CliRunner

    from taskledger.cli import app
    from taskledger.storage.task_directory_migration import (
        _JOURNAL_NAME,
        _build_rename_plan,
        _write_journal,
    )

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2024-07-01T10:00:00+00:00")
    _add_task(paths, "task-0003", "2024-07-03T10:00:00+00:00")
    plan = _build_rename_plan(paths)
    journal: dict[str, object] = {
        "schema_version": 1,
        "object_type": "task_directory_migration",
        "from_layout": 5,
        "to_layout": 6,
        "status": "prepared",
        **plan,
    }
    journal_path = paths.ledger_dir / _JOURNAL_NAME
    _write_journal(journal_path, journal)

    first_rename = plan["task_renames"][0]
    source = paths.ledger_dir / str(first_rename["old"])
    destination = paths.ledger_dir / str(first_rename["new"])
    source.rename(destination)

    _migrate(root)

    inventory = scan_task_identity_inventory(resolve_taskledger_paths(root))
    assert [entry.task_id for entry in inventory.entries] == [
        f"task-{number:04d}" for number in range(1, 4)
    ]
    assert not (paths.tasks_dir / "task-0001").exists()
    assert not (paths.tasks_dir / "task-0003").exists()
    assert '"status": "complete"' in journal_path.read_text(encoding="utf-8")

    doctor = CliRunner().invoke(app, ["--root", str(root), "doctor"])
    assert doctor.exit_code == 0, doctor.stdout
    assert "healthy: true" in doctor.stdout.lower()


def test_layout5_migration_blocks_unresolved_git_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from subprocess import CompletedProcess

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2024-08-01T10:00:00+00:00")

    def fake_run(args: list[str], **_kwargs: object) -> CompletedProcess[str]:
        if args[1] == "rev-parse":
            return CompletedProcess(args, 0, stdout="true\n", stderr="")
        return CompletedProcess(args, 0, stdout="unmerged-file.md\n", stderr="")

    monkeypatch.setattr(
        "taskledger.storage.task_directory_migration.subprocess.run", fake_run
    )
    with pytest.raises(LaunchError, match="unresolved Git merge conflicts"):
        _migrate(root)

    assert (paths.tasks_dir / "task-0001").is_dir()
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()


def test_layout5_migration_backfills_parent_and_requirement_uuids(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2024-09-01T10:00:00+00:00")
    _add_task(paths, "task-0002", "2024-09-02T10:00:00+00:00")
    child_path = paths.tasks_dir / "task-0002" / "task.md"
    metadata, body = read_markdown_front_matter(child_path)
    metadata["parent_task_id"] = "task-0001"
    write_markdown_front_matter(child_path, metadata, body)

    requirement = DependencyRequirement(
        task_id="task-0001",
        required_task_id="task-0001",
        parent_task_id="task-0002",
    )
    requirement_path = paths.tasks_dir / "task-0002" / "requirements" / "req-0001.md"
    requirement_path.parent.mkdir()
    write_markdown_front_matter(requirement_path, requirement.to_dict(), "")

    assert _migrate(root) == ["uuidv7-task-directories"]
    migrated_paths = resolve_taskledger_paths(root)
    parent_uuid = str(
        deterministic_legacy_task_uuid(
            project_uuid=PROJECT_UUID,
            ledger_ref="main",
            legacy_task_id="task-0001",
            created_at="2024-09-01T10:00:00+00:00",
        )
    )
    child_uuid = str(
        deterministic_legacy_task_uuid(
            project_uuid=PROJECT_UUID,
            ledger_ref="main",
            legacy_task_id="task-0002",
            created_at="2024-09-02T10:00:00+00:00",
        )
    )
    migrated_task, _ = read_markdown_front_matter(
        migrated_paths.tasks_dir / child_uuid / "task.md"
    )
    assert migrated_task["parent_task_id"] == "task-0001"
    assert migrated_task["parent_task_uuid"] == parent_uuid

    migrated_requirement, _ = read_markdown_front_matter(
        migrated_paths.tasks_dir / child_uuid / "requirements" / "req-0001.md"
    )
    assert migrated_requirement["required_task_id"] == "task-0001"
    assert migrated_requirement["required_task_uuid"] == parent_uuid
    assert migrated_requirement["parent_task_id"] == "task-0002"
    assert migrated_requirement["parent_task_uuid"] == child_uuid


def test_layout5_migration_fails_with_source_and_field_for_reserved_relation(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0002", "2024-10-02T10:00:00+00:00")
    _add_task(paths, "task-0004", "2024-10-04T10:00:00+00:00")
    source_path = paths.tasks_dir / "task-0002" / "task.md"
    metadata, body = read_markdown_front_matter(source_path)
    metadata["parent_task_id"] = "task-0003"
    write_markdown_front_matter(source_path, metadata, body)
    original = source_path.read_bytes()

    with pytest.raises(LaunchError) as caught:
        _migrate(root)

    assert caught.value.code == "TASKLEDGER_RELATION_RESOLUTION_FAILED"
    assert caught.value.details["field"] == "parent_task_uuid"
    relation_source = caught.value.details["source"]
    assert isinstance(relation_source, str)
    assert relation_source.endswith("/task.md")
    assert (paths.tasks_dir / "task-0002" / "task.md").read_bytes() == original
    assert (paths.tasks_dir / "task-0004").is_dir()


def test_layout5_migration_converts_every_canonical_ledger_before_version_bump(
    tmp_path: Path,
) -> None:
    root, main_paths = _legacy_project(tmp_path / "multi-ledger")
    context = load_project_context(root, require_initialized=False)
    feature_paths = taskledger_paths_for_ledger_ref(context, "clean-start")
    feature_paths.tasks_dir.mkdir(parents=True)
    _add_task(main_paths, "task-0001", "2024-11-01T10:00:00+00:00")
    _add_task(feature_paths, "task-0001", "2024-11-02T10:00:00+00:00")

    _migrate(root)

    assert _storage_version(root) == 6
    for paths in (main_paths, feature_paths):
        assert not any(
            path.name.startswith("task-") for path in paths.tasks_dir.iterdir()
        )
        inventory = scan_task_identity_inventory(paths)
        assert len(inventory.entries) == 1
        assert inventory.entries[0].task_id == "task-0001"


def test_multi_ledger_failure_keeps_version_five_and_retry_resumes(
    tmp_path: Path,
) -> None:
    root, main_paths = _legacy_project(tmp_path / "multi-ledger-lock")
    context = load_project_context(root, require_initialized=False)
    feature_paths = taskledger_paths_for_ledger_ref(context, "clean-start")
    feature_paths.tasks_dir.mkdir(parents=True)
    _add_task(main_paths, "task-0001", "2024-12-01T10:00:00+00:00")
    _add_task(feature_paths, "task-0001", "2024-12-02T10:00:00+00:00")
    lock_path = feature_paths.tasks_dir / "task-0001" / "lock.yaml"
    lock_path.write_text("active: true\n", encoding="utf-8")

    with pytest.raises(LaunchError, match="migration is blocked"):
        _migrate(root)

    assert _storage_version(root) == 5
    assert (main_paths.tasks_dir / "task-0001").is_dir()
    assert (feature_paths.tasks_dir / "task-0001").is_dir()

    lock_path.unlink()
    _migrate(root)

    assert _storage_version(root) == 6
    for paths in (main_paths, feature_paths):
        assert not any(
            path.name.startswith("task-") for path in paths.tasks_dir.iterdir()
        )


def test_layout6_physical_drift_is_read_only_until_mutation_reconciles(
    tmp_path: Path,
) -> None:
    from taskledger.storage.migrations import reconcile_storage_layout

    root, paths = _legacy_project(tmp_path / "layout6-drift")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    write_storage_meta(root, StorageMeta(storage_layout_version=6))

    dry_run = reconcile_storage_layout(root, dry_run=True)

    assert dry_run.changed is False
    assert dry_run.applied == ("uuidv7-task-directories-reconcile",)
    assert (paths.tasks_dir / "task-0001").is_dir()
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()

    load_project_context(root, require_initialized=False)
    assert (paths.tasks_dir / "task-0001").is_dir()
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()

    created = create_task(root, title="new", description="", slug="new")

    assert created.id == "task-0002"
    assert not (paths.tasks_dir / "task-0001").exists()
    assert _storage_version(root) == 6
    assert read_storage_meta(root).last_migrated_at is not None


def test_doctor_reports_layout6_task_directory_drift(tmp_path: Path) -> None:
    from taskledger.services.doctor import inspect_schema

    root, paths = _legacy_project(tmp_path / "doctor-layout-drift")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    write_storage_meta(root, StorageMeta(storage_layout_version=6))

    result = inspect_schema(root)

    diagnostic = next(
        item
        for item in result["diagnostics"]
        if item["code"] == "TASK_DIRECTORY_LAYOUT_DRIFT"
    )
    assert result["healthy"] is False
    assert diagnostic["details"]["legacy_ledgers"] == ["main"]
    assert (paths.tasks_dir / "task-0001").is_dir()


def test_doctor_reports_unrecoverable_task_directory_layout(tmp_path: Path) -> None:
    from taskledger.services.doctor import inspect_schema

    root, paths = _legacy_project(tmp_path / "doctor-layout-invalid")
    write_storage_meta(root, StorageMeta(storage_layout_version=6))
    (paths.tasks_dir / "unexpected.txt").write_text("invalid\n", encoding="utf-8")

    result = inspect_schema(root)

    diagnostic = next(
        item
        for item in result["diagnostics"]
        if item["code"] == "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
    )
    assert result["healthy"] is False
    assert diagnostic["details"]["invalid_ledgers"] == ["main"]


def test_completed_migration_receipt_allows_tombstone_drift_reconciliation(
    tmp_path: Path,
) -> None:

    from taskledger.storage.migrations import (
        inspect_storage_layout,
        reconcile_storage_layout,
    )

    root, paths = _legacy_project(tmp_path / "completed-receipt-tombstone-drift")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    _migrate(root)
    recovery_dir = paths.ledger_dir / "_recovery" / "incomplete-task-allocations"
    quarantine = recovery_dir / "task-0077"
    quarantine.mkdir(parents=True)
    source = paths.ledger_dir / "tombstones" / "task-0077.toml"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        'schema_version = 1\nobject_type = "task_id_tombstone"\n'
        'id = "task-0077"\nreason = "Later allocation repair."\n'
        'created_at = "2025-01-03T10:00:00+00:00"\n'
        'quarantined_path = "_recovery/incomplete-task-allocations/task-0077"\n',
        encoding="utf-8",
    )

    inspection = inspect_storage_layout(root)
    assert inspection.repairable is True
    assert inspection.needs_reconciliation is True
    dry_run = reconcile_storage_layout(root, dry_run=True)
    assert dry_run.changed is False
    assert source.is_file()

    reconcile_storage_layout(root)

    assert not source.exists()
    tombstones = tuple((paths.ledger_dir / "tombstones").glob("*.toml"))
    assert len(tombstones) == 1
    assert not tombstones[0].stem.startswith("task-")
    canonical = tomllib.loads(tombstones[0].read_text(encoding="utf-8"))
    assert canonical["schema_version"] == 2
    assert canonical["legacy_task_id"] == "task-0077"
    assert inspect_storage_layout(root).current is True


def _add_native_uuid_task(
    paths: TaskledgerStoragePaths,
    task_uuid: str,
    *,
    legacy_task_id: str | None = None,
    parent_task_id: str | None = None,
) -> Path:
    task = TaskRecord(
        id=legacy_task_id or "task-0099",
        slug="native-uuid-task",
        title="Native UUID task",
        body="Existing UUID task.",
        status_stage="draft",
        task_uuid=task_uuid,
        parent_task_id=parent_task_id,
        created_at="2025-01-04T10:00:00+00:00",
    )
    metadata = task.to_dict()
    body = metadata.pop("body")
    if legacy_task_id is not None:
        metadata["legacy_task_id"] = legacy_task_id
    assert isinstance(body, str)
    task_dir = paths.tasks_dir / task_uuid
    task_dir.mkdir(parents=True)
    write_markdown_front_matter(task_dir / "task.md", metadata, body)
    return task_dir


def _mixed_layout_fixture(
    tmp_path: Path,
    legacy_ids: tuple[str, ...] = ("task-0001",),
) -> tuple[Path, TaskledgerStoragePaths]:
    root, paths = _legacy_project(tmp_path / "project")
    for number, legacy_id in enumerate(legacy_ids, start=1):
        _add_task(paths, legacy_id, f"2025-01-0{number}T10:00:00+00:00")
    _add_native_uuid_task(paths, "0190a5e0-0000-7000-8000-000000000001")
    write_storage_meta(root, StorageMeta(storage_layout_version=6))
    return root, paths


def _set_native_parent_relation(
    paths: TaskledgerStoragePaths, parent_task_id: str = "task-0001"
) -> Path:
    from taskledger.storage.frontmatter import read_markdown_front_matter

    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    task_path = paths.tasks_dir / native_uuid / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["parent_task_id"] = parent_task_id
    write_markdown_front_matter(task_path, metadata, body)
    return task_path


def _interrupt_before_relation_status_persist(monkeypatch):
    from taskledger.storage import task_directory_journal

    write_journal = task_directory_journal._write_journal

    def interrupt_after_relation_write(path, journal) -> None:
        relations = journal.get("relation_backfills")
        if isinstance(relations, list) and any(
            isinstance(item, dict) and item.get("status") == "complete"
            for item in relations
        ):
            raise KeyboardInterrupt
        write_journal(path, journal)

    monkeypatch.setattr(
        task_directory_journal, "_write_journal", interrupt_after_relation_write
    )
    return task_directory_journal, write_journal


def _file_snapshot(paths: TaskledgerStoragePaths) -> dict[str, bytes]:
    return {
        path.relative_to(paths.ledger_dir).as_posix(): path.read_bytes()
        for path in paths.ledger_dir.rglob("*")
        if path.is_file()
    }


def test_mixed_layout_plan_is_read_only_and_uses_complete_identity_inventory(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path, ("task-0001", "task-0003"))
    before_files = _file_snapshot(paths)
    before_inventory = scan_task_identity_inventory(paths)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is True
    assert plan.proof_status == "proven"
    assert [action["legacy_task_id"] for action in plan.task_renames] == [
        "task-0001",
        "task-0003",
    ]
    assert len(plan.preexisting_uuid_sources) == 1
    assert [item["legacy_task_id"] for item in plan.reservation_creates] == [
        "task-0002"
    ], plan.inventory_before
    assert plan.inventory_before == tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in before_inventory.entries
    )
    assert plan.source_fingerprint is not None
    assert plan.inventory_fingerprint is not None
    assert _file_snapshot(paths) == before_files
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()


def test_mixed_layout_plan_blocks_duplicate_legacy_alias_without_mutation(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)
    _add_native_uuid_task(
        paths,
        "0190a5e0-0000-7000-8000-000000000002",
        legacy_task_id="task-0001",
    )
    before_files = _file_snapshot(paths)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_TASK_IDENTITY_CONFLICT"
    assert _file_snapshot(paths) == before_files
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()


def test_mixed_layout_plan_blocks_deterministic_uuid_collision_without_mutation(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, paths = _legacy_project(tmp_path / "project")
    created_at = "2025-01-01T10:00:00+00:00"
    _add_task(paths, "task-0001", created_at)
    collision_uuid = str(
        deterministic_legacy_task_uuid(
            project_uuid=PROJECT_UUID,
            ledger_ref="main",
            legacy_task_id="task-0001",
            created_at=created_at,
        )
    )
    _add_native_uuid_task(paths, collision_uuid)
    write_storage_meta(root, StorageMeta(storage_layout_version=6))
    before_files = _file_snapshot(paths)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_TASK_IDENTITY_CONFLICT", (
        plan.blockers
    )
    assert _file_snapshot(paths) == before_files


def test_mixed_layout_plan_blocks_active_locks(tmp_path: Path) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)
    write_lock(
        paths.tasks_dir / "task-0001" / "lock.yaml",
        TaskLock(
            lock_id="lock-active-mixed",
            task_id="task-0001",
            stage="implementing",
            run_id="run-0001",
            created_at="2025-01-01T10:00:00+00:00",
            expires_at="2099-01-01T00:00:00+00:00",
            reason="Protect the active mixed-layout task.",
            holder=ActorRef.from_dict(
                {
                    "actor_type": "agent",
                    "actor_name": "mixed-layout-test",
                    "host": "remote-host",
                    "pid": 123,
                }
            ),
        ),
    )
    before_files = _file_snapshot(paths)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert "lock" in str(plan.blockers[0]["message"]).lower()
    assert _file_snapshot(paths) == before_files


def test_mixed_layout_plan_blocks_unresolved_relationships(tmp_path: Path) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)
    task_path = paths.tasks_dir / "task-0001" / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["parent_task_id"] = "task-0098"
    write_markdown_front_matter(task_path, metadata, body)
    before_files = _file_snapshot(paths)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_RELATION_RESOLUTION_FAILED"
    assert _file_snapshot(paths) == before_files


def test_mixed_layout_plan_blocks_git_conflicts(tmp_path: Path, monkeypatch) -> None:
    from taskledger.storage import task_directory_migration
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)

    def reject_git_conflicts(_workspace_root: Path) -> None:
        raise LaunchError("Unresolved Git merge conflicts.")

    monkeypatch.setattr(
        task_directory_migration, "_assert_no_unmerged_git_paths", reject_git_conflicts
    )
    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert "Git" in str(plan.blockers[0]["message"])
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()


def test_mixed_layout_plan_proves_resolvable_relationship_backfill(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    _add_native_uuid_task(paths, native_uuid, legacy_task_id="task-0002")
    write_storage_meta(root, StorageMeta(storage_layout_version=6))
    task_path = paths.tasks_dir / "task-0001" / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["parent_task_id"] = "task-0002"
    write_markdown_front_matter(task_path, metadata, body)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is True
    assert len(plan.relation_backfills) == 1
    assert plan.relation_backfills[0]["fields"] == ["parent_task_uuid"]
    assert plan.relation_backfills[0]["values"] == {"parent_task_uuid": native_uuid}


def test_relation_backfill_field_contract_accepts_all_canonical_fields(
    tmp_path: Path,
) -> None:
    import base64

    from taskledger.storage.task_directory_journal import (
        _RELATION_BACKFILL_FIELD_ORDER,
        _validate_journal_entries,
        _validate_mixed_relations,
    )
    from taskledger.storage.task_directory_migration import _changed_relation_fields

    fields = list(_RELATION_BACKFILL_FIELD_ORDER)
    uuid_value = "0190a5e0-0000-7000-8000-000000000001"
    original = {
        "parent_task_id": "task-0002",
        "parent_task_uuid": "0190a5e0-0000-7000-8000-000000000002",
        "task_id": "task-0002",
        "required_task_id": "task-0002",
        "required_task_uuid": "0190a5e0-0000-7000-8000-000000000002",
    }
    updated = {
        "parent_task_id": "task-0001",
        "parent_task_uuid": uuid_value,
        "task_id": "task-0001",
        "required_task_id": "task-0001",
        "required_task_uuid": uuid_value,
    }
    assert _changed_relation_fields(original, updated) == fields

    encoded = base64.b64encode(b"original\n").decode("ascii")
    relation = {
        "path": f"tasks/{uuid_value}/requirements/req-0001.md",
        "rollback_path": "tasks/task-0001/requirements/req-0001.md",
        "original_contents_base64": encoded,
        "source_sha256": "0" * 64,
        "expected_sha256": "1" * 64,
        "status": "pending",
        "fields": fields,
        "values": {field: updated[field] for field in fields},
    }
    _validate_journal_entries(
        {
            "task_renames": [],
            "tombstone_renames": [],
            "reservation_creates": [],
            "relation_backfills": [
                {
                    "path": "tasks/task-0001/requirements/req-0001.md",
                    "original_contents_base64": encoded,
                    "fields": fields,
                }
            ],
        }
    )
    _validate_mixed_relations(
        {"relation_backfills": [relation]},
        {f"tasks/{uuid_value}": "tasks/task-0001"},
        set(),
    )

    invalid_relation = {
        **relation,
        "values": {**relation["values"], "task_id": "not-a-task-id"},
    }
    with pytest.raises(LaunchError, match="invalid relation backfill"):
        _validate_mixed_relations(
            {"relation_backfills": [invalid_relation]},
            {f"tasks/{uuid_value}": "tasks/task-0001"},
            set(),
        )


def test_relation_backfill_normalizes_all_requirement_identity_fields(
    tmp_path: Path,
) -> None:
    from taskledger.storage.task_directory_migration import (
        _prepare_task_relation_backfills,
    )

    _root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    _add_task(paths, "task-0002", "2025-01-02T10:00:00+00:00")
    identities = {
        entry.task_id: str(entry.task_uuid)
        for entry in scan_task_identity_inventory(paths).entries
    }
    requirements_dir = paths.tasks_dir / "task-0002" / "requirements"
    requirements_dir.mkdir()

    stale_ids = DependencyRequirement(
        task_id="task-0099",
        required_task_id="task-0099",
        parent_task_id="task-0099",
        required_task_uuid=identities["task-0001"],
        parent_task_uuid=identities["task-0002"],
    ).to_dict()
    write_markdown_front_matter(requirements_dir / "req-0001.md", stale_ids, "")
    missing_uuids = DependencyRequirement(
        task_id="task-0001",
        required_task_id="task-0001",
        parent_task_id="task-0002",
    ).to_dict()
    write_markdown_front_matter(requirements_dir / "req-0002.md", missing_uuids, "")

    updates = _prepare_task_relation_backfills(paths)
    requirement_updates = {
        Path(update["path"]).name: update
        for update in updates
        if str(update["path"]).endswith("/requirements/req-0001.md")
        or str(update["path"]).endswith("/requirements/req-0002.md")
    }
    assert requirement_updates["req-0001.md"]["fields"] == [
        "parent_task_id",
        "task_id",
        "required_task_id",
    ]
    assert requirement_updates["req-0002.md"]["fields"] == [
        "parent_task_uuid",
        "required_task_uuid",
    ]
    assert requirement_updates["req-0001.md"]["metadata"]["task_id"] == "task-0001"
    assert (
        requirement_updates["req-0001.md"]["metadata"]["required_task_id"]
        == "task-0001"
    )
    assert (
        requirement_updates["req-0001.md"]["metadata"]["parent_task_id"] == "task-0002"
    )
    assert (
        requirement_updates["req-0002.md"]["metadata"]["parent_task_uuid"]
        == identities["task-0002"]
    )
    assert (
        requirement_updates["req-0002.md"]["metadata"]["required_task_uuid"]
        == identities["task-0001"]
    )


def test_id_only_parent_relation_patch_is_exact_and_changes_plan_id(
    tmp_path: Path,
) -> None:
    import hashlib
    from dataclasses import replace

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal
    from taskledger.storage.task_directory_migration import (
        _prepare_task_relation_backfills,
    )

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    _add_task(paths, "task-0002", "2025-01-02T10:00:00+00:00")
    target_uuid = str(
        deterministic_legacy_task_uuid(
            project_uuid=PROJECT_UUID,
            ledger_ref="main",
            legacy_task_id="task-0001",
            created_at="2025-01-01T10:00:00+00:00",
        )
    )
    task_path = paths.tasks_dir / "task-0002" / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["parent_task_id"] = "task-0099"
    metadata["parent_task_uuid"] = target_uuid
    write_markdown_front_matter(task_path, metadata, body)

    updates = _prepare_task_relation_backfills(paths)
    parent_update = next(update for update in updates if update["path"] == task_path)
    assert parent_update["fields"] == ["parent_task_id"]
    assert {
        field: parent_update["metadata"][field] for field in parent_update["fields"]
    } == {"parent_task_id": "task-0001"}

    _add_native_uuid_task(paths, "0190a5e0-0000-7000-8000-000000000001")

    write_storage_meta(root, StorageMeta(storage_layout_version=6))
    plan = plan_mixed_layout_recovery(paths)
    assert len(plan.relation_backfills) == 1
    action = plan.relation_backfills[0]
    assert action["fields"] == ["parent_task_id"]
    assert action["values"] == {"parent_task_id": "task-0001"}
    changed_action = {**action, "values": {"parent_task_id": "task-0002"}}
    changed_plan = replace(plan, relation_backfills=(changed_action,))
    assert plan.plan_id != changed_plan.plan_id

    result = apply_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Apply the exact ID-only relation patch."
    )
    journal = _read_journal(paths.ledger_dir / "task-directory-migration-v5-to-v6.json")
    migrated = next(
        entry
        for entry in scan_task_identity_inventory(paths).entries
        if entry.task_id == "task-0002"
    )
    assert result["status"] == "complete"
    assert journal is not None
    assert (
        hashlib.sha256((migrated.path / "task.md").read_bytes()).hexdigest()
        == journal["relation_backfills"][0]["expected_sha256"]
    )


def test_mixed_journal_prepares_legacy_and_native_relation_owners(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_journal import _prepare_journal
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _validate_mixed_journal

    _root, paths = _mixed_layout_fixture(tmp_path)
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    legacy_path = paths.tasks_dir / "task-0001" / "task.md"
    metadata, body = read_markdown_front_matter(legacy_path)
    metadata["parent_task_id"] = "task-0098"
    metadata["parent_task_uuid"] = native_uuid
    write_markdown_front_matter(legacy_path, metadata, body)

    native_path = paths.tasks_dir / native_uuid / "task.md"
    metadata, body = read_markdown_front_matter(native_path)
    metadata["parent_task_id"] = "task-0001"
    write_markdown_front_matter(native_path, metadata, body)

    plan = plan_mixed_layout_recovery(paths)
    assert plan.apply_safe is True
    assert len(plan.relation_backfills) == 2
    journal = _prepare_journal(paths, plan, "Prepare both relation owners.")
    _validate_mixed_journal(journal)

    native_action = next(
        item
        for item in journal["relation_backfills"]
        if str(item["path"]).startswith(f"tasks/{native_uuid}/")
    )
    legacy_uuid = str(plan.task_renames[0]["new"]).split("/")[1]
    legacy_action = next(
        item
        for item in journal["relation_backfills"]
        if str(item["path"]).startswith(f"tasks/{legacy_uuid}/")
    )
    assert native_action["path"] == native_action["rollback_path"]
    assert legacy_action["rollback_path"].startswith("tasks/task-0001/")
    assert journal["relation_guard_version"] == 1
    assert "protected_fingerprint" in journal["task_renames"][0]
    assert "protected_fingerprint" in journal["preexisting_uuid_sources"][0]

    unguarded = {
        **journal,
        "task_renames": [
            {
                key: value
                for key, value in item.items()
                if key != "protected_fingerprint"
            }
            for item in journal["task_renames"]
        ],
        "preexisting_uuid_sources": [
            {
                key: value
                for key, value in item.items()
                if key != "protected_fingerprint"
            }
            for item in journal["preexisting_uuid_sources"]
        ],
    }
    unguarded.pop("relation_guard_version")
    with pytest.raises(
        LaunchError, match="Native mixed-recovery relations require guarded"
    ):
        _validate_mixed_journal(unguarded)


def test_mixed_journal_rejects_partial_reviewed_relation_patch(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_journal import _prepare_journal
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    native_path = paths.tasks_dir / native_uuid / "task.md"
    metadata, body = read_markdown_front_matter(native_path)
    metadata["parent_task_id"] = "task-0001"
    write_markdown_front_matter(native_path, metadata, body)
    plan = plan_mixed_layout_recovery(paths)
    action = plan.relation_backfills[0]
    partial_action = {**action, "fields": [], "values": {}}
    partial_plan = replace(plan, relation_backfills=(partial_action,))

    with pytest.raises(LaunchError) as caught:
        _prepare_journal(paths, partial_plan, "Reject a partial reviewed patch.")
    assert caught.value.code == "TASKLEDGER_REPAIR_PLAN_CHANGED"


def test_mixed_journal_rejects_unowned_relation_path(tmp_path: Path) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_journal import _prepare_journal
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _validate_mixed_journal

    _root, paths = _mixed_layout_fixture(tmp_path)
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    native_path = paths.tasks_dir / native_uuid / "task.md"
    metadata, body = read_markdown_front_matter(native_path)
    metadata["parent_task_id"] = "task-0001"
    write_markdown_front_matter(native_path, metadata, body)
    plan = plan_mixed_layout_recovery(paths)
    journal = _prepare_journal(paths, plan, "Prepare native relation owner.")
    relation = dict(journal["relation_backfills"][0])
    unowned = "tasks/0190a5e0-0000-7000-8000-000000000009/task.md"
    relation["path"] = unowned
    relation["rollback_path"] = unowned
    tampered = {**journal, "relation_backfills": [relation]}

    with pytest.raises(LaunchError) as caught:
        _validate_mixed_journal(tampered)
    assert caught.value.code == "TASKLEDGER_REPAIR_PLAN_CHANGED"


def test_mixed_layout_plan_refuses_sources_changed_during_planning(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import task_directory_migration
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)
    task_path = paths.tasks_dir / "task-0001" / "task.md"
    prepare_relations = task_directory_migration._prepare_task_relation_backfills

    def change_source_during_planning(
        source_paths: TaskledgerStoragePaths,
    ) -> list[dict[str, object]]:
        updates = prepare_relations(source_paths)
        task_path.write_bytes(task_path.read_bytes() + b"\n")
        return updates

    monkeypatch.setattr(
        task_directory_migration,
        "_prepare_task_relation_backfills",
        change_source_during_planning,
    )

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REPAIR_PLAN_CHANGED"
    assert not (paths.ledger_dir / "task-directory-migration-v5-to-v6.json").exists()


def test_mixed_recovery_apply_preserves_inventory_and_native_uuid_bytes(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_ids import write_task_id_tombstone
    from taskledger.storage.task_layout import inspect_task_directory_layout

    root, paths = _mixed_layout_fixture(
        tmp_path,
        ("task-0001", "task-0003", "task-0004"),
    )
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    native_prefix = f"tasks/{native_uuid}/"
    before_files = _file_snapshot(paths)
    native_before = {
        path: contents
        for path, contents in before_files.items()
        if path.startswith(native_prefix)
    }
    write_task_id_tombstone(
        paths,
        "task-0005",
        reason="Preserve the historical allocation slot.",
        quarantined_path=paths.tasks_dir / "task-0005",
    )
    related_path = paths.tasks_dir / "task-0003" / "task.md"
    metadata, body = read_markdown_front_matter(related_path)
    metadata["parent_task_id"] = "task-0001"
    write_markdown_front_matter(related_path, metadata, body)
    before_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    plan = plan_mixed_layout_recovery(paths)
    assert plan.apply_safe is True
    assert len(plan.task_renames) == 3
    assert len(plan.tombstone_conversions) == 1
    assert len(plan.reservation_creates) == 1
    assert len(plan.relation_backfills) == 1

    result = apply_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Apply the reviewed Readio-shaped mixed-layout recovery.",
    )

    after_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    assert result["status"] == "complete"
    assert after_inventory == before_inventory
    assert all(not path.name.startswith("task-") for path in paths.tasks_dir.iterdir())
    reservation_path = paths.ledger_dir / str(plan.reservation_creates[0]["new"])
    assert reservation_path.is_file()
    assert {
        path: contents
        for path, contents in _file_snapshot(paths).items()
        if path.startswith(native_prefix)
    } == native_before
    migrated_relation = next(
        entry
        for entry in scan_task_identity_inventory(paths).entries
        if entry.legacy_task_id == "task-0003"
    )
    metadata, _ = read_markdown_front_matter(migrated_relation.path / "task.md")
    assert metadata["parent_task_uuid"] == next(
        str(entry.task_uuid)
        for entry in scan_task_identity_inventory(paths).entries
        if entry.legacy_task_id == "task-0001"
    )
    inspection = inspect_task_directory_layout(root)
    assert inspection.invalid_ledgers == ()
    assert inspection.ledgers[0].journal_status == "complete"


def test_mixed_recovery_resumes_after_interrupted_rename(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path, ("task-0001", "task-0002"))
    plan = plan_mixed_layout_recovery(paths)
    before_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    rename_task = mixed_layout_journal._apply_task_rename

    def interrupt_after_first_rename(source_paths, journal, item) -> None:
        rename_task(source_paths, journal, item)
        if item["legacy_task_id"] == "task-0001":
            raise KeyboardInterrupt

    monkeypatch.setattr(
        mixed_layout_journal, "_apply_task_rename", interrupt_after_first_rename
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths, plan_id=plan.plan_id, reason="Exercise interrupted recovery."
        )
    monkeypatch.setattr(mixed_layout_journal, "_apply_task_rename", rename_task)

    result = resume_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Resume the interrupted recovery."
    )

    after_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    assert result["status"] == "complete"
    assert after_inventory == before_inventory


def test_mixed_recovery_rollback_restores_relation_and_native_uuid_bytes(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        rollback_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths = _mixed_layout_fixture(tmp_path, ("task-0001", "task-0002"))
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    native_before = _file_snapshot(paths)[f"tasks/{native_uuid}/task.md"]
    relation_path = paths.tasks_dir / "task-0002" / "task.md"
    metadata, body = read_markdown_front_matter(relation_path)
    metadata["parent_task_id"] = "task-0001"
    write_markdown_front_matter(relation_path, metadata, body)
    relation_before = relation_path.read_bytes()
    plan = plan_mixed_layout_recovery(paths)
    assert len(plan.relation_backfills) == 1
    before_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    backfill_relation = mixed_layout_journal._apply_relation_backfill

    def interrupt_after_relation_backfill(source_paths, journal, item) -> None:
        backfill_relation(source_paths, journal, item)
        raise KeyboardInterrupt

    monkeypatch.setattr(
        mixed_layout_journal,
        "_apply_relation_backfill",
        interrupt_after_relation_backfill,
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths, plan_id=plan.plan_id, reason="Exercise rollback recovery."
        )
    monkeypatch.setattr(
        mixed_layout_journal, "_apply_relation_backfill", backfill_relation
    )

    result = rollback_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Roll back the interrupted recovery."
    )

    after_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    journal = _read_journal(paths.ledger_dir / "task-directory-migration-v5-to-v6.json")
    assert result["status"] == "rolled_back"
    assert after_inventory == before_inventory
    assert relation_path.read_bytes() == relation_before
    assert (paths.tasks_dir / native_uuid / "task.md").read_bytes() == native_before
    assert journal is not None and journal["status"] == "rolled_back"


def test_mixed_recovery_applies_native_relation_in_place(tmp_path: Path) -> None:
    import hashlib

    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        validate_completed_mixed_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal
    from taskledger.storage.task_directory_migration import _validate_migrated_storage

    _root, paths = _mixed_layout_fixture(tmp_path)
    native_path = _set_native_parent_relation(paths)
    before_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    plan = plan_mixed_layout_recovery(paths)
    assert plan.apply_safe is True
    native_plan_action = next(
        action
        for action in plan.relation_backfills
        if str(action["path"]).startswith("tasks/0190a5e0-0000-7000-8000-000000000001/")
    )

    result = apply_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Apply the planned native relation update."
    )
    journal = _read_journal(paths.ledger_dir / "task-directory-migration-v5-to-v6.json")
    after_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    assert result["status"] == "complete"
    assert after_inventory == before_inventory
    assert journal is not None
    assert hashlib.sha256(native_path.read_bytes()).hexdigest() == next(
        item["expected_sha256"]
        for item in journal["relation_backfills"]
        if item["path"] == native_plan_action["path"]
    )
    assert not any(path.name.startswith("task-") for path in paths.tasks_dir.iterdir())
    _validate_migrated_storage(paths, require_relation_uuids=True)
    validate_completed_mixed_recovery(paths, journal)


def test_mixed_recovery_resumes_after_native_relation_write(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib

    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths = _mixed_layout_fixture(tmp_path)
    native_path = _set_native_parent_relation(paths)
    plan = plan_mixed_layout_recovery(paths)
    task_directory_journal, write_journal = _interrupt_before_relation_status_persist(
        monkeypatch
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt after the native relation write.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    prepared = _read_journal(
        paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    )
    assert prepared is not None and prepared["status"] == "prepared"
    assert any(item["status"] == "pending" for item in prepared["relation_backfills"])
    native_expected_hash = next(
        item["expected_sha256"]
        for item in prepared["relation_backfills"]
        if str(item["path"]).startswith("tasks/0190a5e0-0000-7000-8000-000000000001/")
    )
    assert hashlib.sha256(native_path.read_bytes()).hexdigest() == native_expected_hash

    result = resume_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Resume the interrupted native relation update.",
    )
    complete = _read_journal(
        paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    )
    assert result["status"] == "complete"
    assert complete is not None and all(
        item["status"] == "complete" for item in complete["relation_backfills"]
    )


def test_mixed_recovery_rolls_back_native_relation_to_exact_original_bytes(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        rollback_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)
    native_path = _set_native_parent_relation(paths)
    original_bytes = native_path.read_bytes()
    plan = plan_mixed_layout_recovery(paths)
    task_directory_journal, write_journal = _interrupt_before_relation_status_persist(
        monkeypatch
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt before relation status persistence.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    result = rollback_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Roll back the native relation update."
    )
    assert result["status"] == "rolled_back"
    assert native_path.read_bytes() == original_bytes


def test_mixed_recovery_blocks_resume_after_unrelated_native_source_change(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths = _mixed_layout_fixture(tmp_path)
    native_path = _set_native_parent_relation(paths)
    notes_path = native_path.parent / "notes.md"
    notes_path.write_text("baseline\n", encoding="utf-8")
    plan = plan_mixed_layout_recovery(paths)
    task_directory_journal, write_journal = _interrupt_before_relation_status_persist(
        monkeypatch
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt after the planned native write.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)
    notes_path.write_text("unrelated mutation\n", encoding="utf-8")

    with pytest.raises(LaunchError) as caught:
        resume_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Reject the unrelated native source change.",
        )
    assert caught.value.code in {
        "TASKLEDGER_REPAIR_PLAN_CHANGED",
        "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
    }
    assert str(native_path.parent) in str(caught.value)


def test_legacy_only_mixed_journal_without_guard_remains_resumable(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths = _mixed_layout_fixture(tmp_path)
    legacy_path = paths.tasks_dir / "task-0001" / "task.md"
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    metadata, body = read_markdown_front_matter(legacy_path)
    metadata["parent_task_id"] = "task-0098"
    metadata["parent_task_uuid"] = native_uuid
    write_markdown_front_matter(legacy_path, metadata, body)
    plan = plan_mixed_layout_recovery(paths)
    assert all(
        str(action["path"]).startswith("tasks/task-0001/")
        for action in plan.relation_backfills
    )
    task_directory_journal, write_journal = _interrupt_before_relation_status_persist(
        monkeypatch
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt the legacy relation backfill.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    old_journal = _read_journal(journal_path)
    assert old_journal is not None
    old_journal.pop("relation_guard_version")
    for owner in old_journal["task_renames"]:
        owner.pop("protected_fingerprint", None)
    for owner in old_journal["preexisting_uuid_sources"]:
        owner.pop("protected_fingerprint", None)
    write_journal(journal_path, old_journal)
    assert _read_journal(journal_path) is not None

    result = resume_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Resume the legacy-only journal without guards.",
    )
    assert result["status"] == "complete"


def test_mixed_recovery_automatically_rolls_back_after_apply_error(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths = _mixed_layout_fixture(tmp_path, ("task-0001", "task-0002"))
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    native_before = _file_snapshot(paths)[f"tasks/{native_uuid}/task.md"]
    plan = plan_mixed_layout_recovery(paths)
    before_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    rename_task = mixed_layout_journal._apply_task_rename
    failed = False

    def fail_after_first_rename(source_paths, journal, item) -> None:
        nonlocal failed
        rename_task(source_paths, journal, item)
        if not failed:
            failed = True
            raise RuntimeError("injected apply failure")

    monkeypatch.setattr(
        mixed_layout_journal, "_apply_task_rename", fail_after_first_rename
    )
    with pytest.raises(LaunchError, match="Mixed-layout recovery failed"):
        apply_mixed_layout_recovery(
            paths, plan_id=plan.plan_id, reason="Exercise automatic rollback."
        )

    after_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    journal = _read_journal(paths.ledger_dir / "task-directory-migration-v5-to-v6.json")
    assert after_inventory == before_inventory
    assert (paths.tasks_dir / native_uuid / "task.md").read_bytes() == native_before
    assert journal is not None and journal["status"] == "rolled_back"


def _canonical_cli_project(root: Path) -> tuple[Path, TaskledgerStoragePaths]:
    from typer.testing import CliRunner

    from taskledger.cli import app

    root.mkdir(parents=True, exist_ok=True)
    result = CliRunner().invoke(
        app, ["--root", str(root), "init", "--create-sibling-store"]
    )
    assert result.exit_code == 0, result.stdout
    context = load_project_context(root)
    marker = context.project_root.parent / "ledger" / ".ledger-store"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("Ledgercore sibling store\n", encoding="utf-8")
    return root, resolve_taskledger_paths(root)


def _invoke_migrate_json(root: Path, *args: str) -> tuple[int, dict[str, object], str]:
    import json

    from typer.testing import CliRunner

    from taskledger.cli import app

    result = CliRunner().invoke(app, ["--root", str(root), "--json", "migrate", *args])
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return result.exit_code, payload, result.stdout


def test_migrate_plan_and_recover_review_mixed_layout_without_bypassing_plan(
    tmp_path: Path,
) -> None:
    root, paths = _canonical_cli_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    native_uuid = "0190a5e0-0000-7000-8000-000000000001"
    _add_native_uuid_task(paths, native_uuid)
    write_storage_meta(root, StorageMeta(storage_layout_version=6))
    before_files = _file_snapshot(paths)
    before_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    native_before = (paths.tasks_dir / native_uuid / "task.md").read_bytes()

    plan_exit, plan_payload, _ = _invoke_migrate_json(root, "plan")
    assert plan_exit == 0
    migration = plan_payload["result"]
    assert isinstance(migration, dict)
    internal = migration["target"]["internal_layout"]
    assert isinstance(internal, dict)
    ledger = internal["ledgers"][0]
    recovery_plan = ledger["recovery_plan"]
    assert recovery_plan["recovery_kind"] == "mixed_journal_synthesis"
    assert recovery_plan["apply_safe"] is True
    assert migration["commands"]["recovery"]
    assert "apply" not in migration["commands"]
    assert _file_snapshot(paths) == before_files

    bypass_exit, bypass_payload, _ = _invoke_migrate_json(root, "apply")
    assert bypass_exit != 0
    assert (
        bypass_payload["error"]["code"]
        == "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
    )
    assert _file_snapshot(paths) == before_files

    read_exit, read_payload, _ = _invoke_migrate_json(
        root, "recover", "--ledger-ref", "main"
    )
    assert read_exit == 0
    reviewed = read_payload["result"]
    assert isinstance(reviewed, dict)
    plan_id = reviewed["plan_id"]
    assert isinstance(plan_id, str)
    assert _file_snapshot(paths) == before_files

    source = paths.tasks_dir / "task-0001" / "task.md"
    source.write_bytes(source.read_bytes() + b"\nreview race\n")
    changed_files = _file_snapshot(paths)
    stale_exit, stale_payload, _ = _invoke_migrate_json(
        root,
        "recover",
        "--ledger-ref",
        "main",
        "--action",
        "apply",
        "--plan-id",
        plan_id,
        "--reason",
        "Reviewed mixed layout",
    )
    assert stale_exit != 0
    assert stale_payload["error"]["code"] == "TASKLEDGER_REPAIR_PLAN_CHANGED"
    assert _file_snapshot(paths) == changed_files

    fresh_exit, fresh_payload, _ = _invoke_migrate_json(
        root, "recover", "--ledger-ref", "main"
    )
    assert fresh_exit == 0
    fresh_plan = fresh_payload["result"]
    assert isinstance(fresh_plan, dict)
    fresh_plan_id = fresh_plan["plan_id"]
    apply_exit, apply_payload, output = _invoke_migrate_json(
        root,
        "recover",
        "--ledger-ref",
        "main",
        "--action",
        "apply",
        "--plan-id",
        fresh_plan_id,
        "--reason",
        "Reviewed mixed layout",
    )
    assert apply_exit == 0, output
    assert apply_payload["result"]["result"]["status"] == "complete"
    assert not (paths.tasks_dir / "task-0001").exists()
    assert (paths.tasks_dir / native_uuid / "task.md").read_bytes() == native_before
    after_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    assert after_inventory == before_inventory


def test_migrate_plan_and_recover_canonicalizes_valid_legacy_tombstones(
    tmp_path: Path,
) -> None:

    root, paths = _canonical_cli_project(tmp_path / "project")
    legacy_tombstone = paths.ledger_dir / "tombstones" / "task-0007.toml"
    legacy_tombstone.parent.mkdir(parents=True, exist_ok=True)
    legacy_tombstone.write_text(
        'schema_version = 1\nobject_type = "task_id_tombstone"\n'
        'id = "task-0007"\nreason = "deleted by user"\n'
        'created_at = "2025-01-07T10:00:00+00:00"\n',
        encoding="utf-8",
    )
    before_files = _file_snapshot(paths)
    before_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )

    plan_exit, plan_payload, _ = _invoke_migrate_json(root, "plan")
    assert plan_exit == 0
    migration = plan_payload["result"]
    assert isinstance(migration, dict)
    internal = migration["target"]["internal_layout"]
    assert isinstance(internal, dict)
    recovery_plan = internal["ledgers"][0]["recovery_plan"]
    assert recovery_plan["recovery_kind"] == "legacy_tombstone_canonicalization"
    assert migration["issues"][0]["code"] == "TASK_DIRECTORY_LEGACY_TOMBSTONE_DRIFT"
    assert _file_snapshot(paths) == before_files

    stale_apply_exit, stale_apply_payload, _ = _invoke_migrate_json(root, "apply")
    assert stale_apply_exit != 0
    assert (
        stale_apply_payload["error"]["code"]
        == "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
    )
    assert _file_snapshot(paths) == before_files

    read_exit, read_payload, _ = _invoke_migrate_json(
        root, "recover", "--ledger-ref", "main"
    )
    assert read_exit == 0
    plan_id = read_payload["result"]["plan_id"]
    apply_exit, apply_payload, output = _invoke_migrate_json(
        root,
        "recover",
        "--ledger-ref",
        "main",
        "--action",
        "apply",
        "--plan-id",
        plan_id,
        "--reason",
        "Reviewed tombstone drift",
    )
    assert apply_exit == 0, output
    result = apply_payload["result"]["result"]
    assert result["status"] == "applied"
    assert not legacy_tombstone.exists()
    canonical_paths = tuple((paths.ledger_dir / "tombstones").glob("*.toml"))
    assert len(canonical_paths) == 1
    canonical = tomllib.loads(canonical_paths[0].read_text(encoding="utf-8"))
    assert canonical["schema_version"] == 2
    assert canonical["legacy_task_id"] == "task-0007"
    after_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    assert after_inventory == before_inventory


def test_doctor_schema_suggests_reviewed_mixed_recovery_command(
    tmp_path: Path,
) -> None:
    from taskledger.services.doctor import inspect_schema

    root, paths = _canonical_cli_project(tmp_path / "doctor-mixed-recovery")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    _add_native_uuid_task(paths, "0190a5e0-0000-7000-8000-000000000001")
    write_storage_meta(root, StorageMeta(storage_layout_version=6))

    result = inspect_schema(root)
    diagnostic = next(
        item
        for item in result["diagnostics"]
        if item["code"] == "TASK_DIRECTORY_MIXED_LAYOUT_JOURNAL_MISSING"
    )

    assert result["healthy"] is False
    remediation = diagnostic["remediation"]
    assert "Run `taskledger migrate plan` and review its actions." in remediation
    assert any(
        "taskledger migrate recover --ledger-ref main --action apply --plan-id "
        in command
        for command in remediation
    )


def test_doctor_schema_reports_mixed_layout_identity_collision(
    tmp_path: Path,
) -> None:
    from taskledger.services.doctor import inspect_schema

    root, paths = _canonical_cli_project(tmp_path / "doctor-mixed-collision")
    created_at = "2025-01-01T10:00:00+00:00"
    _add_task(paths, "task-0001", created_at)
    collision_uuid = str(
        deterministic_legacy_task_uuid(
            project_uuid=load_project_context(root).project_uuid,
            ledger_ref="main",
            legacy_task_id="task-0001",
            created_at=created_at,
        )
    )
    _add_native_uuid_task(paths, collision_uuid)
    write_storage_meta(root, StorageMeta(storage_layout_version=6))

    result = inspect_schema(root)
    diagnostic = next(
        item
        for item in result["diagnostics"]
        if item["code"] == "TASK_DIRECTORY_RECOVERY_COLLISION"
    )

    assert result["healthy"] is False
    assert "Resolve the reported blocker" in diagnostic["remediation"][-1]
    internal_layout = result["internal_layout"]
    assert internal_layout["ledgers"][0]["recovery_plan"]["apply_safe"] is False


def test_top_level_doctor_aggregates_schema_layout_without_recursing(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.services.doctor import inspect_project
    from taskledger.services.doctor_checks import schema_inspection

    root, paths = _canonical_cli_project(tmp_path / "doctor-top-level-layout")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    _add_native_uuid_task(paths, "0190a5e0-0000-7000-8000-000000000001")
    write_storage_meta(root, StorageMeta(storage_layout_version=6))

    def reject_recursive_project_inspection(*_args, **_kwargs):
        raise AssertionError("schema aggregation must not recurse into project doctor")

    monkeypatch.setattr(
        schema_inspection, "inspect_project", reject_recursive_project_inspection
    )
    result = inspect_project(root)

    assert result["healthy"] is False
    schema_health = result["schema_health"]
    assert schema_health["healthy"] is False
    assert schema_health["internal_layout"]["mixed_ledgers"] == ["main"]
    assert any(
        item["code"] == "TASK_DIRECTORY_MIXED_LAYOUT_JOURNAL_MISSING"
        for item in result["diagnostics"]
    )
    assert any(
        "taskledger migrate recover --ledger-ref main --action apply --plan-id " in hint
        for hint in result["repair_hints"]
    )


def test_task_create_reconciles_proven_mixed_layout_before_allocation(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.task_layout import inspect_task_directory_layout

    root, paths = _mixed_layout_fixture(tmp_path, ("task-0001", "task-0003"))
    native_path = _set_native_parent_relation(paths)

    created = create_task(
        root,
        title="Created after recovery",
        description="",
        slug="after-recovery",
    )

    assert created.id not in {"task-0001", "task-0002", "task-0003"}
    assert not (paths.tasks_dir / "task-0001").exists()
    assert not (paths.tasks_dir / "task-0003").exists()
    assert not any(path.name.startswith("task-") for path in paths.tasks_dir.iterdir())
    assert inspect_task_directory_layout(root).current is True
    inventory = scan_task_identity_inventory(paths)
    native_metadata, _ = read_markdown_front_matter(native_path)
    parent = next(item for item in inventory.entries if item.task_id == "task-0001")
    assert native_metadata["parent_task_id"] == "task-0001"
    assert native_metadata["parent_task_uuid"] == str(parent.task_uuid)
    created_identity = next(
        item for item in inventory.entries if item.task_id == created.id
    )
    assert created_identity.state == "live"
    assert created_identity.path.is_dir()


def test_task_create_reconciles_valid_legacy_tombstone_drift(
    tmp_path: Path,
) -> None:

    root, paths = _canonical_cli_project(tmp_path / "create-tombstone-recovery")
    legacy_tombstone = paths.ledger_dir / "tombstones" / "task-0007.toml"
    legacy_tombstone.parent.mkdir(parents=True, exist_ok=True)
    legacy_tombstone.write_text(
        'schema_version = 1\nobject_type = "task_id_tombstone"\n'
        'id = "task-0007"\nreason = "deleted by user"\n'
        'created_at = "2025-01-07T10:00:00+00:00"\n',
        encoding="utf-8",
    )

    created = create_task(
        root,
        title="Created after tombstone recovery",
        description="",
        slug="after-tombstone-recovery",
    )

    assert created.id != "task-0007"
    assert not legacy_tombstone.exists()
    canonical_paths = tuple((paths.ledger_dir / "tombstones").glob("*.toml"))
    canonical_documents = [
        tomllib.loads(path.read_text(encoding="utf-8")) for path in canonical_paths
    ]
    assert all(item["schema_version"] == 2 for item in canonical_documents)
    canonical = next(
        item
        for item in canonical_documents
        if item.get("legacy_task_id") == "task-0007"
    )
    assert canonical["legacy_task_id"] == "task-0007"
    assert any(
        item.task_id == created.id
        for item in scan_task_identity_inventory(paths).entries
    )
