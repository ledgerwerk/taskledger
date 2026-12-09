from __future__ import annotations

from pathlib import Path

import pytest

from taskledger.errors import LaunchError
from taskledger.migrations.layout6_mount_topology import (
    backup_physical_mount_groups,
    compose_physical_mount_stages,
    discover_physical_mount_groups,
    fingerprint_physical_mount_groups,
    managed_replacement_candidates,
    physical_mount_stage_paths,
)
from taskledger.migrations.layout6_to_layout7 import _publish_stage


def test_co_located_mounts_group_once_and_compose_one_publish_tree(
    tmp_path: Path,
) -> None:
    persistent = tmp_path / "data"
    indexes = tmp_path / "indexes"
    persistent.mkdir()
    indexes.mkdir()
    groups, blockers = discover_physical_mount_groups(
        (
            ("data", persistent),
            ("logs", persistent),
            ("runtime", persistent),
            ("indexes", indexes),
        )
    )

    assert blockers == []
    assert len(groups) == 2
    shared = next(group for group in groups if "data" in group.logical_roles)
    assert shared.logical_roles == ("data", "logs", "runtime")

    stage_base = tmp_path / "stage"
    (stage_base / "data" / "tasks").mkdir(parents=True)
    (stage_base / "data" / "tasks" / "task.md").write_text("task", encoding="utf-8")
    (stage_base / "logs" / "events").mkdir(parents=True)
    (stage_base / "logs" / "events" / "day.ndjson").write_text(
        "event", encoding="utf-8"
    )
    (stage_base / "runtime" / "workspace-snapshots").mkdir(parents=True)
    (stage_base / "runtime" / "workspace-snapshots" / "snapshot.json").write_text(
        "snapshot", encoding="utf-8"
    )
    (stage_base / "indexes").mkdir(parents=True)
    stages = compose_physical_mount_stages(groups, stage_base)

    assert len(stages) == 2
    shared_stage = next(
        stage for group, stage in stages if "data" in group.logical_roles
    )
    assert (shared_stage / "tasks" / "task.md").read_text(encoding="utf-8") == "task"
    assert (shared_stage / "events" / "day.ndjson").read_text(
        encoding="utf-8"
    ) == "event"
    assert (shared_stage / "workspace-snapshots" / "snapshot.json").read_text(
        encoding="utf-8"
    ) == "snapshot"


def test_topology_blocks_nested_and_cache_overlaps(tmp_path: Path) -> None:
    data = tmp_path / "data"
    logs = tmp_path / "data" / "logs"
    runtime = tmp_path / "runtime"
    indexes = tmp_path / "indexes"

    _groups, blockers = discover_physical_mount_groups(
        (("data", data), ("logs", logs), ("runtime", runtime), ("indexes", indexes))
    )
    assert blockers[0]["code"] == "unsupported_mount_overlap"

    _groups, blockers = discover_physical_mount_groups(
        (("data", data), ("logs", logs), ("runtime", runtime), ("indexes", data))
    )
    assert blockers[0]["code"] == "invalid_mount_binding"

    nested_indexes = data / "indexes"
    _groups, blockers = discover_physical_mount_groups(
        (
            ("data", data),
            ("logs", tmp_path / "logs"),
            ("runtime", runtime),
            ("indexes", nested_indexes),
        )
    )
    assert blockers[0]["code"] == "invalid_mount_binding"


