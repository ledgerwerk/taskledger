from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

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
    resolve_task,
    resolve_taskledger_paths,
    save_task,
    taskledger_paths_for_ledger_ref,
)

PROJECT_UUID = "d1fb158a-6755-4b26-8fbe-aef47f5a6d3a"


def _invoke_cli(root: Path, *args: str):
    from typer.testing import CliRunner

    from taskledger.cli import app

    return CliRunner().invoke(app, ["--root", str(root), *args])


def _legacy_project(
    root: Path, *, project_uuid: str = PROJECT_UUID
) -> tuple[Path, TaskledgerStoragePaths]:
    root.mkdir(parents=True, exist_ok=True)
    init_canonical_project_state(
        root,
        project_uuid=project_uuid,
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

    root, paths = _legacy_project(tmp_path / "project", project_uuid=str(uuid4()))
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


def _completed_receipt_reuse_fixture(
    tmp_path: Path,
    *,
    alias: str = "task-0001",
    stale_copy: bool = False,
    canonical_cli: bool = False,
) -> tuple[
    Path,
    TaskledgerStoragePaths,
    bytes,
    str,
    str,
    tuple[tuple[str, str, str, str | None], ...],
    Path,
]:
    import json
    from dataclasses import replace
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )

    if canonical_cli:
        root, paths = _canonical_cli_project(tmp_path / "project")
        write_storage_meta(root, StorageMeta(storage_layout_version=5))
        _add_task(paths, alias, "2025-01-01T10:00:00+00:00")
    else:
        root, paths = _legacy_project(tmp_path / "project")
        _add_task(paths, alias, "2025-01-01T10:00:00+00:00")
    _migrate(root)
    runtime_root = tmp_path / "runtime"
    indexes_dir = tmp_path / "indexes"
    paths = replace(
        paths,
        runtime_root=runtime_root,
        events_dir=tmp_path / "events",
        indexes_dir=indexes_dir,
        active_task_path=runtime_root / "checkouts" / "main" / "active-task.yaml",
        actor_path=runtime_root / "actor.yaml",
        harness_path=runtime_root / "harness.yaml",
        active_locks_index_path=indexes_dir / "active_locks.json",
        dependencies_index_path=indexes_dir / "dependencies.json",
        introductions_index_path=indexes_dir / "introductions.json",
    )
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    receipt_bytes = receipt_path.read_bytes()
    receipt = json.loads(receipt_bytes)
    completed_at = datetime.fromisoformat(
        receipt["completed_at"].replace("Z", "+00:00")
    )
    owner = next(
        entry
        for entry in scan_task_identity_inventory(paths).entries
        if entry.legacy_task_id == alias
    )
    inventory_before = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    candidate_created_at = (completed_at + timedelta(days=1)).isoformat()
    _add_task(paths, alias, candidate_created_at)
    candidate_task_path = paths.tasks_dir / alias / "task.md"
    metadata, body = read_markdown_front_matter(candidate_task_path)
    metadata["slug"] = f"reused-{alias}"
    metadata["title"] = f"Reused task {alias}"
    write_markdown_front_matter(candidate_task_path, metadata, body)
    if stale_copy:
        candidate_task_path.write_bytes((owner.path / "task.md").read_bytes())
    return (
        root,
        paths,
        receipt_bytes,
        str(owner.task_uuid),
        owner.task_id,
        inventory_before,
        candidate_task_path,
    )


def _ttsforge_recovery_fixture(
    tmp_path: Path,
) -> tuple[Path, TaskledgerStoragePaths, TaskledgerStoragePaths, dict[str, Path]]:
    import json
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from taskledger.domain.event import TaskEvent
    from taskledger.storage.events import append_event
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )

    root = tmp_path / "ttsforge"
    root.mkdir(parents=True, exist_ok=True)
    init_canonical_project_state(
        root,
        project_uuid=str(uuid4()),
        external_root=f"../{root.parent.name}-{root.name}-ledger",
    )
    main_paths = resolve_taskledger_paths(root)
    write_storage_meta(root, StorageMeta(storage_layout_version=5))
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    for number in range(1, 46):
        created_at = (start + timedelta(days=number)).isoformat()
        _add_task(main_paths, f"task-{number:04d}", created_at)
    _migrate(root)

    for number in range(46, 55):
        task_uuid = f"0190a5e0-0000-7000-8000-{number:012d}"
        _add_native_uuid_task(
            main_paths,
            task_uuid,
            legacy_task_id=f"task-{number:04d}",
        )

    forked = _invoke_cli(root, "ledger", "fork", "ttsforge-desktop-api")
    assert forked.exit_code == 0, forked.output
    context = load_project_context(root, require_initialized=False)
    fork_paths = taskledger_paths_for_ledger_ref(context, "ttsforge-desktop-api")

    inventory = scan_task_identity_inventory(main_paths)
    historical_uuids = {
        entry.legacy_task_id: str(entry.task_uuid)
        for entry in inventory.entries
        if entry.legacy_task_id is not None and entry.task_uuid is not None
    }

    receipt_path = main_paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    receipt = json.loads(receipt_path.read_bytes())
    completed_at = datetime.fromisoformat(
        receipt["completed_at"].replace("Z", "+00:00")
    )
    candidate_paths: dict[str, Path] = {}
    candidates: dict[str, TaskRecord] = {}
    for number in range(1, 6):
        task_id = f"task-{number:04d}"
        created_at = (completed_at + timedelta(days=number)).isoformat()
        _add_task(main_paths, task_id, created_at)
        candidate_path = main_paths.tasks_dir / task_id / "task.md"
        metadata, body = read_markdown_front_matter(candidate_path)
        metadata["slug"] = f"ttsforge-reused-{task_id}"
        metadata["title"] = f"TTSForge reused {task_id}"
        write_markdown_front_matter(candidate_path, metadata, body)
        candidate_paths[task_id] = candidate_path
        candidates[task_id] = TaskRecord.from_dict(metadata)

    index_path = main_paths.indexes_dir / "tasks.json"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "object_type": "task_index",
                "ledger_ref": "main",
                "generated_at": "2025-01-01T00:00:00+00:00",
                "entries": [
                    {
                        "id": task_id,
                        "task_uuid": historical_uuids[task_id],
                        "path": f"tasks/{task_id}/task.md",
                    }
                    for task_id in candidate_paths
                ],
            }
        ),
        encoding="utf-8",
    )

    actor = ActorRef(actor_type="agent", actor_name="ttsforge-fixture")

    def append_task_event(
        task_id: str,
        event_id: str,
        timestamp: datetime,
        event_name: str,
        *,
        task_uuid: str | None = None,
        data: dict[str, str] | None = None,
    ) -> None:
        append_event(
            main_paths.events_dir,
            TaskEvent(
                event_id=event_id,
                ts=timestamp.isoformat(),
                event=event_name,
                task_id=task_id,
                actor=actor,
                task_uuid=task_uuid,
                data=data or {},
            ),
        )

    for number in range(1, 6):
        task_id = f"task-{number:04d}"
        candidate = candidates[task_id]
        created_at = datetime.fromisoformat(candidate.created_at.replace("Z", "+00:00"))
        if number == 1:
            append_task_event(
                task_id,
                "evt-ttsforge-before-candidate",
                created_at - timedelta(seconds=1),
                "task.updated",
            )
        if number in {1, 4, 5}:
            append_task_event(
                task_id,
                f"evt-ttsforge-created-{number}",
                created_at + timedelta(seconds=1),
                "task.created",
                data={"slug": candidate.slug, "title": candidate.title},
            )
        if number == 3:
            append_task_event(
                task_id,
                "evt-ttsforge-overlapping-created",
                created_at + timedelta(seconds=1),
                "task.created",
                data={"slug": "other-generation", "title": "Other generation"},
            )
        if number == 1:
            append_task_event(
                task_id,
                "evt-ttsforge-explicit-historical-owner",
                created_at + timedelta(seconds=2),
                "task.cancelled",
                task_uuid=historical_uuids[task_id],
            )
        append_task_event(
            task_id,
            f"evt-ttsforge-ambiguous-{number}",
            created_at + timedelta(seconds=3),
            "task.updated",
            data={"generation": "unresolved"},
        )

    _write_completed_reuse_active_state(main_paths, task_id="task-0005")
    return root, main_paths, fork_paths, candidate_paths


def _scoped_state_snapshot(paths: TaskledgerStoragePaths) -> dict[str, bytes]:
    snapshot: dict[str, bytes] = {}
    roots = (
        ("data", paths.ledger_dir),
        ("events", paths.events_dir),
        ("indexes", paths.indexes_dir),
    )
    for label, root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.is_file():
                snapshot[f"{label}/{path.relative_to(root).as_posix()}"] = (
                    path.read_bytes()
                )
    if paths.active_task_path.is_file():
        snapshot["active-task.yaml"] = paths.active_task_path.read_bytes()
    return snapshot


def _write_completed_reuse_requirement(
    candidate_task_path: Path, requirement: DependencyRequirement
) -> Path:
    requirement_path = candidate_task_path.parent / "requirements" / "req-0001.md"
    requirement_path.parent.mkdir(parents=True, exist_ok=True)
    write_markdown_front_matter(requirement_path, requirement.to_dict(), "")
    return requirement_path


def _write_completed_reuse_active_state(
    paths: TaskledgerStoragePaths, *, task_id: str, task_uuid: str | None = None
) -> bytes:
    from taskledger.domain.active_state import ActiveTaskState
    from taskledger.storage.yaml_store import write_yaml_object

    paths.active_task_path.parent.mkdir(parents=True, exist_ok=True)
    write_yaml_object(
        paths.active_task_path,
        ActiveTaskState(task_id=task_id, task_uuid=task_uuid).to_dict(),
    )
    return paths.active_task_path.read_bytes()


def _append_completed_reuse_events(
    paths: TaskledgerStoragePaths,
    historical_uuid: str,
    candidate_task_path: Path,
    *,
    include_ambiguous: bool = False,
) -> dict[str, bytes]:
    from datetime import datetime, timedelta

    from taskledger.domain.event import TaskEvent
    from taskledger.storage.events import append_event
    from taskledger.storage.frontmatter import read_markdown_front_matter

    candidate_metadata, _ = read_markdown_front_matter(candidate_task_path)
    candidate = TaskRecord.from_dict(candidate_metadata)
    created_at = datetime.fromisoformat(candidate.created_at.replace("Z", "+00:00"))
    actor = ActorRef(actor_type="agent", actor_name="event-fixture")
    events = [
        TaskEvent(
            event_id="evt-reuse-before-candidate",
            ts=(created_at - timedelta(seconds=1)).isoformat(),
            event="task.updated",
            task_id=candidate.id,
            actor=actor,
            data={"status": "historical-before"},
        ),
        TaskEvent(
            event_id="evt-reuse-candidate-created",
            ts=(created_at + timedelta(seconds=1)).isoformat(),
            event="task.created",
            task_id=candidate.id,
            actor=actor,
            data={"slug": candidate.slug, "title": candidate.title},
        ),
        TaskEvent(
            event_id="evt-reuse-explicit-owner",
            ts=(created_at + timedelta(seconds=2)).isoformat(),
            event="task.cancelled",
            task_id=candidate.id,
            actor=actor,
            task_uuid=historical_uuid,
            data={"status": "historical-explicit"},
        ),
    ]
    if include_ambiguous:
        events.append(
            TaskEvent(
                event_id="evt-reuse-ambiguous",
                ts=(created_at + timedelta(seconds=3)).isoformat(),
                event="task.updated",
                task_id=candidate.id,
                actor=actor,
                data={"status": "ambiguous"},
            )
        )
    for event in events:
        append_event(paths.events_dir, event)
    return {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in sorted(paths.events_dir.glob("*.ndjson"))
    }