def test_unique_backup_and_managed_replacement_evidence(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    for name in ("plans", "questions", "runs", "changes", "workspace-snapshots"):
        (root / name).mkdir()
    (root / "events").mkdir()
    (root / "events" / "day.ndjson").write_text("old", encoding="utf-8")
    indexes = tmp_path / "indexes"
    indexes.mkdir()
    groups, blockers = discover_physical_mount_groups(
        (("data", root), ("logs", root), ("runtime", root), ("indexes", indexes))
    )
    assert blockers == []

    fingerprint = fingerprint_physical_mount_groups(groups, blockers)
    assert fingerprint == fingerprint_physical_mount_groups(tuple(reversed(groups)), [])
    backup_paths, backups = backup_physical_mount_groups(groups, fingerprint)
    assert backup_paths["data"] == backup_paths["logs"] == backup_paths["runtime"]
    assert len(backups) == 2
    assert Path(backup_paths["data"]).is_dir()

    managed = managed_replacement_candidates(groups)
    event_entry = next(
        item for item in managed if Path(item["managed_path"]).name == "events"
    )
    assert event_entry["replacement_allowed"] is True
    assert event_entry["source_sha256"]

    reserved = {Path(item["managed_path"]).name: item for item in managed}
    for name in ("plans", "questions", "runs", "changes"):
        assert reserved[name]["source_roles"] == ["data"]
    assert reserved["workspace-snapshots"]["source_roles"] == ["runtime"]


def test_publish_rejects_managed_target_changed_after_plan(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    destination = target / "events"
    destination.write_text("changed", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "events").write_text("merged", encoding="utf-8")

    with pytest.raises(LaunchError) as error:
        _publish_stage(
            stage,
            target,
            managed_replacements={destination: "planned-old-digest"},
        )
    assert error.value.code == "TASKLEDGER_MIGRATION_PLAN_STALE"


def test_planned_publication_runs_once_for_each_physical_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from taskledger.migrations import layout6_to_layout7 as migration

    data_root = tmp_path / "data"
    indexes_root = tmp_path / "indexes"
    groups, blockers = discover_physical_mount_groups(
        (
            ("data", data_root),
            ("logs", data_root),
            ("runtime", data_root),
            ("indexes", indexes_root),
        )
    )
    assert blockers == []
    stage_base = tmp_path / "stage"
    for group, staged_root in physical_mount_stage_paths(groups, stage_base):
        if "data" in group.logical_roles:
            (staged_root / "tasks").mkdir(parents=True)
            (staged_root / "tasks" / "task.md").write_text("task", encoding="utf-8")
            (staged_root / "events").mkdir()
            (staged_root / "events" / "day.ndjson").write_text(
                "event", encoding="utf-8"
            )
            (staged_root / "workspace-snapshots").mkdir()
        else:
            staged_root.mkdir(parents=True)
            (staged_root / "tasks.json").write_text("{}", encoding="utf-8")

    marker = stage_base / "stage-complete.json"
    marker.write_text(
        json.dumps(
            {
                "plan_id": "plan-test",
                "stage_digest": migration._stage_digest(stage_base, marker),
            }
        ),
        encoding="utf-8",
    )
    plan = {
        "plan_id": "plan-test",
        "target": {"managed_replacements": [], "managed_deletions": []},
    }
    original_publish = migration._publish_stage
    published_roots: list[Path] = []

    def record_publish(
        stage: Path,
        mount_root: Path,
        *,
        managed_replacements: dict[Path, str],
    ) -> None:
        published_roots.append(mount_root)
        original_publish(stage, mount_root, managed_replacements=managed_replacements)

    monkeypatch.setattr(migration, "_publish_stage", record_publish)
    monkeypatch.setattr(
        migration,
        "compose_physical_mount_stages",
        lambda *_args: pytest.fail(
            "publication must reuse the verified composed stages"
        ),
    )
    migration._publish_planned_mounts(plan, groups, stage_base, "f" * 64)

    assert published_roots == [group.root for group in groups]
    assert (data_root / "tasks" / "task.md").read_text(encoding="utf-8") == "task"
    assert (data_root / "events" / "day.ndjson").read_text(encoding="utf-8") == "event"
    assert (indexes_root / "tasks.json").read_text(encoding="utf-8") == "{}"


def test_publish_rejects_unmanaged_target_conflicts_without_overwriting(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    unmanaged = target / "notes.txt"
    unmanaged.write_text("preserve", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "notes.txt").write_text("replace", encoding="utf-8")

    with pytest.raises(LaunchError) as error:
        _publish_stage(stage, target, managed_replacements={})

    assert error.value.code == "TASKLEDGER_LAYOUT7_TARGET_CONFLICT"
    assert unmanaged.read_text(encoding="utf-8") == "preserve"