def test_clean_ledger_writes_are_isolated_from_blocked_main_recovery(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, main_paths, fork_paths, _candidate_paths = _ttsforge_recovery_fixture(
        tmp_path
    )
    recovery_before = plan_mixed_layout_recovery(main_paths)
    assert len(recovery_before.task_reallocations) == 5
    assert len(recovery_before.inventory_before) == 54
    assert len(recovery_before.inventory_after) == 59
    assert len(recovery_before.event_attributions) == 5
    unresolved_ids = [
        str(item["event_id"]) for item in recovery_before.unresolved_event_attributions
    ]
    assert unresolved_ids == [
        "evt-ttsforge-ambiguous-1",
        "evt-ttsforge-ambiguous-2",
        "evt-ttsforge-ambiguous-3",
        "evt-ttsforge-ambiguous-4",
        "evt-ttsforge-ambiguous-5",
        "evt-ttsforge-overlapping-created",
    ]
    event_blocker = next(
        item
        for item in recovery_before.blockers
        if item["code"] == "TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS"
    )
    event_details = event_blocker["details"]
    assert isinstance(event_details, dict)
    assert event_details["event_ids"] == unresolved_ids
    human = _invoke_cli(root, "migrate", "recover", "--ledger-ref", "main")
    assert human.exit_code == 0, human.output
    assert "Unresolved events: 6" in human.output
    assert (
        "Affected aliases: task-0001, task-0002, task-0003, task-0004, task-0005"
        in human.output
    )
    assert "TTSForge reused task-0001" in human.output
    assert "Unresolved event groups:" in human.output
    assert "Event attributions" in human.output
    assert "Automatic: 5" in human.output
    assert "--write-event-map-template" in human.output
    assert "--event-map ./taskledger-event-map.yaml" in human.output
    assert recovery_before.apply_safe is False
    assert recovery_before.plan_id
    main_before = _scoped_state_snapshot(main_paths)
    assert not tuple(fork_paths.tasks_dir.glob("*"))
    assert not tuple(fork_paths.events_dir.glob("*.ndjson"))
    assert not fork_paths.active_task_path.exists()

    switched = _invoke_cli(root, "ledger", "switch", "ttsforge-desktop-api")
    assert switched.exit_code == 0, switched.output
    status = _invoke_cli(root, "ledger", "status")
    assert status.exit_code == 0, status.output
    assert "task-0001" in status.output

    created = _invoke_cli(root, "task", "create", "Clean ledger task")
    assert created.exit_code == 0, created.output
    assert "task-0001" in created.output

    recovery_after = plan_mixed_layout_recovery(main_paths)
    assert recovery_after.plan_id == recovery_before.plan_id
    assert _scoped_state_snapshot(main_paths) == main_before

    switched = _invoke_cli(root, "ledger", "switch", "main")
    assert switched.exit_code == 0, switched.output
    blocked = _invoke_cli(root, "task", "create", "Main must remain blocked")
    assert blocked.exit_code != 0
    assert "selected ledger 'main'" in blocked.output
    assert _scoped_state_snapshot(main_paths) == main_before
    assert plan_mixed_layout_recovery(main_paths).plan_id == recovery_before.plan_id


def test_old_project_layout_still_blocks_selected_ledger_writes(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from taskledger.storage.meta import read_storage_meta, write_storage_meta

    root, _main_paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(
        tmp_path
    )
    switched = _invoke_cli(root, "ledger", "switch", "ttsforge-desktop-api")
    assert switched.exit_code == 0, switched.output

    meta = read_storage_meta(root)
    assert meta is not None
    write_storage_meta(root, replace(meta, storage_layout_version=5))
    blocked = _invoke_cli(root, "task", "create", "Old project layout")
    assert blocked.exit_code != 0
    assert "requires explicit recovery" in blocked.output


def _event_map_entries(
    unresolved_events: tuple[dict[str, object], ...],
    *,
    generations: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for event in unresolved_events:
        event_id = str(event["event_id"])
        generation = (generations or {}).get(event_id, "later")
        candidates = event.get("candidates")
        assert isinstance(candidates, list)
        candidate = next(
            item
            for item in candidates
            if isinstance(item, dict) and item.get("generation") == generation
        )
        source_path = candidate.get("source_path")
        source_fingerprint = candidate.get("source_fingerprint")
        assert isinstance(source_path, str)
        assert isinstance(source_fingerprint, str)
        entries.append(
            {
                "event_id": event_id,
                "source_path": source_path,
                "source_fingerprint": source_fingerprint,
            }
        )
    return entries


def _write_event_map(path: Path, ledger_ref: str, entries: list[dict[str, str]]) -> str:
    import json

    contents = (
        json.dumps(
            {"schema_version": 1, "ledger_ref": ledger_ref, "mappings": entries},
            indent=2,
        )
        + "\n"
    )
    path.write_text(contents, encoding="utf-8")
    return contents


def _write_event_map_v2(
    path: Path,
    ledger_ref: str,
    batches: list[dict[str, object]],
    mappings: list[dict[str, object]] | None = None,
) -> None:
    import json

    contents = json.dumps(
        {
            "schema_version": 2,
            "ledger_ref": ledger_ref,
            "batches": batches,
            "mappings": mappings or [],
        },
        indent=2,
    )
    path.write_text(contents + "\n", encoding="utf-8")


def test_recovery_backup_excludes_only_held_coordination_locks(tmp_path: Path) -> None:
    from taskledger.storage.mixed_layout_backup import _recovery_backup_sources

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    lock_names = (
        ".task-directory-uuidv7-migration.lock",
        ".task-identity-allocation.lock",
    )
    for name in lock_names:
        (paths.ledger_dir / name).write_bytes(b"")
    other = paths.ledger_dir / "other.lock"
    other.write_bytes(b"data")

    _, _, files, _ = _recovery_backup_sources(paths)
    sources = {item["source"] for item in files}
    assert str(other) in sources
    assert all(str(paths.ledger_dir / name) not in sources for name in lock_names)


def test_active_task_ambiguity_lists_candidate_evidence_without_rebinding(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    plan = plan_mixed_layout_recovery(paths)
    blocker = next(
        item
        for item in plan.blockers
        if item["code"] == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS"
    )
    details = blocker["details"]
    assert isinstance(details, dict)
    candidates = details["candidates"]
    assert isinstance(candidates, list)
    assert [item["generation"] for item in candidates] == ["historical", "later"]
    for candidate in candidates:
        assert candidate["task_uuid"]
        assert candidate["task_id"]
        assert candidate["title"]
        assert candidate["status_stage"]
        assert candidate["created_at"]
        assert candidate["updated_at"]
        assert candidate["path"]
    assert plan.active_task_decision is None

    human = _invoke_cli(root, "migrate", "recover", "--ledger-ref", "main")
    assert human.exit_code == 0, human.output
    assert "Historical candidate:" in human.output
    assert "Later candidate:" in human.output
    for candidate in candidates:
        assert str(candidate["title"]) in human.output
        assert str(candidate["status_stage"]) in human.output
        assert str(candidate["created_at"]) in human.output
        assert str(candidate["updated_at"]) in human.output
    assert "--active-task-rebind <proposed-UUIDv7>" in human.output
    assert "Decision: rebind" not in human.output


def test_reviewed_event_map_resolves_unresolved_events_and_hashes_decisions(
    tmp_path: Path,
) -> None:
    import hashlib

    from taskledger.storage.migrations import recover_task_directory_layout
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    generations = {
        str(initial.unresolved_event_attributions[0]["event_id"]): "historical"
    }
    entries = _event_map_entries(
        initial.unresolved_event_attributions, generations=generations
    )
    map_path = tmp_path / "event-map.yaml"
    contents = _write_event_map(map_path, paths.ledger_ref, entries)

    reviewed = plan_mixed_layout_recovery(paths, event_map_path=map_path)
    assert reviewed.event_mapping is not None
    assert reviewed.event_mapping["schema_version"] == 1
    assert (
        reviewed.event_mapping["content_sha256"]
        == hashlib.sha256(map_path.read_bytes()).hexdigest()
    )
    assert len(reviewed.event_mapping["normalized_mappings"]) == 6
    assert reviewed.unresolved_event_attributions == ()
    assert len(reviewed.event_attributions) == 11
    reviewed_rows = [
        row
        for row in reviewed.event_attributions
        if row.get("basis") == "operator_reviewed_mapping"
    ]
    assert len(reviewed_rows) == 6
    assert all(
        row["event_map_sha256"] == reviewed.event_mapping["content_sha256"]
        for row in reviewed_rows
    )
    action_by_alias = {
        str(action["old_alias"]): action for action in initial.task_reallocations
    }
    unresolved_by_id = {
        str(item["event_id"]): item for item in initial.unresolved_event_attributions
    }
    for row in reviewed_rows:
        event = unresolved_by_id[str(row["event_id"])]
        candidates = event["candidates"]
        assert isinstance(candidates, list)
        source = next(
            candidate
            for candidate in candidates
            if candidate["source_path"] == row["source_path"]
        )
        action = action_by_alias[str(row["source_legacy_task_id"])]
        owner_key = (
            "historical_owner" if source["generation"] == "historical" else "proposed"
        )
        owner = action[owner_key]
        assert row["resolved_task_uuid"] == owner["task_uuid"]
        assert row["resolved_task_id"] == owner["task_id"]
    assert not any(
        blocker["code"] == "TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS"
        for blocker in reviewed.blockers
    )
    assert reviewed.apply_safe is False
    assert reviewed.plan_id != initial.plan_id
    human = _invoke_cli(
        root,
        "migrate",
        "recover",
        "--ledger-ref",
        "main",
        "--event-map",
        str(map_path),
    )
    assert human.exit_code == 0, human.output
    assert "Operator-reviewed: 6" in human.output
    assert "Event map SHA256:" in human.output
    assert "tasks/task-0001" in human.output

    unchanged = plan_mixed_layout_recovery(paths, event_map_path=map_path)
    assert unchanged.plan_id == reviewed.plan_id
    with pytest.raises(LaunchError, match="proof is blocked") as blocked:
        recover_task_directory_layout(
            root,
            action="apply",
            plan_id=reviewed.plan_id,
            reason="Verify event-map apply-time recomputation.",
            ledger_ref=paths.ledger_ref,
            event_map=map_path,
        )
    assert blocked.value.code == "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
    map_path.write_text(contents + "# reviewer note\n", encoding="utf-8")
    edited = plan_mixed_layout_recovery(paths, event_map_path=map_path)
    assert edited.plan_id != reviewed.plan_id


def test_event_map_v2_expands_groups_into_durable_event_receipts(
    tmp_path: Path,
) -> None:
    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
        persist_event_attribution_history,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    group = initial.unresolved_event_groups[0]
    candidates = group["candidates"]
    assert isinstance(candidates, list)
    later = next(
        item
        for item in candidates
        if isinstance(item, dict) and item.get("generation") == "later"
    )
    batch = {
        "group_id": group["group_id"],
        "source_path": later["source_path"],
        "source_fingerprint": later["source_fingerprint"],
        "event_count": group["event_count"],
        "event_ids_sha256": group["event_ids_sha256"],
    }
    map_path = tmp_path / "event-map-v2.yaml"
    _write_event_map_v2(map_path, paths.ledger_ref, [batch])

    reviewed = plan_mixed_layout_recovery(paths, event_map_path=map_path)

    assert reviewed.event_mapping is not None
    assert reviewed.event_mapping["schema_version"] == 2
    event_ids = set(group["event_ids"])
    reviewed_rows = [
        row for row in reviewed.event_attributions if row.get("event_id") in event_ids
    ]
    assert len(reviewed_rows) == group["event_count"]
    assert all(row["basis"] == "operator_reviewed_mapping" for row in reviewed_rows)
    assert all(row["event_map_schema_version"] == 2 for row in reviewed_rows)
    assert all(
        row["event_map_sha256"] == reviewed.event_mapping["content_sha256"]
        for row in reviewed_rows
    )
    assert not event_ids.intersection(
        {str(row["event_id"]) for row in reviewed.unresolved_event_attributions}
    )

    history_path = persist_event_attribution_history(
        paths,
        {
            "event_attributions": reviewed_rows,
            "transaction_id": "0190a5e0-0000-7000-8000-000000000001",
            "plan_id": reviewed.plan_id,
            "completed_at": "2025-01-01T00:00:00+00:00",
            "prior_receipt": {"sha256": "a" * 64},
        },
    )
    assert history_path is not None
    history = load_event_identity_attributions(paths)
    assert event_ids.issubset(history)


def test_event_map_v2_rejects_stale_groups_and_duplicate_coverage(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.errors import LaunchError
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    group = initial.unresolved_event_groups[0]
    candidates = group["candidates"]
    assert isinstance(candidates, list)
    later = next(
        item
        for item in candidates
        if isinstance(item, dict) and item.get("generation") == "later"
    )
    batch = {
        "group_id": group["group_id"],
        "source_path": later["source_path"],
        "source_fingerprint": later["source_fingerprint"],
        "event_count": group["event_count"],
        "event_ids_sha256": group["event_ids_sha256"],
    }
    stale_map = tmp_path / "stale-event-map-v2.yaml"
    _write_event_map_v2(stale_map, paths.ledger_ref, [batch])
    last_time = datetime.fromisoformat(
        str(group["last_timestamp"]).replace("Z", "+00:00")
    )
    _append_test_task_event(
        paths,
        str(group["stored_task_id"]),
        "evt-v2-stale-group-extension",
        (last_time + timedelta(seconds=1)).isoformat(),
        "change.logged",
    )
    with pytest.raises(LaunchError, match="stale or unknown"):
        plan_mixed_layout_recovery(paths, event_map_path=stale_map)

    _root, duplicate_paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(
        tmp_path / "duplicate"
    )
    duplicate_initial = plan_mixed_layout_recovery(duplicate_paths)
    duplicate_group = duplicate_initial.unresolved_event_groups[0]
    duplicate_candidates = duplicate_group["candidates"]
    assert isinstance(duplicate_candidates, list)
    duplicate_later = next(
        item
        for item in duplicate_candidates
        if isinstance(item, dict) and item.get("generation") == "later"
    )
    duplicate_batch = {
        "group_id": duplicate_group["group_id"],
        "source_path": duplicate_later["source_path"],
        "source_fingerprint": duplicate_later["source_fingerprint"],
        "event_count": duplicate_group["event_count"],
        "event_ids_sha256": duplicate_group["event_ids_sha256"],
    }
    event_id = str(duplicate_group["event_ids"][0])
    mapping = {
        "event_id": event_id,
        "source_path": duplicate_later["source_path"],
        "source_fingerprint": duplicate_later["source_fingerprint"],
    }
    duplicate_map = tmp_path / "duplicate-event-map-v2.yaml"
    _write_event_map_v2(
        duplicate_map,
        duplicate_paths.ledger_ref,
        [duplicate_batch],
        [mapping],
    )
    with pytest.raises(LaunchError, match="covers an event more than once"):
        plan_mixed_layout_recovery(duplicate_paths, event_map_path=duplicate_map)


def test_incomplete_reviewed_event_map_leaves_unmapped_events_blocked(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    entries = _event_map_entries(initial.unresolved_event_attributions)[:1]
    map_path = tmp_path / "partial-event-map.yaml"
    _write_event_map(map_path, paths.ledger_ref, entries)

    reviewed = plan_mixed_layout_recovery(paths, event_map_path=map_path)
    assert len(reviewed.unresolved_event_attributions) == 5
    assert len(reviewed.event_attributions) == 6
    blocker = next(
        item
        for item in reviewed.blockers
        if item["code"] == "TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS"
    )
    details = blocker["details"]
    assert isinstance(details, dict)
    assert details["event_ids"] == [
        item["event_id"] for item in initial.unresolved_event_attributions[1:]
    ]


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("duplicate", "repeats event ID"),
        ("unknown", "unknown event"),
        ("wrong_ledger", "ledger_ref does not match"),
        ("stale_fingerprint", "stale source fingerprint"),
        ("missing_generation", "select exactly one source generation"),
        ("explicit_override", "cannot override"),
    ],
)
def test_reviewed_event_map_rejects_invalid_or_overriding_mappings(
    tmp_path: Path, case: str, message: str
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    entries = _event_map_entries(initial.unresolved_event_attributions)
    if case == "duplicate":
        entries.append(dict(entries[0]))
    elif case == "unknown":
        entries[0]["event_id"] = "evt-not-in-ledger"
    elif case == "wrong_ledger":
        pass
    elif case == "stale_fingerprint":
        entries[0]["source_fingerprint"] = "0" * 64
    elif case == "missing_generation":
        entries[0]["source_path"] = "tasks/not-a-generation"
    elif case == "explicit_override":
        explicit = next(
            row
            for row in initial.event_attributions
            if row.get("basis") == "explicit_uuid"
        )
        entries[0]["event_id"] = str(explicit["event_id"])
    map_path = tmp_path / "invalid-event-map.yaml"
    ledger_ref = "not-main" if case == "wrong_ledger" else paths.ledger_ref
    _write_event_map(map_path, ledger_ref, entries)

    with pytest.raises(LaunchError, match=message):
        plan_mixed_layout_recovery(paths, event_map_path=map_path)


def test_reviewed_event_map_cannot_override_durable_event_history() -> None:
    from taskledger.storage.event_map import EventMapDecision, ReviewedEventMap
    from taskledger.storage.mixed_layout_events import _resolve_reviewed_event_map

    event_id = "evt-already-attributed"
    reviewed_map = ReviewedEventMap(
        schema_version=1,
        ledger_ref="main",
        content_sha256="a" * 64,
        mappings=(
            EventMapDecision(
                event_id=event_id,
                source_path="tasks/task-0001",
                source_fingerprint="b" * 64,
            ),
        ),
    )
    with pytest.raises(LaunchError, match="existing durable event history") as error:
        _resolve_reviewed_event_map(
            reviewed_map,
            by_alias={},
            existing_history={
                event_id: {"task_uuid": "0190a5e0-0000-7000-8000-000000000001"}
            },
            attributions=[],
            unresolved=[],
            known_event_ids={event_id},
            affected_event_ids={event_id},
        )
    assert error.value.code == "TASKLEDGER_EVENT_MAP_INVALID"


def test_reviewed_event_map_fingerprints_task_and_event_sources(tmp_path: Path) -> None:
    from taskledger.domain.event import TaskEvent
    from taskledger.storage.events import append_event
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    entries = _event_map_entries(initial.unresolved_event_attributions)
    map_path = tmp_path / "event-map.yaml"
    _write_event_map(map_path, paths.ledger_ref, entries)
    reviewed = plan_mixed_layout_recovery(paths, event_map_path=map_path)

    source_file = paths.ledger_dir / entries[0]["source_path"] / "task.md"
    source_before = source_file.read_bytes()
    source_file.write_bytes(source_before + b"\n")
    with pytest.raises(LaunchError, match="stale source fingerprint"):
        plan_mixed_layout_recovery(paths, event_map_path=map_path)
    source_file.write_bytes(source_before)
    assert (
        plan_mixed_layout_recovery(paths, event_map_path=map_path).plan_id
        == reviewed.plan_id
    )

    append_event(
        paths.events_dir,
        TaskEvent(
            event_id="evt-review-map-plan-fingerprint",
            ts="2026-03-04T05:06:07+00:00",
            event="project.updated",
            task_id="*",
            actor=ActorRef(actor_type="agent", actor_name="map-fingerprint-test"),
        ),
    )
    after_event = plan_mixed_layout_recovery(paths, event_map_path=map_path)
    assert after_event.plan_id != reviewed.plan_id


def test_event_map_template_is_read_only_for_the_selected_ledger(
    tmp_path: Path,
) -> None:

    from taskledger.storage.event_map import load_reviewed_event_map

    root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    before = _scoped_state_snapshot(paths)
    template_path = tmp_path / "taskledger-event-map.yaml"
    exit_code, payload, output = _invoke_migrate_json(
        root,
        "recover",
        "--ledger-ref",
        "main",
        "--write-event-map-template",
        str(template_path),
    )
    assert exit_code == 0, output
    result = payload["result"]
    assert isinstance(result, dict)
    assert result["kind"] == "task_event_map_template"
    assert len(result["event_ids"]) == 6
    assert result["event_group_ids"]
    template = template_path.read_text(encoding="utf-8")
    assert "candidate historical:" in template
    assert "candidate later:" in template
    assert _scoped_state_snapshot(paths) == before
    with pytest.raises(LaunchError, match="invalid batch"):
        load_reviewed_event_map(template_path, ledger_ref="main")


def test_reviewed_event_map_durable_receipt_uses_history_schema_v2(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
        persist_event_attribution_history,
    )

    _root, paths = _canonical_cli_project(tmp_path / "project")
    paths.ledger_dir.mkdir(parents=True, exist_ok=True)
    journal = {
        "transaction_id": "0190a5e0-0000-7000-8000-000000000001",
        "plan_id": "a" * 64,
        "completed_at": "2026-01-02T03:04:05+00:00",
        "prior_receipt": {"sha256": "b" * 64},
        "event_attributions": [
            {
                "event_id": "evt-reviewed-receipt",
                "resolved_task_uuid": "0190a5e0-0000-7000-8000-000000000002",
                "resolved_task_id": "task-0002",
                "source_legacy_task_id": "task-0001",
                "basis": "operator_reviewed_mapping",
                "source_path": "tasks/task-0001",
                "source_fingerprint": "c" * 64,
                "event_map_sha256": "d" * 64,
                "event_map_schema_version": 1,
            }
        ],
    }

    history_path = persist_event_attribution_history(paths, journal)
    assert history_path is not None
    history = json.loads(history_path.read_text(encoding="utf-8"))
    assert history["schema_version"] == 2
    mapping = history["mappings"][0]
    assert mapping["basis"] == "operator_reviewed_mapping"
    assert mapping["source_path"] == "tasks/task-0001"
    assert mapping["event_map_sha256"] == "d" * 64
    assert mapping["event_map_schema_version"] == 1
    loaded = load_event_identity_attributions(paths)
    assert (
        loaded["evt-reviewed-receipt"]["task_uuid"]
        == journal["event_attributions"][0]["resolved_task_uuid"]
    )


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


def _interrupt_after_reallocation_move(monkeypatch):
    from taskledger.storage import task_directory_journal

    write_journal = task_directory_journal._write_journal

    def interrupt_after_move(path, journal) -> None:
        actions = journal.get("task_reallocations")
        if isinstance(actions, list) and any(
            isinstance(item, dict) and item.get("status") == "bundle_moved"
            for item in actions
        ):
            raise KeyboardInterrupt
        write_journal(path, journal)

    monkeypatch.setattr(task_directory_journal, "_write_journal", interrupt_after_move)
    return task_directory_journal, write_journal


def _file_snapshot(paths: TaskledgerStoragePaths) -> dict[str, bytes]:
    return {
        path.relative_to(paths.ledger_dir).as_posix(): path.read_bytes()
        for path in paths.ledger_dir.rglob("*")
        if path.is_file()
    }


def test_completed_receipt_reuse_plan_is_read_only_and_preserves_history(
    tmp_path: Path,
) -> None:
    from uuid import UUID

    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    (
        _root,
        paths,
        receipt_bytes,
        historical_uuid,
        historical_task_id,
        inventory_before,
        candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    before_files = _file_snapshot(paths)

    first = plan_mixed_layout_recovery(paths)
    second = plan_mixed_layout_recovery(paths)

    assert first.apply_safe is True
    assert first.recovery_mode == "completed_receipt_reallocation"
    assert first.plan_id == second.plan_id
    assert first.inventory_before == inventory_before
    assert len(first.task_reallocations) == 1
    action = first.task_reallocations[0]
    historical_owner = action["historical_owner"]
    proposed = action["proposed"]
    assert isinstance(historical_owner, dict)
    assert isinstance(proposed, dict)
    assert historical_owner["task_uuid"] == historical_uuid
    assert historical_owner["task_id"] == historical_task_id
    proposed_uuid = UUID(str(proposed["task_uuid"]))
    assert proposed_uuid.version == 7
    assert proposed_uuid > max(UUID(row[1]) for row in inventory_before)
    assert proposed["task_id"] == first.inventory_after[-1][0]
    assert first.prior_receipt == {
        "path": "task-directory-migration-v5-to-v6.json",
        "sha256": __import__("hashlib").sha256(receipt_bytes).hexdigest(),
        "schema_version": 1,
        "completed_at": first.prior_receipt["completed_at"],
        "task_renames": first.prior_receipt["task_renames"],
    }
    assert candidate_task_path.is_file()
    assert _file_snapshot(paths) == before_files
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert receipt_path.read_bytes() == receipt_bytes


def test_completed_receipt_claim_ordinal_is_reserved_during_reallocation(
    tmp_path: Path,
) -> None:
    from taskledger.ids import TASK_ID_FORMAT
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    (
        _root,
        paths,
        _receipt,
        historical_uuid,
        _historical_task_id,
        _inventory,
        _candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path, alias="task-0100")
    plan = plan_mixed_layout_recovery(paths)
    claim = next(
        item
        for item in plan.receipt_identity_claims
        if item["legacy_task_id"] == "task-0100"
    )
    assert claim["task_uuid"] == historical_uuid
    assert claim["source_present"] is True
    assert len(plan.receipt_identity_claims) == 100
    allocation = plan.task_reallocations[0]["proposed"]
    assert isinstance(allocation, dict)
    assert TASK_ID_FORMAT.parse_parts(str(allocation["task_id"])).number > 100


def test_reallocation_relation_with_explicit_uuid_remains_stable(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    (
        _root,
        paths,
        _receipt,
        historical_uuid,
        historical_task_id,
        _inventory,
        candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    metadata, body = read_markdown_front_matter(candidate_task_path)
    metadata["parent_task_id"] = historical_task_id
    metadata["parent_task_uuid"] = historical_uuid
    write_markdown_front_matter(candidate_task_path, metadata, body)
    before = _file_snapshot(paths)

    plan = plan_mixed_layout_recovery(paths)

    relation = next(
        item
        for item in plan.relationship_references
        if item["field"] == "parent_task_uuid"
        and str(item["path"]).endswith("/task.md")
    )
    assert plan.apply_safe is True
    assert relation["decision"] == "stable"
    assert relation["basis"] == "explicit_uuid"
    assert relation["resolved_task_uuid"] == historical_uuid
    assert _file_snapshot(paths) == before


def test_reallocation_backfills_candidate_requirement_owner_uuid(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.sidecar_index import load_sidecar_index

    (
        _root,
        paths,
        _receipt,
        historical_uuid,
        historical_task_id,
        _inventory,
        candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    _write_completed_reuse_requirement(
        candidate_task_path,
        DependencyRequirement(
            task_id=historical_task_id,
            required_task_id=historical_task_id,
            required_task_uuid=historical_uuid,
            parent_task_id="task-0001",
        ),
    )

    plan = plan_mixed_layout_recovery(paths)

    parent_relation = next(
        item
        for item in plan.relationship_references
        if item["field"] == "parent_task_uuid"
        and str(item["path"]).endswith("req-0001.md")
    )
    required_relation = next(
        item
        for item in plan.relationship_references
        if item["field"] == "required_task_uuid"
    )
    proposed = plan.task_reallocations[0]["proposed"]
    assert isinstance(proposed, dict)
    new_uuid = str(proposed["task_uuid"])
    new_task_id = str(proposed["task_id"])
    assert plan.apply_safe is True
    assert parent_relation["decision"] == "backfill"
    assert parent_relation["basis"] == "bundle_owner"
    assert parent_relation["resolved_task_uuid"] == new_uuid
    assert required_relation["decision"] == "stable"
    assert required_relation["resolved_task_uuid"] == historical_uuid

    apply_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Backfill the candidate bundle owner from its reviewed identity.",
    )

    moved_root = paths.tasks_dir / new_uuid
    requirement, _ = read_markdown_front_matter(
        moved_root / "requirements" / "req-0001.md"
    )
    assert requirement["parent_task_id"] == new_task_id
    assert requirement["parent_task_uuid"] == new_uuid
    assert requirement["required_task_id"] == historical_task_id
    assert requirement["required_task_uuid"] == historical_uuid
    dependencies = json.loads(paths.dependencies_index_path.read_text(encoding="utf-8"))
    dependency = next(item for item in dependencies if item["task_uuid"] == new_uuid)
    assert dependency["requirements"] == [
        {"task_uuid": historical_uuid, "task_id": historical_task_id}
    ]
    sidecar_index = load_sidecar_index(paths)
    assert sidecar_index[new_uuid]["task_id"] == new_task_id
    assert json.loads(paths.active_locks_index_path.read_text(encoding="utf-8")) == []


def test_reallocation_blocks_colliding_id_only_required_target_without_mutation(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, receipt, _, _, _, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    _write_completed_reuse_requirement(
        candidate_task_path,
        DependencyRequirement(task_id="task-0001", required_task_id="task-0001"),
    )
    before = _file_snapshot(paths)
    candidate_bytes = candidate_task_path.read_bytes()

    plan = plan_mixed_layout_recovery(paths)

    relation = next(
        item
        for item in plan.relationship_references
        if item["field"] == "required_task_uuid"
    )
    assert plan.apply_safe is False
    assert relation["decision"] == "blocked"
    assert any(
        blocker["code"] == "TASKLEDGER_REUSED_TASK_ID_RELATION_AMBIGUOUS"
        for blocker in plan.blockers
    )
    assert _file_snapshot(paths) == before
    assert candidate_task_path.read_bytes() == candidate_bytes
    assert (
        paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    ).read_bytes() == receipt


def test_reallocation_preserves_uuid_backed_active_pointer(tmp_path: Path) -> None:
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    (
        _root,
        paths,
        _receipt,
        historical_uuid,
        historical_task_id,
        _inventory,
        _candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    active_bytes = _write_completed_reuse_active_state(
        paths, task_id=historical_task_id, task_uuid=historical_uuid
    )

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is True
    assert plan.active_references[0]["decision"] == "stable"
    assert plan.active_references[0]["basis"] == "explicit_uuid"
    apply_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Preserve the explicitly identified historical active task.",
    )
    assert paths.active_task_path.read_bytes() == active_bytes


def test_reallocation_blocks_id_only_colliding_active_pointer(tmp_path: Path) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, receipt, _, _, _, _ = _completed_receipt_reuse_fixture(tmp_path)
    active_bytes = _write_completed_reuse_active_state(paths, task_id="task-0001")
    before = _file_snapshot(paths)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert any(
        blocker["code"] == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS"
        for blocker in plan.blockers
    )
    assert paths.active_task_path.read_bytes() == active_bytes
    assert _file_snapshot(paths) == before
    assert (
        paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    ).read_bytes() == receipt


def test_active_task_explicit_repair_still_works_after_reallocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from taskledger.services import active_task_recovery
    from taskledger.services.active_task_recovery import repair_active_task
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_store import read_active_task_state_raw

    root, paths, _, historical_uuid, historical_task_id, _, _ = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    _write_completed_reuse_active_state(
        paths, task_id=historical_task_id, task_uuid=historical_uuid
    )
    plan = plan_mixed_layout_recovery(paths)
    proposed = plan.task_reallocations[0]["proposed"]
    assert isinstance(proposed, dict)
    new_uuid = str(proposed["task_uuid"])
    new_task_id = str(proposed["task_id"])
    apply_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Complete reviewed identity reallocation before active-task repair.",
    )
    monkeypatch.setattr(
        active_task_recovery, "resolve_taskledger_paths", lambda _root: paths
    )

    repair_plan = repair_active_task(root, action="rebind", target_uuid=new_uuid)
    assert repair_plan["apply_safe"] is True
    result = repair_active_task(
        root,
        action="rebind",
        target_uuid=new_uuid,
        apply=True,
        plan_id=str(repair_plan["plan_id"]),
        reason="Explicitly rebind the active pointer to the recovered task.",
    )

    assert result["status"] == "applied"
    state = read_active_task_state_raw(paths)
    assert state is not None
    assert state.task_id == new_task_id
    assert state.task_uuid == new_uuid


def test_completed_receipt_reallocation_blocks_unattributable_events(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    (
        _root,
        paths,
        _receipt,
        historical_uuid,
        _task_id,
        _inventory,
        candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    _append_completed_reuse_events(
        paths, historical_uuid, candidate_task_path, include_ambiguous=True
    )

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS"
    details = plan.blockers[0]["details"]
    assert isinstance(details, dict)
    assert details["event_ids"] == ["evt-reuse-ambiguous"]
    assert details["aliases"] == ["task-0001"]
    assert details["remediation"]
    assert len(plan.task_reallocations) == 1
    assert plan.task_reallocations[0]["old_alias"] == "task-0001"
    assert [item["event_id"] for item in plan.unresolved_event_attributions] == [
        "evt-reuse-ambiguous"
    ]
    unresolved = plan.unresolved_event_attributions[0]
    candidates = unresolved["candidates"]
    assert isinstance(candidates, list) and len(candidates) == 2
    assert {item["generation"] for item in candidates if isinstance(item, dict)} == {
        "historical",
        "later",
    }
    assert {item["event_id"] for item in plan.event_attributions} == {
        "evt-reuse-before-candidate",
        "evt-reuse-candidate-created",
        "evt-reuse-explicit-owner",
    }


def test_event_identity_history_rejects_conflicts_and_missing_targets(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.domain.models import TaskEvent
    from taskledger.services.change_tracking import normalize_task_event_identity
    from taskledger.storage.event_identity_history import (
        event_attribution_history_path,
        load_event_identity_attributions,
    )

    _, paths, _, _, _, _, _ = _completed_receipt_reuse_fixture(tmp_path)
    history_dir = paths.ledger_dir / "_recovery" / "event-identity-history"
    history_dir.mkdir(parents=True)
    for transaction_id, task_uuid in (
        (
            "0190a5e0-0000-7000-8000-000000000001",
            "0190a5e0-0000-7000-8000-000000000003",
        ),
        (
            "0190a5e0-0000-7000-8000-000000000002",
            "0190a5e0-0000-7000-8000-000000000004",
        ),
    ):
        history = {
            "schema_version": 1,
            "object_type": "task_event_identity_attribution",
            "status": "complete",
            "transaction_id": transaction_id,
            "plan_id": "a" * 64,
            "completed_at": "2025-01-03T00:00:00+00:00",
            "prior_receipt_sha256": "b" * 64,
            "mappings": [
                {
                    "event_id": "evt-conflicting-history",
                    "task_uuid": task_uuid,
                    "task_id_at_recovery": "task-0001",
                    "source_legacy_task_id": "task-0001",
                    "basis": "before_candidate_creation",
                }
            ],
        }
        event_attribution_history_path(paths, transaction_id).write_text(
            json.dumps(history), encoding="utf-8"
        )

    with pytest.raises(LaunchError) as conflict_error:
        load_event_identity_attributions(paths)
    assert conflict_error.value.code == "TASKLEDGER_EVENT_IDENTITY_HISTORY_INVALID"

    event = TaskEvent(
        event_id="evt-missing-history-target",
        ts="2025-01-04T00:00:00+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(actor_type="agent", actor_name="fixture"),
    )
    missing_target = {
        "evt-missing-history-target": {
            "event_id": "evt-missing-history-target",
            "task_uuid": "0190a5e0-0000-7000-8000-000000000005",
            "task_id_at_recovery": "task-0001",
            "source_legacy_task_id": "task-0001",
            "basis": "before_candidate_creation",
        }
    }
    with pytest.raises(LaunchError) as target_error:
        normalize_task_event_identity(paths, event, attributions=missing_target)
    assert target_error.value.code == "TASKLEDGER_EVENT_IDENTITY_HISTORY_INVALID"


def test_completed_receipt_reallocation_apply_moves_and_reindexes_complete_bundle(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import hashlib
    from uuid import UUID

    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        validate_completed_mixed_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal
    from taskledger.storage.task_identity import scan_task_identity_inventory

    (
        _root,
        paths,
        receipt_bytes,
        historical_uuid,
        historical_task_id,
        inventory_before,
        candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    event_bytes_before = _append_completed_reuse_events(
        paths, historical_uuid, candidate_task_path
    )
    candidate_root = candidate_task_path.parent
    payload = candidate_root / "attachments" / "payload.bin"
    payload.parent.mkdir()
    payload_bytes = b"complete candidate bundle\x00\xff"
    payload.write_bytes(payload_bytes)
    sidecar = candidate_root / "metadata" / "owner.md"
    sidecar.parent.mkdir()
    write_markdown_front_matter(
        sidecar,
        {"object_type": "plan", "task_id": "task-0001"},
        "Plan ownership follows its task.",
    )
    history_bytes = b"sidecar history remains attached to candidate identity\n"
    history_path = candidate_root / "history" / "sidecar-history.ndjson"
    history_path.parent.mkdir()
    history_path.write_bytes(history_bytes)
    historical_task_before = (
        paths.tasks_dir / historical_uuid / "task.md"
    ).read_bytes()

    plan = plan_mixed_layout_recovery(paths)
    attribution_by_id = {
        str(item["event_id"]): item for item in plan.event_attributions
    }
    assert (
        attribution_by_id["evt-reuse-before-candidate"]["basis"]
        == "before_candidate_creation"
    )
    assert (
        attribution_by_id["evt-reuse-candidate-created"]["basis"]
        == "reviewed_candidate_boundary"
    )
    assert attribution_by_id["evt-reuse-explicit-owner"]["basis"] == "explicit_uuid"
    action = plan.task_reallocations[0]
    proposed = action["proposed"]
    assert isinstance(proposed, dict)
    new_uuid = str(proposed["task_uuid"])
    new_task_id = str(proposed["task_id"])
    assert UUID(new_uuid) > max(UUID(row[1]) for row in inventory_before)

    result = apply_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Reallocate the independently proven later task.",
    )

    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    journal = _read_journal(journal_path)
    assert result["status"] == "complete"
    assert journal is not None and journal["schema_version"] == 3
    prior = journal["prior_receipt"]
    assert isinstance(prior, dict)
    archive = paths.ledger_dir / str(prior["archive_path"])
    assert archive.read_bytes() == receipt_bytes
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == prior["sha256"]
    assert candidate_root == paths.tasks_dir / "task-0001"
    assert not candidate_root.exists()
    new_root = paths.tasks_dir / new_uuid
    assert (new_root / "attachments" / "payload.bin").read_bytes() == payload_bytes
    moved_history = new_root / "history" / "sidecar-history.ndjson"
    assert moved_history.read_bytes() == history_bytes
    task_metadata, _ = read_markdown_front_matter(new_root / "task.md")
    assert task_metadata["id"] == new_task_id
    assert task_metadata["task_uuid"] == new_uuid
    assert "legacy_task_id" not in task_metadata
    sidecar_metadata, _ = read_markdown_front_matter(new_root / "metadata" / "owner.md")
    assert sidecar_metadata["task_id"] == new_task_id
    assert (
        paths.tasks_dir / historical_uuid / "task.md"
    ).read_bytes() == historical_task_before

    inventory_after = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in scan_task_identity_inventory(paths).entries
    )
    assert inventory_after == plan.inventory_after
    assert {row[1]: row[0] for row in inventory_before} == {
        row[1]: row[0] for row in inventory_after if row[1] != new_uuid
    }
    validate_completed_mixed_recovery(paths, journal)

    from taskledger.services import change_tracking as change_tracking_service
    from taskledger.services import monitor as monitor_service
    from taskledger.services.change_tracking import list_events
    from taskledger.services.monitor import monitor_snapshot
    from taskledger.services.task_reports import TaskReportOptions, render_task_report

    monkeypatch.setattr(
        change_tracking_service, "resolve_taskledger_paths", lambda _root: paths
    )
    monkeypatch.setattr(
        monitor_service, "resolve_taskledger_paths", lambda _root: paths
    )

    event_history = (
        paths.ledger_dir
        / "_recovery"
        / "event-identity-history"
        / f"{journal['transaction_id']}.json"
    )
    assert event_history.is_file()
    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
    )

    invalid_history = event_history.parent / "invalid.json"
    invalid_history.write_text("{}", encoding="utf-8")
    with pytest.raises(LaunchError) as error:
        load_event_identity_attributions(paths)
    assert error.value.code == "TASKLEDGER_EVENT_IDENTITY_HISTORY_INVALID"
    invalid_history.unlink()
    normalized_events = {str(event["event_id"]): event for event in list_events(_root)}
    assert (
        normalized_events["evt-reuse-before-candidate"]["task_uuid"] == historical_uuid
    )
    assert normalized_events["evt-reuse-candidate-created"]["task_uuid"] == new_uuid
    assert normalized_events["evt-reuse-explicit-owner"]["task_uuid"] == historical_uuid
    assert normalized_events["evt-reuse-candidate-created"]["task_id"] == new_task_id

    report_options = TaskReportOptions(preset="archive")
    candidate_report = render_task_report(_root, new_task_id, options=report_options)
    historical_report = render_task_report(
        _root, historical_task_id, options=report_options
    )
    assert "task.created" in str(candidate_report["content"])
    assert "task.cancelled" not in str(candidate_report["content"])
    assert "task.cancelled" in str(historical_report["content"])

    activity = monitor_snapshot(
        _root, task_ref=new_task_id, activity_scope="task", max_events=10
    )["activity"]
    assert isinstance(activity, list)
    assert any(item["event"] == "task.created" for item in activity)
    assert all(item["task_id"] == new_task_id for item in activity)
    event_bytes_after = {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in sorted(paths.events_dir.glob("*.ndjson"))
    }
    assert event_bytes_after == event_bytes_before

    from taskledger.services.task_events import append_task_event

    assert (
        append_task_event(
            _root,
            new_task_id,
            "task.post_recovery_audit",
            {"source": "completed mixed-layout recovery test"},
        )
        is not None
    )
    for relative, original_bytes in event_bytes_before.items():
        assert (paths.events_dir / relative).read_bytes() == original_bytes
    for task_ref in (historical_task_id, new_task_id):
        task = resolve_task(_root, task_ref)
        save_task(_root, replace(task, notes=(*task.notes, "Post-recovery update.")))
    created = create_task(
        _root,
        title="Task created after completed recovery",
        description="",
        slug="post-recovery-task",
    )
    assert created.id not in {historical_task_id, new_task_id}
    validate_completed_mixed_recovery(paths, journal)


def test_completed_receipt_reallocation_resumes_after_bundle_move(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    (
        root,
        paths,
        _receipt,
        historical_uuid,
        _task_id,
        _inventory,
        candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    event_bytes_before = _append_completed_reuse_events(
        paths, historical_uuid, candidate_task_path
    )
    plan = plan_mixed_layout_recovery(paths)
    action = plan.task_reallocations[0]
    proposed = action["proposed"]
    assert isinstance(proposed, dict)
    destination = paths.ledger_dir / str(proposed["path"])
    task_directory_journal, write_journal = _interrupt_after_reallocation_move(
        monkeypatch
    )

    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt after moving the candidate bundle.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    prepared = _read_journal(journal_path)
    assert prepared is not None and prepared["status"] == "prepared"
    assert not candidate_task_path.parent.exists()
    assert (destination / "task.md").is_file()
    result = resume_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Resume the moved candidate bundle."
    )
    assert result["status"] == "complete"
    completed = _read_journal(journal_path)
    assert completed is not None and completed["status"] == "complete"
    event_bytes_after = {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in sorted(paths.events_dir.glob("*.ndjson"))
    }
    assert event_bytes_after == event_bytes_before
    from taskledger.services import change_tracking as change_tracking_service
    from taskledger.services.change_tracking import list_events

    monkeypatch.setattr(
        change_tracking_service, "resolve_taskledger_paths", lambda _root: paths
    )

    resumed_events = {event["event_id"]: event for event in list_events(root)}
    assert (
        resumed_events["evt-reuse-candidate-created"]["task_uuid"]
        == proposed["task_uuid"]
    )


def test_completed_receipt_resume_rejects_corrupted_recovery_backup(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths, _receipt, _uuid, _task_id, _inventory, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    plan = plan_mixed_layout_recovery(paths)
    task_directory_journal, write_journal = _interrupt_after_reallocation_move(
        monkeypatch
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt before recording the moved bundle.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    journal = _read_journal(journal_path)
    assert journal is not None and journal["status"] == "prepared"
    backup = journal["backup"]
    assert isinstance(backup, dict)
    backup_path = Path(str(backup["path"]))
    backup_path.write_bytes(backup_path.read_bytes() + b"corrupt")
    with pytest.raises(LaunchError, match="backup is missing or changed"):
        resume_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Reject the corrupted recovery backup.",
        )
    assert not candidate_task_path.parent.exists()


def test_completed_receipt_reallocation_rollback_restores_exact_source_and_receipt(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        rollback_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal
    from taskledger.storage.task_identity import simulate_task_identity_inventory

    (
        _root,
        paths,
        receipt_bytes,
        historical_uuid,
        _task_id,
        inventory_before,
        candidate_task_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    event_bytes_before = _append_completed_reuse_events(
        paths, historical_uuid, candidate_task_path
    )
    candidate_root = candidate_task_path.parent
    candidate_snapshot = {
        relative: contents
        for relative, contents in _file_snapshot(paths).items()
        if relative.startswith("tasks/task-0001/")
    }
    plan = plan_mixed_layout_recovery(paths)
    task_directory_journal, write_journal = _interrupt_after_reallocation_move(
        monkeypatch
    )

    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt before transaction completion.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    result = rollback_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Restore the candidate's original identity."
    )

    assert result["status"] == "rolled_back"
    event_bytes_after = {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in sorted(paths.events_dir.glob("*.ndjson"))
    }
    assert event_bytes_after == event_bytes_before
    history_path = (
        paths.ledger_dir
        / "_recovery"
        / "event-identity-history"
        / f"{result['transaction_id']}.json"
    )
    assert not history_path.exists()
    assert candidate_root.is_dir()
    proposed = plan.task_reallocations[0]["proposed"]
    assert isinstance(proposed, dict)
    assert not (paths.tasks_dir / str(proposed["task_uuid"])).exists()
    restored_snapshot = {
        relative: contents
        for relative, contents in _file_snapshot(paths).items()
        if relative.startswith("tasks/task-0001/")
    }
    assert restored_snapshot == candidate_snapshot
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert receipt_path.read_bytes() == receipt_bytes
    restored_inventory = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in simulate_task_identity_inventory(
            paths, excluded_paths=(candidate_root,), reallocated=()
        ).entries
    )
    assert restored_inventory == inventory_before
    with pytest.raises(LaunchError, match="multiple authoritative sources"):
        scan_task_identity_inventory(paths)
    assert _read_journal(receipt_path)["schema_version"] == 1


def test_completed_receipt_reallocation_resumes_after_metadata_write(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths, _receipt, _uuid, _task_id, _inventory, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    plan = plan_mixed_layout_recovery(paths)
    move_bundle = mixed_layout_journal._move_reallocated_bundle

    def interrupt_before_move(_paths, _item):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        mixed_layout_journal, "_move_reallocated_bundle", interrupt_before_move
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt after writing identity metadata.",
        )
    monkeypatch.setattr(mixed_layout_journal, "_move_reallocated_bundle", move_bundle)

    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    prepared = _read_journal(journal_path)
    assert prepared is not None and prepared["status"] == "prepared"
    assert candidate_task_path.parent.is_dir()
    result = resume_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Resume after identity metadata was written.",
    )
    assert result["status"] == "complete"


def test_completed_receipt_reallocation_rollback_before_metadata_write_is_exact(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        rollback_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, receipt_bytes, _uuid, _task_id, _inventory, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    candidate_root = candidate_task_path.parent
    task_before = candidate_task_path.read_bytes()
    plan = plan_mixed_layout_recovery(paths)
    apply_metadata = mixed_layout_journal._apply_reallocation_metadata

    def interrupt_before_metadata(_paths, _item):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        mixed_layout_journal, "_apply_reallocation_metadata", interrupt_before_metadata
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt before metadata mutation.",
        )
    monkeypatch.setattr(
        mixed_layout_journal, "_apply_reallocation_metadata", apply_metadata
    )

    result = rollback_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Roll back before metadata mutation."
    )
    assert result["status"] == "rolled_back"
    assert candidate_task_path.read_bytes() == task_before
    assert candidate_root.is_dir()
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert receipt_path.read_bytes() == receipt_bytes


def test_completed_receipt_reallocation_failed_rollback_remains_recoverable(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        rollback_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths, receipt_bytes, _uuid, _task_id, _inventory, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    candidate_task_before = candidate_task_path.read_bytes()
    plan = plan_mixed_layout_recovery(paths)
    task_directory_journal, write_journal = _interrupt_after_reallocation_move(
        monkeypatch
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt after moving the candidate bundle.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    restore_receipt = mixed_layout_journal._restore_predecessor_receipt

    def fail_receipt_restore(_paths, _journal_path, _journal):
        raise LaunchError("Injected exact-receipt restoration failure.")

    monkeypatch.setattr(
        mixed_layout_journal, "_restore_predecessor_receipt", fail_receipt_restore
    )
    with pytest.raises(LaunchError, match="rollback is incomplete"):
        rollback_mixed_layout_recovery(
            paths, plan_id=plan.plan_id, reason="Exercise visible incomplete rollback."
        )
    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    incomplete = _read_journal(journal_path)
    assert incomplete is not None and incomplete["status"] == "rollback_incomplete"
    monkeypatch.setattr(
        mixed_layout_journal, "_restore_predecessor_receipt", restore_receipt
    )

    result = rollback_mixed_layout_recovery(
        paths,
        plan_id=plan.plan_id,
        reason="Retry exact predecessor receipt restoration.",
    )
    assert result["status"] == "rolled_back"
    assert candidate_task_path.read_bytes() == candidate_task_before
    assert journal_path.read_bytes() == receipt_bytes


def test_completed_receipt_reallocation_requires_reviewed_plan_and_reason(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, receipt_bytes, _uuid, _task_id, _inventory, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    candidate_bytes = candidate_task_path.read_bytes()
    plan = plan_mixed_layout_recovery(paths)

    with pytest.raises(LaunchError, match="non-empty reason"):
        apply_mixed_layout_recovery(paths, plan_id=plan.plan_id, reason="  ")
    with pytest.raises(LaunchError) as changed:
        apply_mixed_layout_recovery(
            paths, plan_id="0" * 64, reason="Reject an unreviewed plan ID."
        )

    assert changed.value.code == "TASKLEDGER_REPAIR_PLAN_CHANGED"
    assert candidate_task_path.read_bytes() == candidate_bytes
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert receipt_path.read_bytes() == receipt_bytes


def test_completed_receipt_reallocation_never_overwrites_destination(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, receipt_bytes, _uuid, _task_id, _inventory, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    candidate_bytes = candidate_task_path.read_bytes()
    plan = plan_mixed_layout_recovery(paths)
    proposed = plan.task_reallocations[0]["proposed"]
    assert isinstance(proposed, dict)
    destination = paths.ledger_dir / str(proposed["path"])
    destination.mkdir()
    sentinel = destination / "sentinel"
    sentinel.write_bytes(b"existing destination")

    with pytest.raises(LaunchError):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Do not overwrite a newly occupied destination.",
        )

    assert sentinel.read_bytes() == b"existing destination"
    assert candidate_task_path.read_bytes() == candidate_bytes
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert receipt_path.read_bytes() == receipt_bytes


def test_completed_receipt_reallocation_plan_blocks_active_locks(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    (
        _root,
        paths,
        receipt_bytes,
        historical_uuid,
        _task_id,
        _inventory,
        candidate_path,
    ) = _completed_receipt_reuse_fixture(tmp_path)
    _write_completed_reuse_active_state(paths, task_id="task-0001")
    candidate_before = candidate_path.read_bytes()
    write_lock(
        paths.tasks_dir / historical_uuid / "lock.yaml",
        TaskLock(
            lock_id="lock-active-reallocation",
            task_id="task-0001",
            stage="implementing",
            run_id="run-0001",
            created_at="2025-01-01T10:00:00+00:00",
            expires_at="2099-01-01T00:00:00+00:00",
            reason="Protect the historical task during reallocation.",
            holder=ActorRef.from_dict(
                {
                    "actor_type": "agent",
                    "actor_name": "reallocation-test",
                    "host": "remote-host",
                    "pid": 123,
                }
            ),
        ),
    )

    plan = plan_mixed_layout_recovery(paths, active_task="clear")
    assert plan.apply_safe is False
    assert "lock" in str(plan.blockers[0]["message"]).lower()
    assert plan.active_task_decision is not None
    assert candidate_path.read_bytes() == candidate_before
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert receipt_path.read_bytes() == receipt_bytes


def test_completed_receipt_reallocation_plan_blocks_git_conflicts(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import task_directory_migration
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, _uuid, _task_id, _inventory, candidate_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )

    def reject_git_conflicts(_workspace_root: Path) -> None:
        raise LaunchError("Unresolved Git merge conflicts.")

    monkeypatch.setattr(
        task_directory_migration, "_assert_no_unmerged_git_paths", reject_git_conflicts
    )
    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert "Git" in str(plan.blockers[0]["message"])
    assert candidate_path.is_file()


def test_schema3_reallocation_journal_rejects_unsafe_metadata_paths(
    tmp_path: Path,
) -> None:
    import base64
    import json

    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths, _receipt, _uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    plan = plan_mixed_layout_recovery(paths)
    apply_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Create a schema-3 journal for validation."
    )
    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    journal = json.loads(journal_path.read_bytes())
    action = journal["task_reallocations"][0]
    edited_files = json.loads(
        base64.b64decode(action["edited_files_base64"], validate=True)
    )
    edited_files[0]["path"] = "../../outside.md"
    action["edited_files_base64"] = base64.b64encode(
        json.dumps(edited_files, sort_keys=True, separators=(",", ":")).encode()
    ).decode("ascii")
    journal_path.write_text(json.dumps(journal), encoding="utf-8")

    with pytest.raises(LaunchError, match="edited-file evidence is invalid"):
        _read_journal(journal_path)


def test_completed_receipt_reallocation_retries_after_receipt_restore_failure(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        rollback_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_directory_journal import _read_journal

    _root, paths, receipt_bytes, _uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    plan = plan_mixed_layout_recovery(paths)
    task_directory_journal, write_journal = _interrupt_after_reallocation_move(
        monkeypatch
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Interrupt after moving the candidate bundle.",
        )
    monkeypatch.setattr(task_directory_journal, "_write_journal", write_journal)

    journal_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    write_text = mixed_layout_journal.atomic_write_text

    def fail_receipt_write(path, text) -> None:
        if path == journal_path:
            raise OSError("Injected receipt restore failure.")
        write_text(path, text)

    monkeypatch.setattr(mixed_layout_journal, "atomic_write_text", fail_receipt_write)
    with pytest.raises(LaunchError, match="rollback is incomplete"):
        rollback_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Fail after archiving the rollback journal.",
        )
    monkeypatch.setattr(mixed_layout_journal, "atomic_write_text", write_text)

    incomplete = _read_journal(journal_path)
    assert incomplete is not None
    transaction_archive = (
        paths.ledger_dir
        / "_recovery"
        / "mixed-layout-journals"
        / f"{incomplete['transaction_id']}.json"
    )
    assert transaction_archive.is_file()

    result = rollback_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Retry with an updated rollback reason."
    )
    assert result["status"] == "rolled_back"
    assert journal_path.read_bytes() == receipt_bytes


def test_completed_receipt_reuse_is_reported_as_mixed_by_layout_inspection(
    tmp_path: Path,
) -> None:
    from taskledger.storage.task_layout import inspect_ledger_task_directory_layout

    _root, paths, _receipt, _uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )

    inspection = inspect_ledger_task_directory_layout(paths, declared_version=6)

    assert inspection.kind == "mixed"
    assert inspection.invalid_entries == ()
    assert inspection.repairable is True
    assert inspection.recovery_plan is not None
    assert inspection.recovery_plan["recovery_mode"] == "completed_receipt_reallocation"


def test_completed_receipt_reuse_blocks_stale_copy(tmp_path: Path) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, _uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path, stale_copy=True)
    )
    before_files = _file_snapshot(paths)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REUSED_TASK_ID_STALE_COPY"
    assert _file_snapshot(paths) == before_files


def test_completed_receipt_reuse_blocks_candidate_before_receipt_boundary(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, receipt_bytes, _uuid, _task_id, _inventory, candidate_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    completed_at = json.loads(receipt_bytes)["completed_at"]
    metadata, body = read_markdown_front_matter(candidate_path)
    metadata["created_at"] = completed_at
    write_markdown_front_matter(candidate_path, metadata, body)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REUSED_TASK_ID_STALE_COPY"


def test_completed_receipt_reuse_blocks_missing_receipt_boundary(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, _uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    receipt = json.loads(receipt_path.read_bytes())
    receipt.pop("completed_at")
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REUSED_TASK_ID_PROVENANCE_INCOMPLETE"


def test_completed_receipt_reuse_blocks_additional_uuid_alias_claimant(
    tmp_path: Path,
) -> None:
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, _uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    _add_native_uuid_task(
        paths,
        "0190a5e0-0000-7000-8000-000000000002",
        legacy_task_id="task-0001",
    )

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH"


def test_completed_receipt_reuse_blocks_malformed_candidate_metadata(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, _uuid, _task_id, _inventory, candidate_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    metadata, body = read_markdown_front_matter(candidate_path)
    metadata["id"] = "task-0002"
    write_markdown_front_matter(candidate_path, metadata, body)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID"


def test_completed_receipt_reuse_blocks_candidate_claiming_foreign_uuid(
    tmp_path: Path,
) -> None:
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, _uuid, _task_id, _inventory, candidate_path = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    metadata, body = read_markdown_front_matter(candidate_path)
    metadata["task_uuid"] = "0190a5e0-0000-7000-8000-000000000002"
    write_markdown_front_matter(candidate_path, metadata, body)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers[0]["code"] == "TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID"


def test_completed_receipt_reuse_blocks_missing_historical_destination(
    tmp_path: Path,
) -> None:
    import shutil

    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, historical_uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    shutil.rmtree(paths.tasks_dir / historical_uuid)

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers


def test_completed_receipt_reuse_blocks_wrong_historical_uuid_in_receipt(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, _uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    receipt = json.loads(receipt_path.read_bytes())
    wrong_uuid = "0190a5e0-0000-7000-8000-000000000002"
    receipt["task_renames"][0]["task_uuid"] = wrong_uuid
    receipt["task_renames"][0]["new"] = f"tasks/{wrong_uuid}"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert plan.blockers


def test_completed_receipt_reuse_blocks_proposed_uuid_collision(
    tmp_path: Path, monkeypatch
) -> None:
    from uuid import UUID

    from taskledger.storage import mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _receipt, historical_uuid, _task_id, _inventory, _candidate = (
        _completed_receipt_reuse_fixture(tmp_path)
    )
    before_files = _file_snapshot(paths)
    monkeypatch.setattr(
        mixed_layout_recovery,
        "deterministic_reallocated_task_uuid",
        lambda **_kwargs: UUID(historical_uuid),
    )

    plan = plan_mixed_layout_recovery(paths)

    assert plan.apply_safe is False
    assert _file_snapshot(paths) == before_files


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
        if Path(update["path"]).parent.name == "requirements"
        and Path(update["path"]).name in {"req-0001.md", "req-0002.md"}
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


def _isolate_completed_reuse_cli_paths(
    monkeypatch: pytest.MonkeyPatch, paths: TaskledgerStoragePaths
) -> None:
    from taskledger.storage import workspace_paths

    monkeypatch.setattr(
        workspace_paths,
        "taskledger_paths_for_ledger_ref",
        lambda _context, _ledger_ref: paths,
    )


def _invoke_migrate_json(root: Path, *args: str) -> tuple[int, dict[str, object], str]:
    import json

    from typer.testing import CliRunner

    from taskledger.cli import app

    result = CliRunner().invoke(app, ["--root", str(root), "--json", "migrate", *args])
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return result.exit_code, payload, result.stdout


def _internal_recovery_plan_from_migrate_plan(
    payload: dict[str, object],
) -> dict[str, object]:
    migration = payload["result"]
    assert isinstance(migration, dict)
    target = migration["target"]
    assert isinstance(target, dict)
    internal = target["internal_layout"]
    assert isinstance(internal, dict)
    ledgers = internal["ledgers"]
    assert isinstance(ledgers, list) and len(ledgers) == 1
    recovery_plan = ledgers[0]["recovery_plan"]
    assert isinstance(recovery_plan, dict)
    return recovery_plan


def test_migrate_plan_exposes_completed_receipt_reallocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from taskledger.cli import app

    root, paths, _, _, _, _, _ = _completed_receipt_reuse_fixture(
        tmp_path, canonical_cli=True
    )
    _isolate_completed_reuse_cli_paths(monkeypatch, paths)
    before = _file_snapshot(paths)

    exit_code, payload, output = _invoke_migrate_json(root, "plan")

    assert exit_code == 0, output
    recovery_plan = _internal_recovery_plan_from_migrate_plan(payload)
    assert recovery_plan["recovery_mode"] == "completed_receipt_reallocation"
    reallocations = recovery_plan["task_reallocations"]
    assert isinstance(reallocations, list) and len(reallocations) == 1
    action = next(
        item
        for item in recovery_plan["actions"]
        if item["action"] == "reallocate_task_identity"
    )
    proposed = action["proposed"]
    assert isinstance(proposed, dict)
    human = CliRunner().invoke(
        app,
        ["--root", str(root), "migrate", "recover", "--ledger-ref", "main"],
    )
    assert human.exit_code == 0, human.stdout
    assert (
        f"reallocate_task_identity: tasks/task-0001 (task-0001) -> "
        f"{proposed['path']} ({proposed['task_id']})"
    ) in human.stdout
    assert _file_snapshot(paths) == before


def test_migrate_plan_exposes_event_attributions_and_prior_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    root, paths, receipt, historical_uuid, _, _, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path, canonical_cli=True)
    )
    _isolate_completed_reuse_cli_paths(monkeypatch, paths)
    event_bytes = _append_completed_reuse_events(
        paths, historical_uuid, candidate_task_path
    )
    before = _file_snapshot(paths)

    exit_code, payload, output = _invoke_migrate_json(root, "plan")

    assert exit_code == 0, output
    recovery_plan = _internal_recovery_plan_from_migrate_plan(payload)
    attributions = recovery_plan["event_attributions"]
    assert isinstance(attributions, list) and len(attributions) == 3
    prior_receipt = recovery_plan["prior_receipt"]
    assert isinstance(prior_receipt, dict)
    assert prior_receipt["path"] == "task-directory-migration-v5-to-v6.json"
    assert prior_receipt["sha256"] == hashlib.sha256(receipt).hexdigest()
    assert _file_snapshot(paths) == before
    assert {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.glob("*.ndjson")
    } == event_bytes


def test_migrate_recover_applies_only_reviewed_reallocation_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, _, historical_uuid, _, _, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path, canonical_cli=True)
    )
    _isolate_completed_reuse_cli_paths(monkeypatch, paths)
    event_bytes = _append_completed_reuse_events(
        paths, historical_uuid, candidate_task_path
    )
    plan_exit, plan_payload, plan_output = _invoke_migrate_json(
        root, "recover", "--ledger-ref", "main"
    )
    assert plan_exit == 0, plan_output
    reviewed = plan_payload["result"]
    assert isinstance(reviewed, dict)
    plan_id = reviewed["plan_id"]
    assert isinstance(plan_id, str)

    apply_exit, apply_payload, apply_output = _invoke_migrate_json(
        root,
        "recover",
        "--ledger-ref",
        "main",
        "--action",
        "apply",
        "--plan-id",
        plan_id,
        "--reason",
        "Reviewed completed-receipt identity reallocation",
    )

    assert apply_exit == 0, apply_output
    assert apply_payload["ok"] is True
    result = apply_payload["result"]
    assert isinstance(result, dict)
    assert result["result"]["status"] == "complete"
    assert {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.glob("*.ndjson")
    } == event_bytes


def test_migrate_apply_does_not_auto_apply_identity_reallocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, _, _, _, _, _ = _completed_receipt_reuse_fixture(
        tmp_path, canonical_cli=True
    )
    _isolate_completed_reuse_cli_paths(monkeypatch, paths)
    before = _file_snapshot(paths)

    exit_code, payload, _ = _invoke_migrate_json(root, "apply")

    assert exit_code != 0
    assert payload["ok"] is False
    assert payload["error"]["code"] == "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED"
    assert _file_snapshot(paths) == before


def test_migrate_recover_resume_and_rollback_remain_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from taskledger.storage import workspace_paths
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    real_paths_for_ledger_ref = workspace_paths.taskledger_paths_for_ledger_ref

    def interrupted_case(root_dir: Path) -> tuple[Path, TaskledgerStoragePaths]:
        monkeypatch.setattr(
            workspace_paths,
            "taskledger_paths_for_ledger_ref",
            real_paths_for_ledger_ref,
        )
        root, paths, _, _, _, _, _ = _completed_receipt_reuse_fixture(
            root_dir, canonical_cli=True
        )
        plan = plan_mixed_layout_recovery(paths)
        journal_module, write_journal = _interrupt_after_reallocation_move(monkeypatch)
        with pytest.raises(KeyboardInterrupt):
            apply_mixed_layout_recovery(
                paths,
                plan_id=plan.plan_id,
                reason="Interrupt a disposable reviewed reallocation.",
            )
        monkeypatch.setattr(journal_module, "_write_journal", write_journal)
        _isolate_completed_reuse_cli_paths(monkeypatch, paths)
        return root, paths

    resume_root, resume_paths = interrupted_case(tmp_path / "resume")
    resume_exit, resume_payload, resume_output = _invoke_migrate_json(
        resume_root, "recover", "--ledger-ref", "main"
    )
    assert resume_exit == 0, resume_output
    resume_plan = resume_payload["result"]
    assert isinstance(resume_plan, dict)
    resume_actions = resume_plan["available_actions"]
    assert isinstance(resume_actions, list)
    assert {"resume", "rollback"}.issubset(resume_actions)
    resume_result = _invoke_migrate_json(
        resume_root,
        "recover",
        "--ledger-ref",
        "main",
        "--action",
        "resume",
        "--plan-id",
        str(resume_plan["plan_id"]),
        "--reason",
        "Resume the interrupted disposable reallocation",
    )
    assert resume_result[0] == 0, resume_result[2]
    assert resume_result[1]["result"]["result"]["status"] == "complete"
    journal_path = resume_paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    assert journal_path.is_file()

    rollback_root, _ = interrupted_case(tmp_path / "rollback")
    rollback_exit, rollback_payload, rollback_output = _invoke_migrate_json(
        rollback_root, "recover", "--ledger-ref", "main"
    )
    assert rollback_exit == 0, rollback_output
    rollback_plan = rollback_payload["result"]
    assert isinstance(rollback_plan, dict)
    rollback_result = _invoke_migrate_json(
        rollback_root,
        "recover",
        "--ledger-ref",
        "main",
        "--action",
        "rollback",
        "--plan-id",
        str(rollback_plan["plan_id"]),
        "--reason",
        "Roll back the interrupted disposable reallocation",
    )
    assert rollback_result[0] == 0, rollback_result[2]
    assert rollback_result[1]["result"]["result"]["status"] == "rolled_back"


def _doctor_completed_reuse_diagnostic(
    root: Path,
    paths: TaskledgerStoragePaths,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[str, object], dict[str, object]]:
    from taskledger.services.doctor import inspect_schema

    _isolate_completed_reuse_cli_paths(monkeypatch, paths)
    result = inspect_schema(root)
    diagnostics = result["diagnostics"]
    assert isinstance(diagnostics, list)
    diagnostic = next(
        item
        for item in diagnostics
        if isinstance(item, dict)
        and str(item.get("code", "")).startswith(
            ("TASK_DIRECTORY", "TASKLEDGER_REUSED_TASK_ID")
        )
    )
    return result, diagnostic


def test_doctor_reports_reallocation_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, _, _, _, _, _ = _completed_receipt_reuse_fixture(
        tmp_path, canonical_cli=True
    )

    result, diagnostic = _doctor_completed_reuse_diagnostic(root, paths, monkeypatch)

    assert result["healthy"] is False
    assert diagnostic["code"] == "TASK_DIRECTORY_MIXED_LAYOUT_JOURNAL_MISSING"
    remediation = diagnostic["remediation"]
    assert any(
        "migrate recover --ledger-ref main --action apply" in item
        for item in remediation
    )


def test_doctor_reports_stale_copy_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, _, _, _, _, _ = _completed_receipt_reuse_fixture(
        tmp_path, stale_copy=True, canonical_cli=True
    )

    _, diagnostic = _doctor_completed_reuse_diagnostic(root, paths, monkeypatch)

    assert diagnostic["code"] == "TASKLEDGER_REUSED_TASK_ID_STALE_COPY"


def test_doctor_reports_event_ambiguity_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, _, historical_uuid, _, _, candidate_task_path = (
        _completed_receipt_reuse_fixture(tmp_path, canonical_cli=True)
    )
    _append_completed_reuse_events(
        paths, historical_uuid, candidate_task_path, include_ambiguous=True
    )

    _, diagnostic = _doctor_completed_reuse_diagnostic(root, paths, monkeypatch)

    assert diagnostic["code"] == "TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS"


def test_doctor_reports_active_pointer_ambiguity_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, _, _, _, _, _ = _completed_receipt_reuse_fixture(
        tmp_path, canonical_cli=True
    )
    _write_completed_reuse_active_state(paths, task_id="task-0001")

    _, diagnostic = _doctor_completed_reuse_diagnostic(root, paths, monkeypatch)

    assert diagnostic["code"] == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS"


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
        schema_inspection,
        "_project_schema_diagnostics",
        reject_recursive_project_inspection,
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


@pytest.mark.parametrize("field", ["parent_task_uuid", "required_task_uuid"])
@pytest.mark.parametrize("case", ["complete", "missing_uuid", "wrong_id"])
def test_relationship_reference_stable_requires_complete_pair(
    tmp_path: Path, field: str, case: str
) -> None:
    from taskledger.storage.mixed_layout_recovery import _relationship_reference

    root, paths = _legacy_project(tmp_path / "project")
    _add_task(paths, "task-0001", "2025-01-01T10:00:00+00:00")
    _migrate(root)
    inventory = scan_task_identity_inventory(paths)
    target = inventory.entries[0]
    task_id = "task-0099" if case == "wrong_id" else target.task_id
    task_uuid = None if case == "missing_uuid" else str(target.task_uuid)
    row, blocker = _relationship_reference(
        paths,
        inventory,
        set(),
        source_path=target.path / "task.md",
        field=field,
        task_id=task_id,
        task_uuid=task_uuid,
        bundle_owner=target,
        bundle_alias=target.task_id,
    )
    assert blocker is None
    assert row["decision"] == ("stable" if case == "complete" else "backfill")


def test_ttsforge_external_relation_repair_then_reviewed_recovery(
    tmp_path: Path,
) -> None:
    from taskledger.services.task_relation_repair import repair_task_relation
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.migrations import recover_task_directory_layout
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_identity import inspect_legacy_identity_claims

    root, paths, _, candidates = _ttsforge_recovery_fixture(tmp_path)
    switched = _invoke_cli(root, "ledger", "switch", "main")
    assert switched.exit_code == 0, switched.output
    parent = inspect_legacy_identity_claims(paths, "task-0011")[0]
    child = inspect_legacy_identity_claims(paths, "task-0012")[0]
    task_path = child.path / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["parent_task_id"] = "task-0011"
    metadata.pop("parent_task_uuid", None)
    metadata["parent_relation"] = "follow_up"
    write_markdown_front_matter(task_path, metadata, body)
    initial = plan_mixed_layout_recovery(paths)
    map_path = tmp_path / "reviewed-event-map.yaml"
    _write_event_map(
        map_path,
        paths.ledger_ref,
        _event_map_entries(initial.unresolved_event_attributions),
    )
    blocked = plan_mixed_layout_recovery(
        paths, event_map_path=map_path, active_task="clear"
    )
    assert not blocked.apply_safe
    relation = next(
        row
        for row in blocked.relationship_references
        if row["source_task_uuid"] == str(child.task_uuid)
        and row["field"] == "parent_task_uuid"
    )
    assert relation["decision"] == "blocked"
    assert relation["stored_task_uuid"] is None
    assert relation["stored_task_id"] == "task-0011"
    blocker = next(
        b
        for b in blocked.blockers
        if b["code"] == "TASKLEDGER_REUSED_TASK_ID_RELATION_EDIT_UNSUPPORTED"
    )
    assert blocker["details"]["source_task_uuid"] == str(child.task_uuid)
    assert blocker["details"]["resolved_task_uuid"] == str(parent.task_uuid)
    assert blocker["details"]["field"] == "parent_task_uuid"
    cli = _invoke_cli(
        root,
        "migrate",
        "recover",
        "--ledger-ref",
        paths.ledger_ref,
        "--event-map",
        str(map_path),
        "--active-task",
        "clear",
    )
    assert f"taskledger repair relation --task-uuid {child.task_uuid}" in cli.output
    assert cli.output.index("Prerequisite repairs") < cli.output.index("Active task")
    assert "Regenerate the recovery plan after repair." in cli.output
    plan = repair_task_relation(
        root, task_uuid=str(child.task_uuid), field="parent_task_uuid"
    )
    assert plan["target_task_uuid"] == str(parent.task_uuid)
    repair_task_relation(
        root,
        task_uuid=str(child.task_uuid),
        field="parent_task_uuid",
        apply=True,
        plan_id=str(plan["plan_id"]),
        reason="Restore historical relation",
    )
    assert len(inspect_legacy_identity_claims(paths, "task-0001")) == 2
    fresh = plan_mixed_layout_recovery(
        paths, event_map_path=map_path, active_task="clear"
    )
    assert fresh.plan_id != blocked.plan_id
    assert fresh.apply_safe, fresh.blockers
    with pytest.raises(LaunchError):
        recover_task_directory_layout(
            root,
            action="apply",
            plan_id=blocked.plan_id,
            reason="stale plan",
            ledger_ref=paths.ledger_ref,
            event_map=map_path,
            active_task="clear",
        )
    result = recover_task_directory_layout(
        root,
        action="apply",
        plan_id=fresh.plan_id,
        reason="reviewed recovery",
        ledger_ref=paths.ledger_ref,
        event_map=map_path,
        active_task="clear",
    )
    assert result["result"]["status"] == "complete"
    repaired, _ = read_markdown_front_matter(task_path)
    assert repaired["parent_task_id"] == "task-0011"
    assert repaired["parent_task_uuid"] == str(parent.task_uuid)
    assert repaired["parent_relation"] == "follow_up"
    assert all(not path.exists() for path in candidates.values())
    assert len(scan_task_identity_inventory(paths).entries) >= 59


@pytest.mark.parametrize("decision", ["clear", "rebind"])
def test_reviewed_event_map_applies_active_task_decisions_and_preserves_events(
    tmp_path: Path, decision: str
) -> None:
    import hashlib
    import tarfile

    from taskledger.storage.bundle_reads import read_active_task_state_raw
    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
    )
    from taskledger.storage.migrations import recover_task_directory_layout
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, paths, _fork_paths, candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    blocked = _invoke_cli(root, "migrate", "recover", "--ledger-ref", paths.ledger_ref)
    assert blocked.exit_code == 0, blocked.output
    assert "--active-task clear" in blocked.output
    assert "--active-task-rebind <proposed-UUIDv7>" in blocked.output

    initial = plan_mixed_layout_recovery(paths)
    map_path = tmp_path / "reviewed-event-map.yaml"
    entries = _event_map_entries(initial.unresolved_event_attributions)
    _write_event_map(map_path, paths.ledger_ref, entries)
    target = next(
        action
        for action in initial.task_reallocations
        if action["old_alias"] == "task-0005"
    )["proposed"]
    assert isinstance(target, dict)
    rebind_uuid = str(target["task_uuid"])
    cli_args = [
        "migrate",
        "recover",
        "--ledger-ref",
        paths.ledger_ref,
        "--event-map",
        str(map_path),
    ]
    if decision == "clear":
        cli_args.extend(["--active-task", "clear"])
        reviewed = plan_mixed_layout_recovery(
            paths, event_map_path=map_path, active_task="clear"
        )
        alternative = plan_mixed_layout_recovery(
            paths, event_map_path=map_path, active_task_rebind_uuid=rebind_uuid
        )
    else:
        cli_args.extend(["--active-task-rebind", rebind_uuid])
        reviewed = plan_mixed_layout_recovery(
            paths,
            event_map_path=map_path,
            active_task_rebind_uuid=rebind_uuid,
        )
        alternative = plan_mixed_layout_recovery(
            paths, event_map_path=map_path, active_task="clear"
        )
    cli_plan = _invoke_cli(root, *cli_args)
    assert cli_plan.exit_code == 0, cli_plan.output
    assert "Active task" in cli_plan.output
    assert reviewed.apply_safe is True
    assert reviewed.plan_id != alternative.plan_id
    assert reviewed.active_task_decision is not None

    before_candidate_task = candidate_paths["task-0005"].read_bytes()
    before_pointer = paths.active_task_path.read_bytes()
    before_events = {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.rglob("*.ndjson")
    }
    result = recover_task_directory_layout(
        root,
        action="apply",
        plan_id=reviewed.plan_id,
        reason="Reviewed reused-ID event and active-task attribution.",
        ledger_ref=paths.ledger_ref,
        event_map=map_path,
        active_task="clear" if decision == "clear" else None,
        active_task_rebind_uuid=rebind_uuid if decision == "rebind" else None,
    )
    assert result["result"]["status"] == "complete"
    backup = result["result"]["backup"]
    assert isinstance(backup, dict) and backup["verified"] is True
    backup_path = Path(str(backup["path"]))
    assert hashlib.sha256(backup_path.read_bytes()).hexdigest() == backup["sha256"]
    with tarfile.open(backup_path, "r:gz") as archive:
        event_member = "selected-ledger-events/" + next(iter(before_events))
        assert archive.extractfile("active-task").read() == before_pointer
        assert archive.extractfile(event_member).read() == next(
            iter(before_events.values())
        )
        assert (
            archive.extractfile("selected-ledger-data/tasks/task-0005/task.md").read()
            == before_candidate_task
        )
    if decision == "clear":
        assert not paths.active_task_path.exists()
        assert read_active_task_state_raw(paths) is None
    else:
        active = read_active_task_state_raw(paths)
        assert active is not None
        assert active.task_id == target["task_id"]
        assert active.task_uuid == rebind_uuid
    assert before_events == {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.rglob("*.ndjson")
    }
    attributions = load_event_identity_attributions(paths)
    assert all(
        attributions[str(entry["event_id"])]["basis"] == "operator_reviewed_mapping"
        for entry in entries
    )
    assert before_pointer != (
        paths.active_task_path.read_bytes() if paths.active_task_path.exists() else b""
    )


def test_mixed_recovery_requires_verified_backup_before_mutation(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import mixed_layout_journal
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    root, paths, _fork_paths, candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    map_path = tmp_path / "reviewed-event-map.yaml"
    _write_event_map(
        map_path,
        paths.ledger_ref,
        _event_map_entries(initial.unresolved_event_attributions),
    )
    plan = plan_mixed_layout_recovery(
        paths, event_map_path=map_path, active_task="clear"
    )
    active_before = paths.active_task_path.read_bytes()
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    receipt_before = receipt_path.read_bytes()
    task_path = candidate_paths["task-0005"]
    task_before = task_path.read_bytes()
    events_before = {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.rglob("*.ndjson")
    }

    def reject_backup(
        _paths: TaskledgerStoragePaths,
        _journal: dict[str, object],
        **_kwargs: object,
    ) -> None:
        raise LaunchError("backup precondition failed")

    monkeypatch.setattr(
        mixed_layout_journal._recovery_backup,
        "create_verified_recovery_backup",
        reject_backup,
    )
    with pytest.raises(LaunchError, match="backup precondition failed"):
        mixed_layout_journal.apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Test backup precondition ordering.",
            event_map_path=map_path,
            active_task="clear",
        )
    assert paths.active_task_path.read_bytes() == active_before
    assert receipt_path.read_bytes() == receipt_before
    assert task_path.read_bytes() == task_before
    assert not (root / ".ledger" / "backups" / "mixed-layout-recovery").exists()
    assert events_before == {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.rglob("*.ndjson")
    }


def test_active_task_decision_is_blocked_by_running_task_runs(tmp_path: Path) -> None:
    from taskledger.domain.run import TaskRunRecord
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    active_before = paths.active_task_path.read_bytes()
    run_directory = paths.tasks_dir / "task-0005" / "runs"
    run_directory.mkdir(parents=True)
    run_path = run_directory / "run-active-recovery.md"
    run = TaskRunRecord(
        run_id="run-active-recovery",
        task_id="task-0005",
        run_type="implementation",
    )
    write_markdown_front_matter(run_path, run.to_dict(), "")
    initial = plan_mixed_layout_recovery(paths)
    map_path = tmp_path / "reviewed-event-map.yaml"
    _write_event_map(
        map_path,
        paths.ledger_ref,
        _event_map_entries(initial.unresolved_event_attributions),
    )

    reviewed = plan_mixed_layout_recovery(
        paths, event_map_path=map_path, active_task="clear"
    )
    blocker = next(
        item
        for item in reviewed.blockers
        if item["code"] == "TASKLEDGER_REUSED_TASK_ID_ACTIVE_RUN"
    )
    assert reviewed.apply_safe is False
    assert reviewed.active_task_decision is None
    assert blocker["details"]["runs"] == [
        {"task_path": "tasks/task-0005", "run_id": "run-active-recovery"}
    ]
    assert paths.active_task_path.read_bytes() == active_before


def test_active_task_decision_rolls_back_after_apply_failure(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import task_directory_migration
    from taskledger.storage.mixed_layout_journal import apply_mixed_layout_recovery
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    map_path = tmp_path / "reviewed-event-map.yaml"
    _write_event_map(
        map_path,
        paths.ledger_ref,
        _event_map_entries(initial.unresolved_event_attributions),
    )
    action = next(
        action
        for action in initial.task_reallocations
        if action["old_alias"] == "task-0005"
    )
    proposed = action["proposed"]
    assert isinstance(proposed, dict)
    rebind_uuid = str(proposed["task_uuid"])
    plan = plan_mixed_layout_recovery(
        paths,
        event_map_path=map_path,
        active_task_rebind_uuid=rebind_uuid,
    )
    active_before = paths.active_task_path.read_bytes()
    receipt_path = paths.ledger_dir / "task-directory-migration-v5-to-v6.json"
    receipt_before = receipt_path.read_bytes()
    task_path = candidate_paths["task-0005"]
    task_before = task_path.read_bytes()
    events_before = {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.rglob("*.ndjson")
    }

    def fail_index_rebuild(_paths: TaskledgerStoragePaths) -> None:
        raise RuntimeError("failure after active-task decision")

    monkeypatch.setattr(
        task_directory_migration,
        "_mark_and_rebuild_indexes",
        fail_index_rebuild,
    )
    with pytest.raises(LaunchError, match="Mixed-layout recovery failed"):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Test transactional active-task rollback.",
            event_map_path=map_path,
            active_task_rebind_uuid=rebind_uuid,
        )
    assert paths.active_task_path.read_bytes() == active_before
    assert task_path.read_bytes() == task_before
    assert receipt_path.read_bytes() == receipt_before
    assert events_before == {
        path.relative_to(paths.events_dir).as_posix(): path.read_bytes()
        for path in paths.events_dir.rglob("*.ndjson")
    }


def test_active_task_decision_resumes_after_pointer_write(
    tmp_path: Path, monkeypatch
) -> None:
    from taskledger.storage import task_directory_migration
    from taskledger.storage.bundle_reads import read_active_task_state_raw
    from taskledger.storage.mixed_layout_journal import (
        apply_mixed_layout_recovery,
        resume_mixed_layout_recovery,
    )
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, _candidate_paths = _ttsforge_recovery_fixture(tmp_path)
    initial = plan_mixed_layout_recovery(paths)
    map_path = tmp_path / "reviewed-event-map.yaml"
    _write_event_map(
        map_path,
        paths.ledger_ref,
        _event_map_entries(initial.unresolved_event_attributions),
    )
    action = next(
        action
        for action in initial.task_reallocations
        if action["old_alias"] == "task-0005"
    )
    proposed = action["proposed"]
    assert isinstance(proposed, dict)
    rebind_uuid = str(proposed["task_uuid"])
    plan = plan_mixed_layout_recovery(
        paths,
        event_map_path=map_path,
        active_task_rebind_uuid=rebind_uuid,
    )
    mark_and_rebuild = task_directory_migration._mark_and_rebuild_indexes

    def interrupt_after_pointer_write(_paths: TaskledgerStoragePaths) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(
        task_directory_migration,
        "_mark_and_rebuild_indexes",
        interrupt_after_pointer_write,
    )
    with pytest.raises(KeyboardInterrupt):
        apply_mixed_layout_recovery(
            paths,
            plan_id=plan.plan_id,
            reason="Test active-task recovery resume.",
            event_map_path=map_path,
            active_task_rebind_uuid=rebind_uuid,
        )
    active = read_active_task_state_raw(paths)
    assert active is not None and active.task_uuid == rebind_uuid

    monkeypatch.setattr(
        task_directory_migration,
        "_mark_and_rebuild_indexes",
        mark_and_rebuild,
    )
    result = resume_mixed_layout_recovery(
        paths, plan_id=plan.plan_id, reason="Resume reviewed active-task recovery."
    )
    assert result["status"] == "complete"
    active = read_active_task_state_raw(paths)
    assert active is not None and active.task_uuid == rebind_uuid


def _mark_reused_historical_task_terminal(
    paths: TaskledgerStoragePaths,
    alias: str,
    candidate_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.storage.task_identity import inspect_legacy_identity_claims

    candidate_metadata, candidate_body = read_markdown_front_matter(candidate_path)
    candidate_created = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    candidate_metadata["updated_at"] = (
        candidate_created + timedelta(seconds=1)
    ).isoformat()
    write_markdown_front_matter(candidate_path, candidate_metadata, candidate_body)
    historical = next(
        entry
        for entry in inspect_legacy_identity_claims(paths, alias)
        if entry.legacy_task_id == alias and entry.source_kind == "uuid_task"
    )
    task_path = historical.path / "task.md"
    metadata, body = read_markdown_front_matter(task_path)
    metadata["status_stage"] = "done"
    metadata["updated_at"] = (candidate_created - timedelta(seconds=1)).isoformat()
    write_markdown_front_matter(task_path, metadata, body)


def _append_test_task_event(
    paths: TaskledgerStoragePaths,
    alias: str,
    event_id: str,
    timestamp: str,
    event_name: str,
    *,
    task_uuid: str | None = None,
    data: dict[str, str] | None = None,
) -> None:
    from taskledger.domain.event import TaskEvent
    from taskledger.storage.events import append_event

    append_event(
        paths.events_dir,
        TaskEvent(
            event_id=event_id,
            ts=timestamp,
            event=event_name,
            task_id=alias,
            actor=ActorRef(actor_type="agent", actor_name="interval-test"),
            task_uuid=task_uuid,
            data=data or {},
        ),
    )


def test_candidate_boundary_propagates_non_overlapping_lifecycle_sequence(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.events import load_events
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_path = candidates[alias]
    _mark_reused_historical_task_terminal(paths, alias, candidate_path)
    candidate_metadata, _ = read_markdown_front_matter(candidate_path)
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    boundary_at = created_at + timedelta(seconds=4)
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-candidate-created",
        boundary_at.isoformat(),
        "task.created",
        data={
            "slug": str(candidate_metadata["slug"]),
            "title": str(candidate_metadata["title"]),
        },
    )
    event_names = [
        "task.activated",
        "plan.started",
        "stage.entered",
        "lock.acquired",
        "plan.guidance.viewed",
        "plan.proposed",
        "plan.accepted",
        "implementation.started",
        "todo.started",
        "change.logged",
        "implementation.check.logged",
        "todo.completed",
        "stage.completed",
        "implementation.finished",
        "lock.released",
    ] + ["change.logged", "implementation.check.logged"] * 15
    expected_ids = []
    for index, event_name in enumerate(event_names, start=1):
        event_id = f"evt-interval-lifecycle-{index:03d}"
        expected_ids.append(event_id)
        _append_test_task_event(
            paths,
            alias,
            event_id,
            (boundary_at + timedelta(seconds=index)).isoformat(),
            event_name,
        )
    original_event_bytes = {
        path.name: path.read_bytes() for path in paths.events_dir.glob("*.ndjson")
    }

    plan = plan_mixed_layout_recovery(paths)

    resolved = {str(row["event_id"]): row for row in plan.event_attributions}
    assert len(expected_ids) >= 40
    assert all(event_id in resolved for event_id in expected_ids)
    assert all(
        resolved[event_id]["basis"] == "candidate_generation_interval"
        for event_id in expected_ids
    )
    assert not set(expected_ids).intersection(
        str(row["event_id"]) for row in plan.unresolved_event_attributions
    )
    assert original_event_bytes == {
        path.name: path.read_bytes() for path in paths.events_dir.glob("*.ndjson")
    }
    assert len(load_events(paths.events_dir)) >= len(expected_ids)


def test_out_of_order_post_creation_event_stops_interval_propagation(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_path = candidates[alias]
    _mark_reused_historical_task_terminal(paths, alias, candidate_path)
    candidate_metadata, _ = read_markdown_front_matter(candidate_path)
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    boundary_at = created_at + timedelta(seconds=4)
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-out-of-order-boundary",
        boundary_at.isoformat(),
        "task.created",
        data={
            "slug": str(candidate_metadata["slug"]),
            "title": str(candidate_metadata["title"]),
        },
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-before-discontinuity",
        (boundary_at + timedelta(seconds=5)).isoformat(),
        "change.logged",
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-out-of-order",
        (boundary_at + timedelta(seconds=3)).isoformat(),
        "change.logged",
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-after-discontinuity",
        (boundary_at + timedelta(seconds=7)).isoformat(),
        "implementation.check.logged",
    )

    plan = plan_mixed_layout_recovery(paths)

    unresolved = {str(row["event_id"]) for row in plan.unresolved_event_attributions}
    assert "evt-interval-before-discontinuity" in {
        str(row["event_id"]) for row in plan.event_attributions
    }
    assert "evt-interval-out-of-order" in unresolved
    assert "evt-interval-after-discontinuity" in unresolved


def test_unresolved_event_groups_are_deterministic_and_contiguous(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_metadata, _ = read_markdown_front_matter(candidates[alias])
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    for index in range(2):
        _append_test_task_event(
            paths,
            alias,
            f"evt-unresolved-group-{index}",
            (created_at + timedelta(seconds=4 + index)).isoformat(),
            "change.logged",
        )

    first_plan = plan_mixed_layout_recovery(paths)
    second_plan = plan_mixed_layout_recovery(paths)

    groups = [
        group
        for group in first_plan.unresolved_event_groups
        if group["stored_task_id"] == alias
    ]
    repeated_groups = [
        group
        for group in second_plan.unresolved_event_groups
        if group["stored_task_id"] == alias
    ]
    assert len(groups) == 1
    assert groups == repeated_groups
    assert groups[0]["event_count"] == 3
    assert groups[0]["event_ids"] == [
        "evt-ttsforge-ambiguous-2",
        "evt-unresolved-group-0",
        "evt-unresolved-group-1",
    ]


def test_candidate_interval_stops_at_explicit_historical_anchor(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_identity import inspect_legacy_identity_claims

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_path = candidates[alias]
    _mark_reused_historical_task_terminal(paths, alias, candidate_path)
    candidate_metadata, _ = read_markdown_front_matter(candidate_path)
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    boundary_at = created_at + timedelta(seconds=4)
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-historical-anchor-boundary",
        boundary_at.isoformat(),
        "task.created",
        data={
            "slug": str(candidate_metadata["slug"]),
            "title": str(candidate_metadata["title"]),
        },
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-before-historical-anchor",
        (boundary_at + timedelta(seconds=5)).isoformat(),
        "change.logged",
    )
    historical = next(
        entry
        for entry in inspect_legacy_identity_claims(paths, alias)
        if entry.source_kind == "uuid_task"
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-explicit-historical-anchor",
        (boundary_at + timedelta(seconds=6)).isoformat(),
        "task.updated",
        task_uuid=str(historical.task_uuid),
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-after-historical-anchor",
        (boundary_at + timedelta(seconds=7)).isoformat(),
        "implementation.check.logged",
    )

    plan = plan_mixed_layout_recovery(paths)

    resolved = {str(row["event_id"]): row for row in plan.event_attributions}
    unresolved = {str(row["event_id"]) for row in plan.unresolved_event_attributions}
    assert resolved["evt-interval-before-historical-anchor"]["basis"] == (
        "candidate_generation_interval"
    )
    assert (
        resolved["evt-interval-explicit-historical-anchor"]["basis"] == "explicit_uuid"
    )
    assert "evt-interval-after-historical-anchor" in unresolved


def test_later_generation_uuid_before_creation_metadata_remains_unresolved(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_path = candidates[alias]
    _mark_reused_historical_task_terminal(paths, alias, candidate_path)
    candidate_metadata, _ = read_markdown_front_matter(candidate_path)
    initial_plan = plan_mixed_layout_recovery(paths)
    reallocation = next(
        item for item in initial_plan.task_reallocations if item["old_alias"] == alias
    )
    proposed = reallocation["proposed"]
    assert isinstance(proposed, dict)
    proposed_uuid = str(proposed["task_uuid"])
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-later-uuid-predates-candidate",
        (created_at - timedelta(seconds=1)).isoformat(),
        "task.updated",
        task_uuid=proposed_uuid,
    )

    plan = plan_mixed_layout_recovery(paths)

    unresolved = {str(row["event_id"]) for row in plan.unresolved_event_attributions}
    resolved = {str(row["event_id"]) for row in plan.event_attributions}
    assert "evt-later-uuid-predates-candidate" in unresolved
    assert "evt-later-uuid-predates-candidate" not in resolved


def test_existing_historical_attribution_stops_interval_propagation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage import event_identity_history
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery
    from taskledger.storage.task_identity import inspect_legacy_identity_claims

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_path = candidates[alias]
    _mark_reused_historical_task_terminal(paths, alias, candidate_path)
    candidate_metadata, _ = read_markdown_front_matter(candidate_path)
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    boundary_at = created_at + timedelta(seconds=4)
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-durable-anchor-boundary",
        boundary_at.isoformat(),
        "task.created",
        data={
            "slug": str(candidate_metadata["slug"]),
            "title": str(candidate_metadata["title"]),
        },
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-before-durable-anchor",
        (boundary_at + timedelta(seconds=5)).isoformat(),
        "change.logged",
    )
    historical = next(
        entry
        for entry in inspect_legacy_identity_claims(paths, alias)
        if entry.source_kind == "uuid_task"
    )
    durable_event_id = "evt-interval-durable-historical-anchor"
    _append_test_task_event(
        paths,
        alias,
        durable_event_id,
        (boundary_at + timedelta(seconds=6)).isoformat(),
        "task.updated",
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-after-durable-anchor",
        (boundary_at + timedelta(seconds=7)).isoformat(),
        "implementation.check.logged",
    )
    monkeypatch.setattr(
        event_identity_history,
        "load_event_identity_attributions",
        lambda _paths: {
            durable_event_id: {
                "task_uuid": str(historical.task_uuid),
                "task_id_at_recovery": alias,
            }
        },
    )

    plan = plan_mixed_layout_recovery(paths)

    resolved = {str(row["event_id"]): row for row in plan.event_attributions}
    unresolved = {str(row["event_id"]) for row in plan.unresolved_event_attributions}
    assert resolved["evt-interval-before-durable-anchor"]["basis"] == (
        "candidate_generation_interval"
    )
    assert "evt-interval-after-durable-anchor" in unresolved


def test_malformed_post_creation_timestamp_stops_interval_propagation(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_path = candidates[alias]
    _mark_reused_historical_task_terminal(paths, alias, candidate_path)
    candidate_metadata, _ = read_markdown_front_matter(candidate_path)
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    boundary_at = created_at + timedelta(seconds=4)
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-malformed-boundary",
        boundary_at.isoformat(),
        "task.created",
        data={
            "slug": str(candidate_metadata["slug"]),
            "title": str(candidate_metadata["title"]),
        },
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-before-malformed-timestamp",
        (boundary_at + timedelta(seconds=1)).isoformat(),
        "change.logged",
    )
    malformed_timestamp = created_at.strftime("%Y-%m-%d") + "Tnot-a-time"
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-malformed-timestamp",
        malformed_timestamp,
        "task.updated",
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-after-malformed-timestamp",
        (boundary_at + timedelta(seconds=3)).isoformat(),
        "implementation.check.logged",
    )

    plan = plan_mixed_layout_recovery(paths)

    resolved = {str(row["event_id"]): row for row in plan.event_attributions}
    unresolved = {str(row["event_id"]) for row in plan.unresolved_event_attributions}
    assert resolved["evt-interval-before-malformed-timestamp"]["basis"] == (
        "candidate_generation_interval"
    )
    assert "evt-interval-malformed-timestamp" in unresolved
    assert "evt-interval-after-malformed-timestamp" in unresolved


def test_incompatible_second_creation_anchor_stops_interval_propagation(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta

    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.mixed_layout_recovery import plan_mixed_layout_recovery

    _root, paths, _fork_paths, candidates = _ttsforge_recovery_fixture(tmp_path)
    alias = "task-0002"
    candidate_path = candidates[alias]
    _mark_reused_historical_task_terminal(paths, alias, candidate_path)
    candidate_metadata, _ = read_markdown_front_matter(candidate_path)
    created_at = datetime.fromisoformat(
        str(candidate_metadata["created_at"]).replace("Z", "+00:00")
    )
    boundary_at = created_at + timedelta(seconds=4)
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-second-created-boundary",
        boundary_at.isoformat(),
        "task.created",
        data={
            "slug": str(candidate_metadata["slug"]),
            "title": str(candidate_metadata["title"]),
        },
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-incompatible-created-anchor",
        (boundary_at + timedelta(seconds=1)).isoformat(),
        "task.created",
        data={"slug": "other-generation", "title": "Other generation"},
    )
    _append_test_task_event(
        paths,
        alias,
        "evt-interval-after-incompatible-created-anchor",
        (boundary_at + timedelta(seconds=2)).isoformat(),
        "change.logged",
    )

    plan = plan_mixed_layout_recovery(paths)

    unresolved = {str(row["event_id"]) for row in plan.unresolved_event_attributions}
    assert "evt-interval-after-incompatible-created-anchor" in unresolved
