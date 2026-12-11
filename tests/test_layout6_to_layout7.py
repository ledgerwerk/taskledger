from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from taskledger.domain.task import TaskRecord
from taskledger.ids import uuid7
from taskledger.migrations.layout6_to_layout7 import (
    apply_layout6_to_layout7,
    plan_layout6_to_layout7,
)
from taskledger.storage.frontmatter import (
    read_markdown_front_matter,
    write_markdown_front_matter,
)
from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.meta import read_storage_meta, write_storage_meta
from taskledger.storage.project_context import load_project_context


def _layout6_project(workspace: Path) -> tuple[Path, str]:
    context, _ = init_canonical_project_state(workspace, data_storage="project")
    namespace = "main"
    data = context.paths.data_root
    task_uuid = str(uuid7())
    task = TaskRecord(
        id="task-0001",
        slug="sample-task",
        title="Sample task",
        body="A layout-6 task.",
        task_uuid=task_uuid,
    )
    task_dir = data / "ledgers" / namespace / "tasks" / task_uuid
    metadata = task.to_dict()
    body = str(metadata.pop("body"))
    write_markdown_front_matter(task_dir / "task.md", metadata, body)
    (data / "state.toml").write_text(
        'schema_version = 2\nledger_ref = "main"\n', encoding="utf-8"
    )
    meta = read_storage_meta(context.project_root)
    assert meta is not None
    write_storage_meta(context.project_root, replace(meta, storage_layout_version=6))
    return workspace, task_uuid


def _write_layout6_task(
    data: Path,
    task_uuid: str,
    task_id: str,
    slug: str,
    *,
    parent_task_id: str | None = None,
    parent_task_uuid: str | None = None,
) -> Path:
    task = TaskRecord(
        id=task_id,
        slug=slug,
        title=slug,
        body="Layout-6 task fixture.",
        task_uuid=task_uuid,
    )
    metadata = task.to_dict()
    body = str(metadata.pop("body"))
    if parent_task_id is not None:
        metadata["parent_task_id"] = parent_task_id
    if parent_task_uuid is not None:
        metadata["parent_task_uuid"] = parent_task_uuid
    path = data / "ledgers" / "main" / "tasks" / task_uuid / "task.md"
    write_markdown_front_matter(path, metadata, body)
    return path


def _write_snapshot_run_reference(
    data: Path,
    task_uuid: str,
    task_id: str,
    snapshot_ref: str,
    *,
    run_id: str = "run-0001",
) -> None:
    run_path = data / "ledgers" / "main" / "tasks" / task_uuid / "runs" / f"{run_id}.md"
    run_path.parent.mkdir(parents=True, exist_ok=True)
    write_markdown_front_matter(
        run_path,
        {
            "run_id": run_id,
            "task_id": task_id,
            "task_uuid": task_uuid,
            "workspace_snapshot_ref": snapshot_ref,
        },
        "Run record.",
    )


def test_layout6_to_layout7_plan_is_read_only_and_apply_is_idempotent(
    tmp_path: Path,
) -> None:
    workspace, task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    before = sorted(
        path.relative_to(context.paths.data_root)
        for path in context.paths.data_root.rglob("*")
    )

    plan = plan_layout6_to_layout7(workspace)

    after = sorted(
        path.relative_to(context.paths.data_root)
        for path in context.paths.data_root.rglob("*")
    )
    assert before == after
    assert plan["status"] == "ready"
    assert plan["source"]["ledger_refs"] == ["main"]
    assert plan["source"]["task_uuid_count"] == 1
    assert not plan["blockers"]

    result = apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))

    context = load_project_context(workspace, require_initialized=False)
    assert result["status"] == "applied"
    assert (context.paths.tasks_dir / task_uuid / "task.md").is_file()
    assert not (context.paths.data_root / "state.toml").exists()
    assert not (context.paths.data_root / "ledgers").exists()
    assert not (context.paths.runtime_root / "checkouts").exists()
    meta = read_storage_meta(context.project_root)
    assert meta is not None and meta.storage_layout_version == 7
    assert result["receipt_path"]

    repeated = apply_layout6_to_layout7(workspace)
    assert repeated["status"] == "already_applied"
    assert repeated["plan_id"] == result["plan_id"]


def test_layout6_plan_and_receipt_preserve_candidate_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from taskledger.domain.active_state import ActiveTaskState
    from taskledger.domain.actor import ActorRef, HarnessRef
    from taskledger.domain.event import TaskEvent
    from taskledger.domain.lock import TaskLock
    from taskledger.storage import project_context as project_context_module
    from taskledger.storage.yaml_store import write_yaml_object

    original_load_context = project_context_module.load_project_context

    def colocated_context(root: Path, *args: object, **kwargs: object):
        loaded = original_load_context(root, *args, **kwargs)
        paths = loaded.paths
        colocated = replace(
            paths,
            runtime_root=paths.data_root,
            logs_root=paths.data_root,
            actor_path=paths.data_root / "actor.yaml",
            harness_path=paths.data_root / "harness.yaml",
            events_dir=paths.data_root / "events",
            agent_logs_dir=paths.data_root / "agent-logs",
            active_task_path=paths.data_root / "active-task.yaml",
        )
        return replace(loaded, paths=colocated)

    monkeypatch.setattr(
        project_context_module, "load_project_context", colocated_context
    )

    workspace, task_uuid = _layout6_project(tmp_path)
    context = project_context_module.load_project_context(
        workspace, require_initialized=False
    )
    data = context.paths.data_root
    namespace_runtime = data / "checkouts" / "main"
    write_yaml_object(
        namespace_runtime / "active-task.yaml",
        ActiveTaskState(task_id="task-0001", task_uuid=task_uuid).to_dict(),
    )
    write_yaml_object(
        context.paths.active_task_path,
        ActiveTaskState(task_id="task-0001", task_uuid=task_uuid).to_dict(),
    )
    write_yaml_object(
        namespace_runtime / "actor.yaml",
        ActorRef(actor_name="namespace-actor").to_dict(),
    )
    write_yaml_object(
        context.paths.actor_path,
        ActorRef(actor_name="root-actor").to_dict(),
    )
    write_yaml_object(
        namespace_runtime / "harness.yaml",
        HarnessRef(harness_id="namespace-harness", name="namespace").to_dict(),
    )
    write_yaml_object(
        context.paths.harness_path,
        HarnessRef(harness_id="root-harness", name="root").to_dict(),
    )
    expired_lock = TaskLock(
        lock_id="lock-expired",
        task_id="task-0001",
        stage="implementing",
        run_id="run-0001",
        created_at="2020-01-01T00:00:00+00:00",
        expires_at="2000-01-01T00:00:00+00:00",
        reason="expired fixture",
        holder=ActorRef(),
    )
    write_yaml_object(
        namespace_runtime / "locks" / "lock-expired.yaml",
        expired_lock.to_dict(),
    )
    existing_events = context.paths.events_dir / "existing.ndjson"
    existing_events.parent.mkdir(parents=True, exist_ok=True)
    root_event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(),
        task_uuid=task_uuid,
    )
    existing_events.write_text(
        json.dumps(root_event.to_dict()) + "\n", encoding="utf-8"
    )

    plan = plan_layout6_to_layout7(workspace)
    repeated_plan = plan_layout6_to_layout7(workspace)
    assert plan["plan_id"] == repeated_plan["plan_id"]
    source = plan["source"]
    assert isinstance(source, dict)
    assert source["active_task_selection_rule"] == [
        "explicit_override",
        "selected_ledger_ref",
        "sole_candidate",
        "ambiguous_candidates_block",
    ]
    active_target = source["active_task_target"]
    assert isinstance(active_target, dict)
    assert active_target["source_ledger_ref"] == "main"
    assert active_target["selected_by"] == "selected_ledger_ref"
    choices = {item["name"]: item for item in source["runtime_control_choices"]}
    for name in ("actor.yaml", "harness.yaml"):
        choice = choices[name]
        assert choice["selected_source_ledger_ref"] == "main"
        assert choice["selection_rule"] == [
            "selected_ledger_ref",
            "root_overlay",
            "ledger_ref",
        ]
        assert [item["source_ledger_ref"] for item in choice["candidates"]] == [
            "main",
            "__root_overlay__",
        ]
        assert choice["conflicting"] is True
    assert source["locks"]["selection_rule"] == [
        "scan_all_namespace_and_task_locks",
        "scan_root_overlay_locks",
        "no_single_source_selected",
        "active_or_malformed_blocks_migration",
    ]
    lock_candidates = source["locks"]["candidates"]
    assert any(
        item["source_ledger_ref"] == "main"
        and item["path"].endswith("lock-expired.yaml")
        and item["status"] == "expired"
        for item in lock_candidates
    )
    target = plan["target"]
    assert isinstance(target, dict)
    replacements = target["managed_replacements"]
    assert any(
        item["managed_path"] == str(context.paths.events_dir)
        and item["source_roles"] == ["logs"]
        and item["source_sha256"]
        for item in replacements
    )

    result = apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    receipt_path = Path(str(result["receipt_path"]))
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["runtime_control_choices"] == source["runtime_control_choices"]
    assert receipt["active_task_selection_rule"] == source["active_task_selection_rule"]
    assert receipt["locks"] == source["locks"]
    assert receipt["managed_replacements"] == replacements


def test_layout6_active_lock_blocks_with_source_provenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskledger.domain.actor import ActorRef
    from taskledger.domain.lock import TaskLock
    from taskledger.storage import project_context as project_context_module
    from taskledger.storage.yaml_store import write_yaml_object

    original_load_context = project_context_module.load_project_context

    def colocated_context(root: Path, *args: object, **kwargs: object):
        loaded = original_load_context(root, *args, **kwargs)
        paths = loaded.paths
        return replace(
            loaded,
            paths=replace(paths, runtime_root=paths.data_root),
        )

    monkeypatch.setattr(
        project_context_module, "load_project_context", colocated_context
    )

    workspace, _task_uuid = _layout6_project(tmp_path)
    data = project_context_module.load_project_context(
        workspace, require_initialized=False
    ).paths.data_root
    active_lock = TaskLock(
        lock_id="lock-active",
        task_id="task-0001",
        stage="implementing",
        run_id="run-0001",
        created_at="2020-01-01T00:00:00+00:00",
        expires_at="2999-01-01T00:00:00+00:00",
        reason="active fixture",
        holder=ActorRef(),
    )
    lock_path = data / "checkouts" / "main" / "locks" / "lock-active.yaml"
    write_yaml_object(lock_path, active_lock.to_dict())

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    lock_blocker = next(
        blocker
        for blocker in plan["blockers"]
        if blocker["code"] == "locks_block_migration"
    )
    assert lock_blocker["active_count"] == 1
    assert lock_blocker["candidates"] == [
        {
            "source_ledger_ref": "main",
            "path": str(lock_path),
            "status": "active",
        }
    ]


def test_layout6_display_alias_collision_and_shared_mounts_migrate_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from taskledger.domain.active_state import ActiveTaskState
    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent
    from taskledger.services.doctor import inspect_project
    from taskledger.services.task_lifecycle import create_task
    from taskledger.storage import project_context as project_context_module
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.yaml_store import load_yaml_object, write_yaml_object

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    source_task_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    source_metadata, source_body = read_markdown_front_matter(source_task_path)
    source_metadata.pop("task_uuid", None)
    write_markdown_front_matter(source_task_path, source_metadata, source_body)
    root_metadata = dict(source_metadata)
    root_metadata["task_uuid"] = first_uuid
    write_markdown_front_matter(
        data / "tasks" / first_uuid / "task.md", root_metadata, source_body
    )
    run_metadata = {"run_id": "run-0001", "task_uuid": first_uuid}
    for bundle in (
        data / "ledgers" / "main" / "tasks" / first_uuid,
        data / "tasks" / first_uuid,
    ):
        write_markdown_front_matter(
            bundle / "runs" / "run-0001.md", run_metadata, "Equivalent run record."
        )
    second_uuid = str(uuid7())
    duplicate = TaskRecord(
        id="task-0001",
        slug="sample-task-duplicate",
        title="Duplicate display alias",
        body="UUID identity disambiguates this display alias.",
        task_uuid=second_uuid,
    )
    task_dir = data / "ledgers" / "main" / "tasks" / second_uuid
    metadata = duplicate.to_dict()
    body = str(metadata.pop("body"))
    write_markdown_front_matter(task_dir / "task.md", metadata, body)
    root_only_uuid = str(uuid7())
    root_only = TaskRecord(
        id="task-0003",
        slug="root-only-task",
        title="Root-only task",
        body="Preserve root-only UUID task bundles.",
        task_uuid=root_only_uuid,
    )
    root_only_metadata = root_only.to_dict()
    root_only_body = str(root_only_metadata.pop("body"))
    write_markdown_front_matter(
        data / "tasks" / root_only_uuid / "task.md", root_only_metadata, root_only_body
    )

    child_uuid = str(uuid7())
    child_path = _write_layout6_task(
        data,
        child_uuid,
        "task-0004",
        "uuid-qualified-child",
        parent_task_id="task-0001",
        parent_task_uuid=first_uuid,
    )

    write_yaml_object(
        data / "ledgers" / "main" / "active-task.yaml",
        ActiveTaskState(task_id="task-0001", task_uuid=second_uuid).to_dict(),
    )
    write_yaml_object(
        data / "checkouts" / "main" / "active-task.yaml",
        ActiveTaskState(task_id="task-0001", task_uuid=first_uuid).to_dict(),
    )
    write_yaml_object(
        data / "active-task.yaml",
        ActiveTaskState(task_id="task-0001", task_uuid=first_uuid).to_dict(),
    )

    event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(),
        task_uuid=first_uuid,
    )
    event_path = data / "events" / "2024-01-02.ndjson"
    event_path.parent.mkdir(parents=True, exist_ok=True)
    event_path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")
    legacy_event = TaskEvent(
        ts="2024-01-03T03:04:05+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(),
        event_id="evt-layout6-history",
        task_uuid=first_uuid,
    )
    legacy_event_path = data / "ledgers" / "main" / "events" / "2024-01-03.ndjson"
    legacy_event_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_event_path.write_text(
        json.dumps(legacy_event.to_dict()) + "\n", encoding="utf-8"
    )
    snapshot_path = (
        data / "workspace-snapshots" / first_uuid / "run-0001.workspace-snapshot.json"
    )
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps({"task_uuid": first_uuid}), encoding="utf-8")

    load_context = project_context_module.load_project_context

    def colocated_context(root: Path, *args: object, **kwargs: object):
        loaded = load_context(root, *args, **kwargs)
        paths = loaded.paths
        colocated = replace(
            paths,
            runtime_root=paths.data_root,
            logs_root=paths.data_root,
            actor_path=paths.data_root / "actor.yaml",
            harness_path=paths.data_root / "harness.yaml",
            events_dir=paths.data_root / "events",
            agent_logs_dir=paths.data_root / "agent-logs",
            active_task_path=paths.data_root / "active-task.yaml",
        )
        return replace(loaded, paths=colocated)

    with monkeypatch.context() as patch:
        patch.setattr(project_context_module, "load_project_context", colocated_context)
        plan = plan_layout6_to_layout7(workspace)
        assert plan["status"] == "ready", plan["blockers"]
        deduplication = next(
            item
            for item in plan["source"]["task_bundle_deduplications"]
            if item["task_uuid"] == first_uuid
        )
        assert deduplication["deduplicated_count"] == 1
        assert deduplication["source_scopes"] == ["__root_overlay__", "main"]
        assert len(deduplication["source_paths"]) == 2
        assert plan["source"]["root_overlay"]["task_count"] == 2
        collisions = plan["source"]["alias_collisions"]
        assert any(
            item["kind"] == "display_alias_collision" and not item["blocking"]
            for item in collisions
        )
        result = apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
        assert result["status"] == "applied"
        repeated = apply_layout6_to_layout7(workspace)
        assert repeated["status"] == "already_applied"

    migrated = load_project_context(workspace, require_initialized=False)
    assert len(list(migrated.paths.tasks_dir.glob("*/task.md"))) == 4
    assert (migrated.paths.tasks_dir / root_only_uuid / "task.md").is_file()
    child_metadata, _child_body = read_markdown_front_matter(
        migrated.paths.tasks_dir / child_uuid / "task.md"
    )
    first_task_target_id = next(
        item["new_task_id"]
        for item in plan["source"]["alias_mapping"]
        if item["task_uuid"] == first_uuid
    )
    assert child_metadata["parent_task_uuid"] == first_uuid
    assert child_metadata["parent_task_id"] == first_task_target_id
    assert child_path.exists() is False
    migrated_event = migrated.paths.data_root / "events" / "2024-01-02.ndjson"
    assert migrated_event.is_file()
    event_payload = json.loads(migrated_event.read_text(encoding="utf-8"))
    assert event_payload["task_uuid"] == first_uuid
    migrated_legacy_event = migrated.paths.data_root / "events" / "2024-01-03.ndjson"
    assert migrated_legacy_event.is_file()
    legacy_payload = json.loads(migrated_legacy_event.read_text(encoding="utf-8"))
    assert legacy_payload["event_id"] == "evt-layout6-history"
    assert legacy_payload["task_uuid"] == first_uuid
    migrated_snapshot = (
        migrated.paths.data_root
        / "workspace-snapshots"
        / first_uuid
        / "run-0001.workspace-snapshot.json"
    )
    assert migrated_snapshot.is_file()
    snapshot_payload = json.loads(migrated_snapshot.read_text(encoding="utf-8"))
    assert snapshot_payload["task_uuid"] == first_uuid
    active_state = load_yaml_object(
        migrated.paths.data_root / "active-task.yaml", "active task state"
    )
    assert active_state["task_uuid"] == first_uuid

    created = create_task(
        workspace,
        title="Created after migration",
        description="Task creation works after layout repair.",
        slug="created-after-migration",
    )
    assert (migrated.paths.tasks_dir / created.task_uuid / "task.md").is_file()
    assert inspect_project(workspace)["healthy"] is True


def test_layout6_plan_blocks_conflicting_duplicate_event_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent
    from taskledger.storage import project_context as project_context_module

    workspace, task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    root_event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(),
        event_id="evt-collision",
        data={"source": "root"},
        task_uuid=task_uuid,
    )
    legacy_event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(),
        event_id="evt-collision",
        data={"source": "main"},
        task_uuid=task_uuid,
    )
    root_event_path = data / "events" / "2024-01-02.ndjson"
    root_event_path.parent.mkdir(parents=True, exist_ok=True)
    root_event_path.write_text(
        json.dumps(root_event.to_dict()) + "\n", encoding="utf-8"
    )
    legacy_event_path = data / "ledgers" / "main" / "events" / "2024-01-02.ndjson"
    legacy_event_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_event_path.write_text(
        json.dumps(legacy_event.to_dict()) + "\n", encoding="utf-8"
    )

    load_context = project_context_module.load_project_context

    def colocated_context(root: Path, *args: object, **kwargs: object):
        loaded = load_context(root, *args, **kwargs)
        paths = loaded.paths
        colocated = replace(
            paths,
            runtime_root=paths.data_root,
            logs_root=paths.data_root,
            events_dir=paths.data_root / "events",
            active_task_path=paths.data_root / "active-task.yaml",
        )
        return replace(loaded, paths=colocated)

    with monkeypatch.context() as patch:
        patch.setattr(project_context_module, "load_project_context", colocated_context)
        plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "duplicate_event_id"
        and item.get("event_id") == "evt-collision"
    )
    assert blocker["source_paths"] == sorted(
        (str(root_event_path), str(legacy_event_path))
    )
    assert blocker["source_scopes"] == ["__root_overlay__", "main"]
    assert blocker["differing_fields"] == ["data"]


def test_equivalent_duplicate_events_are_reported_and_written_once(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent

    workspace, task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    duplicate = TaskEvent(
        ts="2025-02-03T04:05:06+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(),
        event_id="evt-duplicate",
        task_uuid=task_uuid,
    )
    unique = TaskEvent(
        ts="2025-02-03T04:06:07+00:00",
        event="task.updated",
        task_id="task-0001",
        actor=ActorRef(),
        event_id="evt-unique",
        task_uuid=task_uuid,
    )
    root_path = context.paths.events_dir / "2025-02-03.ndjson"
    root_path.parent.mkdir(parents=True, exist_ok=True)
    root_path.write_text(json.dumps(duplicate.to_dict()) + "\n", encoding="utf-8")
    namespace_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / "2025-02-03.ndjson"
    )
    namespace_path.parent.mkdir(parents=True, exist_ok=True)
    namespace_path.write_text(
        "\n".join(json.dumps(event.to_dict()) for event in (duplicate, unique)) + "\n",
        encoding="utf-8",
    )

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "ready", plan["blockers"]
    deduplications = plan["source"]["event_deduplications"]
    assert len(deduplications) == 1
    assert deduplications[0]["event_id"] == "evt-duplicate"
    assert {
        deduplications[0]["canonical_source_path"],
        deduplications[0]["source_path"],
    } == {str(root_path), str(namespace_path)}

    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    migrated_events = migrated.paths.events_dir / "2025-02-03.ndjson"
    records = [json.loads(line) for line in migrated_events.read_text().splitlines()]
    assert {record["event_id"] for record in records} == {"evt-duplicate", "evt-unique"}
    assert len(records) == 2


def test_ambiguous_event_task_alias_blocks_with_source_path(tmp_path: Path) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    metadata, body = read_markdown_front_matter(first_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, metadata, body)
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")

    event = TaskEvent(
        ts="2025-02-03T04:05:06+00:00",
        event="task.updated",
        task_id="task-0037",
        actor=ActorRef(),
        event_id="evt-ambiguous",
    )
    event_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / "2025-02-03.ndjson"
    )
    event_path.parent.mkdir(parents=True, exist_ok=True)
    event_path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "blocked"
    blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "ambiguous_task_alias_reference"
    )
    assert blocker["path"] == str(event_path)
    assert blocker["field"] == "task_id"
    assert blocker["task_id"] == "task-0037"
    assert blocker["candidate_task_uuids"] == sorted((first_uuid, second_uuid))


def test_layout6_global_events_migrate_unchanged_and_deduplicate(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent

    workspace, _task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="test.global",
        task_id="*",
        actor=ActorRef(),
        event_id="evt-global",
    )
    root_path = context.paths.events_dir / "2024-01-02.ndjson"
    namespace_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / root_path.name
    )
    for path in (root_path, namespace_path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "ready", plan["blockers"]
    assert plan["source"]["global_event_count"] == 2
    assert len(plan["source"]["event_deduplications"]) == 1
    assert plan["source"]["event_deduplications"][0]["task_uuid"] is None

    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    records = [
        json.loads(line)
        for line in (migrated.paths.events_dir / root_path.name)
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(records) == 1
    assert records[0]["event_id"] == "evt-global"
    assert records[0]["task_id"] == "*"
    assert records[0].get("task_uuid") is None


def test_layout6_conflicting_global_event_duplicate_blocks(tmp_path: Path) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent

    workspace, _task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    root_event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="test.global",
        task_id="*",
        actor=ActorRef(),
        event_id="evt-global-conflict",
        data={"source": "root"},
    )
    namespace_event = replace(root_event, data={"source": "main"})
    root_path = context.paths.events_dir / "2024-01-02.ndjson"
    namespace_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / root_path.name
    )
    for path, event in ((root_path, root_event), (namespace_path, namespace_event)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "duplicate_event_id"
        and item.get("event_id") == "evt-global-conflict"
    )
    assert blocker["differing_fields"] == ["data"]


def test_layout6_global_event_with_uuid_is_a_hard_conflict(tmp_path: Path) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent

    workspace, task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="test.global",
        task_id="*",
        actor=ActorRef(),
        event_id="evt-global-uuid-conflict",
        task_uuid=task_uuid,
    )
    source_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / "2024-01-02.ndjson"
    )
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    assert any(
        item.get("code") == "global_event_uuid_conflict"
        and item.get("event_id") == "evt-global-uuid-conflict"
        for item in plan["blockers"]
    )
    assert not any(
        item.get("code") == "unresolved_task_reference" for item in plan["blockers"]
    )


def test_duplicate_tombstone_copies_with_provenance_migrate_once(
    tmp_path: Path,
) -> None:
    workspace, _ = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    tombstone_uuid = str(uuid7())
    tombstone = (
        "schema_version = 2\n"
        'object_type = "task_identity_tombstone"\n'
        f'task_uuid = "{tombstone_uuid}"\n'
        'legacy_task_id = "task-0051"\n'
        'reason = "preserved-from-legacy-next-task-counter"\n'
        'created_at = "2026-07-19T06:56:03.819837+00:00"\n'
    )
    source_path = data / "ledgers" / "main" / "tombstones" / f"{tombstone_uuid}.toml"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_text(tombstone, encoding="utf-8")
    root_path = data / "tombstones" / f"{tombstone_uuid}.toml"
    root_path.parent.mkdir(parents=True, exist_ok=True)
    root_path.write_text(
        tombstone
        + 'source_legacy_task_id = "task-0051"\n'
        + 'source_ledger_ref = "main"\n',
        encoding="utf-8",
    )

    plan = plan_layout6_to_layout7(workspace)
    assert plan["source"]["tombstone_deduplications"] == [
        {
            "kind": "tombstone",
            "task_uuid": tombstone_uuid,
            "source_paths": sorted((str(source_path), str(root_path))),
            "deduplicated_count": 1,
        }
    ]
    assert plan["status"] == "ready", plan["blockers"]
    result = apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))

    assert result["status"] == "applied"
    migrated = load_project_context(workspace, require_initialized=False)
    migrated_tombstone = (
        migrated.paths.data_root / "tombstones" / f"{tombstone_uuid}.toml"
    )
    assert migrated_tombstone.is_file()
    assert (
        migrated_tombstone.read_text(encoding="utf-8").count(
            f'task_uuid = "{tombstone_uuid}"'
        )
        == 1
    )


def test_layout6_uuid_qualified_duplicate_display_alias_rewrites_relationship(
    tmp_path: Path,
) -> None:
    workspace, first_uuid = _layout6_project(tmp_path)
    data = load_project_context(workspace, require_initialized=False).paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    first_metadata, first_body = read_markdown_front_matter(first_path)
    first_metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, first_metadata, first_body)

    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")
    child_uuid = str(uuid7())
    child_path = _write_layout6_task(
        data,
        child_uuid,
        "task-0002",
        "uuid-qualified-child",
        parent_task_id="task-0037",
        parent_task_uuid=first_uuid,
    )

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "ready", plan["blockers"]
    collision = next(
        item
        for item in plan["source"]["alias_collisions"]
        if item["source_scope"] == "main" and item["alias"] == "task-0037"
    )
    assert collision["blocking"] is False
    assert collision["candidate_task_uuids"] == sorted((first_uuid, second_uuid))
    first_alias = next(
        item["new_task_id"]
        for item in plan["source"]["alias_mapping"]
        if item["task_uuid"] == first_uuid
    )
    second_alias = next(
        item["new_task_id"]
        for item in plan["source"]["alias_mapping"]
        if item["task_uuid"] == second_uuid
    )
    assert first_alias != second_alias

    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    metadata, _body = read_markdown_front_matter(
        migrated.paths.tasks_dir / child_uuid / "task.md"
    )
    assert metadata["parent_task_uuid"] == first_uuid
    assert metadata["parent_task_id"] == first_alias
    assert metadata["parent_task_id"] != second_alias
    assert child_path.exists() is False


def test_layout6_uuid_reference_with_unknown_alias_is_rewritten_and_warned(
    tmp_path: Path,
) -> None:
    workspace, task_uuid = _layout6_project(tmp_path)
    data = load_project_context(workspace, require_initialized=False).paths.data_root
    child_uuid = str(uuid7())
    child_path = _write_layout6_task(
        data,
        child_uuid,
        "task-0002",
        "stale-alias-child",
        parent_task_id="task-9999",
        parent_task_uuid=task_uuid,
    )

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "ready", plan["blockers"]
    warning = next(
        item
        for item in plan["warnings"]
        if isinstance(item, dict) and item.get("code") == "unrecognized_alias"
    )
    assert warning["source_ledger_ref"] == "main"
    assert warning["path"] == str(child_path)
    assert warning["field"] == "parent_task_id"
    assert warning["task_id"] == "task-9999"
    assert warning["task_uuid"] == task_uuid
    target_alias = next(
        item["new_task_id"]
        for item in plan["source"]["alias_mapping"]
        if item["task_uuid"] == task_uuid
    )
    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    migrated_metadata, _body = read_markdown_front_matter(
        migrated.paths.tasks_dir / child_uuid / "task.md"
    )
    assert migrated_metadata["parent_task_uuid"] == task_uuid
    assert migrated_metadata["parent_task_id"] == target_alias
    assert migrated_metadata["parent_task_id"] != "task-9999"


def test_layout6_alias_only_duplicate_display_reference_blocks_with_candidates(
    tmp_path: Path,
) -> None:
    workspace, first_uuid = _layout6_project(tmp_path)
    data = load_project_context(workspace, require_initialized=False).paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    first_metadata, first_body = read_markdown_front_matter(first_path)
    first_metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, first_metadata, first_body)

    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")
    child_uuid = str(uuid7())
    child_path = _write_layout6_task(
        data,
        child_uuid,
        "task-0002",
        "ambiguous-child",
        parent_task_id="task-0037",
    )

    before = sorted(path.relative_to(data) for path in data.rglob("*"))
    plan = plan_layout6_to_layout7(workspace)
    after = sorted(path.relative_to(data) for path in data.rglob("*"))

    assert before == after
    assert plan["status"] == "blocked"
    blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "ambiguous_task_alias_reference"
    )
    assert blocker["source_ledger_ref"] == "main"
    assert blocker["path"] == str(child_path)
    assert blocker["field"] == "parent_task_id"
    assert blocker["task_id"] == "task-0037"
    assert blocker["candidate_task_uuids"] == sorted((first_uuid, second_uuid))


def test_layout6_divergent_task_sidecar_blocks_during_planning(
    tmp_path: Path,
) -> None:
    workspace, task_uuid = _layout6_project(tmp_path)
    data = load_project_context(workspace, require_initialized=False).paths.data_root
    namespace_task = data / "ledgers" / "main" / "tasks" / task_uuid
    metadata, body = read_markdown_front_matter(namespace_task / "task.md")
    root_task = data / "tasks" / task_uuid
    write_markdown_front_matter(root_task / "task.md", metadata, body)
    run_metadata = {"run_id": "run-0001", "task_uuid": task_uuid}
    write_markdown_front_matter(
        namespace_task / "runs" / "run-0001.md", run_metadata, "Namespace run."
    )
    write_markdown_front_matter(
        root_task / "runs" / "run-0001.md", run_metadata, "Root run."
    )

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    blocker = next(
        item for item in plan["blockers"] if item.get("code") == "divergent_task_uuid"
    )
    assert blocker["task_uuid"] == task_uuid
    assert blocker["differing_files"] == ["runs/run-0001.md"]
    assert blocker["sources"] == sorted((str(namespace_task), str(root_task)))


def test_primary_records_are_deduplicated_with_source_provenance(
    tmp_path: Path,
) -> None:
    from taskledger.domain.release import ReleaseRecord
    from taskledger.domain.task import IntroductionRecord

    workspace, task_uuid = _layout6_project(tmp_path)
    data = load_project_context(workspace, require_initialized=False).paths.data_root
    created_at = "2025-01-02T03:04:05+00:00"

    for path, intro_id, slug in (
        (data / "intros" / "intro-root.md", "intro-root", "root-policy"),
        (
            data / "ledgers" / "main" / "intros" / "intro-main.md",
            "intro-main",
            "main-policy",
        ),
    ):
        record = IntroductionRecord(
            id=intro_id,
            slug=slug,
            title="Repository policy",
            body="Keep migration deterministic.",
            created_at=created_at,
            updated_at=created_at,
            labels=("migration",),
        )
        metadata = record.to_dict()
        body = str(metadata.pop("body"))
        write_markdown_front_matter(path, metadata, body)

    for path in (
        data / "releases" / "0.1.0.md",
        data / "ledgers" / "main" / "releases" / "0.1.0.md",
    ):
        release = ReleaseRecord(
            version="0.1.0",
            boundary_task_id="task-0001",
            boundary_task_uuid=task_uuid,
            created_at=created_at,
            note="First release",
        )
        write_markdown_front_matter(path, release.to_dict(), "Release notes.")

    registry_content = b'{"repositories": []}\n'
    (data / "repos.json").write_bytes(registry_content)
    namespace_registry = data / "ledgers" / "main" / "repos.json"
    namespace_registry.parent.mkdir(parents=True, exist_ok=True)
    namespace_registry.write_bytes(registry_content)

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "ready", plan["blockers"]
    intro_deduplications = plan["source"]["introduction_deduplications"]
    assert len(intro_deduplications) == 1
    assert intro_deduplications[0]["canonical_source_path"] == str(
        data / "intros" / "intro-root.md"
    )
    assert intro_deduplications[0]["source_path"] == str(
        data / "ledgers" / "main" / "intros" / "intro-main.md"
    )
    assert len(plan["source"]["release_deduplications"]) == 1
    registry_deduplications = plan["source"]["repo_registry_deduplications"]
    assert len(registry_deduplications) == 1
    assert registry_deduplications[0]["deduplicated_count"] == 1

    result = apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    assert result["status"] == "applied"
    migrated = load_project_context(workspace, require_initialized=False)
    assert len(list(migrated.paths.introductions_dir.glob("*.md"))) == 1
    assert len(list(migrated.paths.releases_dir.glob("*.md"))) == 1
    assert (migrated.paths.data_root / "repos.json").read_bytes() == registry_content


def test_primary_record_conflicts_block_with_source_paths(tmp_path: Path) -> None:
    from taskledger.domain.release import ReleaseRecord
    from taskledger.domain.task import IntroductionRecord

    workspace, task_uuid = _layout6_project(tmp_path)
    data = load_project_context(workspace, require_initialized=False).paths.data_root
    intro_paths = [
        data / "ledgers" / "main" / "intros" / "first.md",
        data / "ledgers" / "main" / "intros" / "second.md",
    ]
    for path, title in zip(intro_paths, ("First policy", "Second policy"), strict=True):
        record = IntroductionRecord(
            id="intro-0001",
            slug="same-policy",
            title=title,
            body=title,
        )
        metadata = record.to_dict()
        body = str(metadata.pop("body"))
        write_markdown_front_matter(path, metadata, body)

    release_paths = [
        data / "releases" / "0.2.0.md",
        data / "ledgers" / "main" / "releases" / "0.2.0.md",
    ]
    for path, note in zip(release_paths, ("Root", "Namespace"), strict=True):
        release = ReleaseRecord(
            version="0.2.0",
            boundary_task_id="task-0001",
            boundary_task_uuid=task_uuid,
            note=note,
        )
        write_markdown_front_matter(path, release.to_dict(), "Release notes.")

    (data / "repos.json").write_bytes(b'{"repositories": []}\n')
    namespace_registry = data / "ledgers" / "main" / "repos.json"
    namespace_registry.parent.mkdir(parents=True, exist_ok=True)
    namespace_registry.write_bytes(b'{"repositories": ["other"]}\n')

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "blocked"
    intro_blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "ambiguous_introduction_identity"
    )
    assert intro_blocker["source_paths"] == sorted(map(str, intro_paths))
    release_blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "divergent_release_version"
    )
    assert release_blocker["sources"] == sorted(map(str, release_paths))
    assert release_blocker["source_scopes"] == ["__root_overlay__", "main"]
    registry_blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "conflicting_repo_registry"
    )
    assert registry_blocker["source_paths"] == sorted(
        (str(data / "repos.json"), str(namespace_registry))
    )


def test_layout6_ambiguous_events_have_distinct_source_diagnostics(
    tmp_path: Path,
) -> None:
    import hashlib
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    metadata, body = read_markdown_front_matter(first_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, metadata, body)
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")

    events = [
        TaskEvent(
            ts=f"2025-02-03T04:05:0{index}+00:00",
            event="task.updated",
            task_id="task-0037",
            actor=ActorRef(),
            event_id=f"evt-ambiguous-{index}",
        )
        for index in (1, 2)
    ]
    lines = [json.dumps(event.to_dict()) + "\n" for event in events]
    source_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / "2025-02-03.ndjson"
    )
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes("".join(lines).encode())

    plan = plan_layout6_to_layout7(workspace)
    rows = plan["source"]["unresolved_event_attributions"]
    assert plan["status"] == "blocked"
    assert isinstance(rows, list) and len(rows) == 2
    assert [row["line_number"] for row in rows] == [1, 2]
    assert {row["event_id"] for row in rows} == {
        "evt-ambiguous-1",
        "evt-ambiguous-2",
    }
    assert all(row["source_ledger_ref"] == "main" for row in rows)
    assert all(row["relative_path"] == "2025-02-03.ndjson" for row in rows)
    assert [row["raw_sha256"] for row in rows] == [
        hashlib.sha256(line.encode()).hexdigest() for line in lines
    ]
    assert all(
        row["candidate_task_uuids"] == sorted((first_uuid, second_uuid)) for row in rows
    )
    assert all(len(row["candidates"]) == 2 for row in rows)
    assert all(
        row["candidates"][0]["claim_strengths"] and row["candidates"][0]["source_paths"]
        for row in rows
    )
    assert (
        plan_layout6_to_layout7(workspace)["source"]["unresolved_event_attributions"]
        == rows
    )

    from typer.testing import CliRunner

    from taskledger.cli import app

    human_plan_result = CliRunner().invoke(
        app, ["--root", str(workspace), "migrate", "plan"]
    )
    assert human_plan_result.exit_code == 0, human_plan_result.stdout
    assert "taskledger migrate attribution-template" in human_plan_result.stdout
    assert "migrate plan --attribution-map" in human_plan_result.stdout

    template_path = workspace / "layout7-template.yaml"
    original_event_bytes = source_path.read_bytes()
    template_result = CliRunner().invoke(
        app,
        [
            "--root",
            str(workspace),
            "--json",
            "migrate",
            "attribution-template",
            str(template_path),
        ],
    )
    assert template_result.exit_code == 0, template_result.stdout
    template_payload = json.loads(template_result.stdout)
    assert template_payload["result_type"] == "taskledger_layout6_attribution_template"
    assert template_payload["result"]["plan_id"] == plan["plan_id"]
    assert template_payload["result"]["event_decision_count"] == 2
    template_text = template_path.read_text(encoding="utf-8")
    assert "evt-ambiguous-1" in template_text
    assert 'task_uuid: ""' in template_text
    assert source_path.read_bytes() == original_event_bytes

    repeat_template_result = CliRunner().invoke(
        app,
        [
            "--root",
            str(workspace),
            "--json",
            "migrate",
            "attribution-template",
            str(template_path),
        ],
    )
    assert repeat_template_result.exit_code != 0
    assert template_path.read_text(encoding="utf-8") == template_text

    managed_template_path = context.paths.logs_root / "layout7-template.yaml"
    managed_template_result = CliRunner().invoke(
        app,
        [
            "--root",
            str(workspace),
            "--json",
            "migrate",
            "attribution-template",
            str(managed_template_path),
        ],
    )
    assert managed_template_result.exit_code != 0
    assert not managed_template_path.exists()

    source = plan["source"]
    assert isinstance(source, dict)
    attribution_path = workspace / "layout7-attributions.yaml"
    attribution = {
        "schema_version": 1,
        "kind": "taskledger_layout6_to_layout7_attribution",
        "source_fingerprint": source["source_fingerprint"],
        "events": [
            {
                "source_ledger_ref": row["source_ledger_ref"],
                "relative_path": row["relative_path"],
                "event_id": row["event_id"],
                "raw_sha256": row["raw_sha256"],
                "task_uuid": first_uuid,
            }
            for row in rows[:1]
        ],
        "workspace_snapshots": [],
    }
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")

    partial_plan = plan_layout6_to_layout7(workspace, attribution_map=attribution_path)
    assert partial_plan["status"] == "blocked"
    partial_source = partial_plan["source"]
    assert isinstance(partial_source, dict)
    assert len(partial_source["unresolved_event_attributions"]) == 1
    assert partial_source["reviewed_attribution"]["event_decision_count"] == 1

    attribution["events"] = [
        *attribution["events"],
        {
            "source_ledger_ref": rows[1]["source_ledger_ref"],
            "relative_path": rows[1]["relative_path"],
            "event_id": rows[1]["event_id"],
            "raw_sha256": rows[1]["raw_sha256"],
            "task_uuid": second_uuid,
        },
    ]
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")

    cli_plan_result = CliRunner().invoke(
        app,
        [
            "--root",
            str(workspace),
            "--json",
            "migrate",
            "plan",
            "--attribution-map",
            str(attribution_path),
        ],
    )
    assert cli_plan_result.exit_code == 0, cli_plan_result.stdout
    cli_plan_payload = json.loads(cli_plan_result.stdout)
    assert cli_plan_payload["result"]["status"] == "ready"

    dry_run_result = CliRunner().invoke(
        app,
        [
            "--root",
            str(workspace),
            "--json",
            "migrate",
            "apply",
            "--dry-run",
            "--attribution-map",
            str(attribution_path),
        ],
    )
    assert dry_run_result.exit_code == 0, dry_run_result.stdout
    dry_run_payload = json.loads(dry_run_result.stdout)
    assert dry_run_payload["result"]["status"] == "dry_run"
    assert source_path.read_bytes() == original_event_bytes
    reviewed_plan = plan_layout6_to_layout7(workspace, attribution_map=attribution_path)
    assert reviewed_plan["status"] == "ready", reviewed_plan["blockers"]
    reviewed_source = reviewed_plan["source"]
    assert isinstance(reviewed_source, dict)
    assert (
        reviewed_source["event_resolution_summary"][
            "operator_reviewed_layout_migration"
        ]
        == 2
    )
    plan_id = reviewed_plan["plan_id"]

    attribution["events"][0]["task_uuid"] = second_uuid
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")
    changed_plan = plan_layout6_to_layout7(workspace, attribution_map=attribution_path)
    assert changed_plan["status"] == "ready", changed_plan["blockers"]
    assert changed_plan["plan_id"] != plan_id

    from taskledger.errors import LaunchError

    attribution["events"][0]["task_uuid"] = str(uuid7())
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")
    with pytest.raises(LaunchError) as error:
        plan_layout6_to_layout7(workspace, attribution_map=attribution_path)
    assert error.value.code == "TASKLEDGER_LAYOUT7_ATTRIBUTION_MAP_INVALID"

    attribution["events"][0]["task_uuid"] = second_uuid
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")

    with pytest.raises(LaunchError) as missing_before_apply:
        apply_layout6_to_layout7(workspace, plan_id=str(changed_plan["plan_id"]))
    assert missing_before_apply.value.code == "TASKLEDGER_MIGRATION_PLAN_STALE"

    attribution["events"][0]["task_uuid"] = first_uuid
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")
    with pytest.raises(LaunchError) as changed_before_apply:
        apply_layout6_to_layout7(
            workspace,
            plan_id=str(changed_plan["plan_id"]),
            attribution_map=attribution_path,
        )
    assert changed_before_apply.value.code == "TASKLEDGER_MIGRATION_PLAN_STALE"

    attribution["events"][0]["task_uuid"] = second_uuid
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")
    source_bytes = source_path.read_bytes()
    source_path.write_bytes(source_bytes + b"\n")
    with pytest.raises(LaunchError):
        apply_layout6_to_layout7(
            workspace,
            plan_id=str(changed_plan["plan_id"]),
            attribution_map=attribution_path,
        )
    source_path.write_bytes(source_bytes)
    cli_apply_result = CliRunner().invoke(
        app,
        [
            "--root",
            str(workspace),
            "--json",
            "migrate",
            "apply",
            "--plan-id",
            str(changed_plan["plan_id"]),
            "--attribution-map",
            str(attribution_path),
        ],
    )
    assert cli_apply_result.exit_code == 0, cli_apply_result.stdout
    applied_payload = json.loads(cli_apply_result.stdout)
    applied = applied_payload["result"]
    assert applied["status"] == "applied"
    backup_paths = applied["backup_paths"]
    assert isinstance(backup_paths, dict)
    logs_backup = Path(backup_paths["logs"])
    assert (
        logs_backup / "ledgers" / "main" / "events" / "2025-02-03.ndjson"
    ).read_bytes() == "".join(lines).encode()
    receipt_path = Path(applied["receipt_path"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["reviewed_attribution"]["content_sha256"]
    assert receipt["reviewed_attribution"]["event_decision_count"] == 2
    assert (
        receipt["event_resolution_summary"]["operator_reviewed_layout_migration"] == 2
    )
    assert all(
        row["basis"] == "operator_reviewed_layout_migration"
        for row in receipt["event_resolutions"]
    )

    repeated = apply_layout6_to_layout7(
        workspace,
        plan_id=str(changed_plan["plan_id"]),
        attribution_map=attribution_path,
    )
    assert repeated["status"] == "already_applied"
    with pytest.raises(LaunchError) as missing_map_error:
        apply_layout6_to_layout7(workspace, plan_id=str(changed_plan["plan_id"]))
    assert missing_map_error.value.code == "TASKLEDGER_MIGRATION_PLAN_STALE"

    attribution["events"][0]["task_uuid"] = first_uuid
    attribution_path.write_text(json.dumps(attribution), encoding="utf-8")
    with pytest.raises(LaunchError) as changed_map_error:
        apply_layout6_to_layout7(
            workspace,
            plan_id=str(changed_plan["plan_id"]),
            attribution_map=attribution_path,
        )
    assert changed_map_error.value.code == "TASKLEDGER_MIGRATION_PLAN_STALE"


def test_layout6_ambiguous_event_uses_compatible_durable_history(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent
    from taskledger.storage.event_identity_history import (
        persist_event_attribution_history,
    )

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    metadata, body = read_markdown_front_matter(first_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, metadata, body)
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")
    event = TaskEvent(
        ts="2025-02-03T04:05:06+00:00",
        event="task.updated",
        task_id="task-0037",
        actor=ActorRef(),
        event_id="evt-history-selected",
    )
    event_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / "2025-02-03.ndjson"
    )
    event_path.parent.mkdir(parents=True, exist_ok=True)
    event_path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")
    persist_event_attribution_history(
        context.paths,
        {
            "event_attributions": [
                {
                    "event_id": event.event_id,
                    "event_ts": event.ts,
                    "stored_task_id": event.task_id,
                    "stored_task_uuid": None,
                    "resolved_task_uuid": first_uuid,
                    "resolved_task_id": "task-0001",
                    "source_legacy_task_id": event.task_id,
                    "basis": "before_candidate_creation",
                }
            ],
            "transaction_id": str(uuid7()),
            "plan_id": "a" * 64,
            "completed_at": "2025-01-01T00:00:00+00:00",
            "prior_receipt": {"sha256": "b" * 64},
        },
    )

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "ready", plan["blockers"]
    assert plan["source"]["unresolved_event_attributions"] == []
    assert plan["source"]["event_resolution_summary"] == {
        "durable_event_identity_history": 1
    }
    assert plan["source"]["event_resolutions"] == [
        {
            "source_ledger_ref": "main",
            "relative_path": "2025-02-03.ndjson",
            "line_number": 1,
            "event_id": event.event_id,
            "raw_sha256": plan["source"]["event_resolutions"][0]["raw_sha256"],
            "task_uuid": first_uuid,
            "task_id": "task-0001",
            "basis": "durable_event_identity_history",
            "history_basis": "before_candidate_creation",
        }
    ]

    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    migrated_events = migrated.paths.events_dir / event_path.name
    records = [
        json.loads(line)
        for line in migrated_events.read_text(encoding="utf-8").splitlines()
    ]
    assert len(records) == 1
    assert records[0]["event_id"] == event.event_id
    assert records[0]["task_uuid"] == first_uuid
    assert records[0]["task_id"] == "task-0001"


def test_layout6_conflicting_durable_event_history_remains_blocked(
    tmp_path: Path,
) -> None:
    import json

    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent
    from taskledger.storage.event_identity_history import (
        persist_event_attribution_history,
    )

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    metadata, body = read_markdown_front_matter(first_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, metadata, body)
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")
    event = TaskEvent(
        ts="2025-02-03T04:05:06+00:00",
        event="task.updated",
        task_id="task-0037",
        actor=ActorRef(),
        event_id="evt-history-conflict",
    )
    event_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / "2025-02-03.ndjson"
    )
    event_path.parent.mkdir(parents=True, exist_ok=True)
    event_path.write_text(json.dumps(event.to_dict()) + "\n", encoding="utf-8")
    persist_event_attribution_history(
        context.paths,
        {
            "event_attributions": [
                {
                    "event_id": event.event_id,
                    "event_ts": event.ts,
                    "stored_task_id": event.task_id,
                    "stored_task_uuid": None,
                    "resolved_task_uuid": str(uuid7()),
                    "resolved_task_id": "task-0001",
                    "source_legacy_task_id": event.task_id,
                    "basis": "before_candidate_creation",
                }
            ],
            "transaction_id": str(uuid7()),
            "plan_id": "c" * 64,
            "completed_at": "2025-01-01T00:00:00+00:00",
            "prior_receipt": {"sha256": "d" * 64},
        },
    )

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "event_identity_history_conflict"
    )
    assert blocker["event_id"] == event.event_id
    assert "unknown task UUID" in blocker["reason"]


def test_agent_logs_deduplicate_equal_paths_and_preserve_unique_paths(
    tmp_path: Path,
) -> None:
    workspace, _ = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    root_log = context.paths.agent_logs_dir / "session.log"
    namespace_logs = context.paths.logs_root / "ledgers" / "main" / "agent-logs"
    namespace_log = namespace_logs / "session.log"
    unique_log = namespace_logs / "notes" / "unique.log"
    for path in (root_log, namespace_log, unique_log):
        path.parent.mkdir(parents=True, exist_ok=True)
    root_log.write_bytes(b"shared session output\n")
    namespace_log.write_bytes(b"shared session output\n")
    unique_log.write_bytes(b"unique namespace output\n")

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "ready", plan["blockers"]
    deduplications = plan["source"]["agent_log_deduplications"]
    assert len(deduplications) == 1
    assert deduplications[0]["relative_path"] == "session.log"
    assert {
        deduplications[0]["canonical_source_path"],
        deduplications[0]["source_path"],
    } == {str(root_log), str(namespace_log)}

    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    assert (migrated.paths.agent_logs_dir / "session.log").read_bytes() == (
        b"shared session output\n"
    )
    assert (migrated.paths.agent_logs_dir / "notes" / "unique.log").read_bytes() == (
        b"unique namespace output\n"
    )


def test_conflicting_agent_logs_block_with_both_source_paths(tmp_path: Path) -> None:
    workspace, _ = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    root_log = context.paths.agent_logs_dir / "session.log"
    namespace_log = (
        context.paths.logs_root / "ledgers" / "main" / "agent-logs" / "session.log"
    )
    root_log.parent.mkdir(parents=True, exist_ok=True)
    namespace_log.parent.mkdir(parents=True, exist_ok=True)
    root_log.write_bytes(b"root output\n")
    namespace_log.write_bytes(b"namespace output\n")

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "blocked"
    blocker = next(
        item for item in plan["blockers"] if item.get("code") == "conflicting_agent_log"
    )
    assert blocker["relative_path"] == "session.log"
    assert blocker["source_paths"] == sorted((str(root_log), str(namespace_log)))
    assert blocker["source_scopes"] == ["__root_overlay__", "main"]


def test_workspace_snapshots_deduplicate_by_uuid_and_rewrite_run_refs(
    tmp_path: Path,
) -> None:
    import json

    workspace, task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    snapshot_name = "run-0001.workspace-snapshot.json"
    root_snapshot = (
        context.paths.runtime_root / "workspace-snapshots" / task_uuid / snapshot_name
    )
    namespace_snapshot_root = (
        context.paths.runtime_root / "checkouts" / "main" / "workspace-snapshots"
    )
    namespace_snapshot = namespace_snapshot_root / task_uuid / snapshot_name
    unique_snapshot = namespace_snapshot_root / task_uuid / "other-snapshot.json"
    snapshot_content = json.dumps({"task_uuid": task_uuid, "files": ["README.md"]})
    for path in (root_snapshot, namespace_snapshot, unique_snapshot):
        path.parent.mkdir(parents=True, exist_ok=True)
    root_snapshot.write_text(snapshot_content, encoding="utf-8")
    namespace_snapshot.write_text(snapshot_content, encoding="utf-8")
    unique_snapshot.write_text(json.dumps({"task_uuid": task_uuid}), encoding="utf-8")

    run_path = data / "ledgers" / "main" / "tasks" / task_uuid / "runs" / "run-0001.md"
    write_markdown_front_matter(
        run_path,
        {
            "run_id": "run-0001",
            "task_id": "task-0001",
            "task_uuid": task_uuid,
            "workspace_snapshot_ref": (
                f"legacy/workspace-snapshots/task-0001/{snapshot_name}"
            ),
        },
        "Run record.",
    )

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "ready", plan["blockers"]
    deduplications = plan["source"]["workspace_snapshot_deduplications"]
    assert len(deduplications) == 1
    assert deduplications[0]["task_uuid"] == task_uuid
    assert {
        deduplications[0]["canonical_source_path"],
        deduplications[0]["source_path"],
    } == {str(root_snapshot), str(namespace_snapshot)}

    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    target = migrated.paths.runtime_root / "workspace-snapshots" / task_uuid
    assert (target / snapshot_name).read_text(encoding="utf-8") == snapshot_content
    assert (target / "other-snapshot.json").is_file()
    run_metadata, _body = read_markdown_front_matter(
        migrated.paths.tasks_dir / task_uuid / "runs" / "run-0001.md"
    )
    assert run_metadata["workspace_snapshot_ref"] == (
        f"runtime/workspace-snapshots/{task_uuid}/{snapshot_name}"
    )


def test_divergent_workspace_snapshots_block_with_target_provenance(
    tmp_path: Path,
) -> None:
    import json

    workspace, task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    snapshot_name = "run-0001.workspace-snapshot.json"
    root_snapshot = (
        context.paths.runtime_root / "workspace-snapshots" / task_uuid / snapshot_name
    )
    namespace_snapshot = (
        context.paths.runtime_root
        / "checkouts"
        / "main"
        / "workspace-snapshots"
        / task_uuid
        / snapshot_name
    )
    root_snapshot.parent.mkdir(parents=True, exist_ok=True)
    namespace_snapshot.parent.mkdir(parents=True, exist_ok=True)
    root_snapshot.write_text(
        json.dumps({"task_uuid": task_uuid, "size": 1}), encoding="utf-8"
    )
    namespace_snapshot.write_text(
        json.dumps({"task_uuid": task_uuid, "size": 2}), encoding="utf-8"
    )

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "blocked"
    blocker = next(
        item
        for item in plan["blockers"]
        if item.get("code") == "conflicting_workspace_snapshot"
    )
    assert blocker["task_uuid"] == task_uuid
    assert blocker["source_paths"] == sorted(
        (str(root_snapshot), str(namespace_snapshot))
    )
    assert blocker["source_scopes"] == ["__root_overlay__", "main"]
    expected_target = f"runtime/workspace-snapshots/{task_uuid}/{snapshot_name}"
    assert blocker["target"] == expected_target


def test_layout6_snapshot_uses_unique_run_owner_and_preserves_bytes(
    tmp_path: Path,
) -> None:
    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    metadata, body = read_markdown_front_matter(first_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, metadata, body)
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")

    relative_path = "task-0037/shared-snapshot.json"
    snapshot_path = (
        context.paths.runtime_root
        / "checkouts"
        / "main"
        / "workspace-snapshots"
        / relative_path
    )
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_bytes = b'{ "files": ["README.md"], "task_uuid": null }\n'
    snapshot_path.write_bytes(snapshot_bytes)
    snapshot_ref = f"legacy/workspace-snapshots/{relative_path}"
    _write_snapshot_run_reference(data, first_uuid, "task-0037", snapshot_ref)

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "ready", plan["blockers"]
    assert plan["source"]["workspace_snapshot_resolution_summary"] == {
        "unique_run_reference_owner": 1
    }
    resolution = plan["source"]["workspace_snapshot_resolutions"][0]
    assert resolution["task_uuid"] == first_uuid
    assert resolution["relative_path"] == relative_path
    assert resolution["basis"] == "unique_run_reference_owner"
    assert len(resolution["referenced_by"]) == 1

    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    target = migrated.paths.runtime_root / "workspace-snapshots" / first_uuid
    assert (target / snapshot_path.name).read_bytes() == snapshot_bytes


def test_layout6_ambiguous_snapshot_has_one_provenance_rich_blocker(
    tmp_path: Path,
) -> None:
    import json

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    metadata, body = read_markdown_front_matter(first_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, metadata, body)
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")

    relative_path = "task-0037/shared-snapshot.json"
    snapshot_path = (
        context.paths.runtime_root
        / "checkouts"
        / "main"
        / "workspace-snapshots"
        / relative_path
    )
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_bytes(b'{"files": [], "task_uuid": null}\n')
    snapshot_ref = f"legacy/workspace-snapshots/{relative_path}"
    for task_uuid in (first_uuid, second_uuid):
        _write_snapshot_run_reference(data, task_uuid, "task-0037", snapshot_ref)

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    snapshot_blockers = [
        blocker
        for blocker in plan["blockers"]
        if blocker.get("path") == str(snapshot_path)
    ]
    assert len(snapshot_blockers) == 1
    blocker = snapshot_blockers[0]
    assert blocker["code"] == "ambiguous_workspace_snapshot_owner"
    assert blocker["source_sha256"]
    assert blocker["candidate_task_uuids"] == sorted((first_uuid, second_uuid))
    assert len(blocker["referenced_by"]) == 2
    assert all(
        len(candidate["referenced_by"]) == 1 for candidate in blocker["candidates"]
    )
    assert not any(
        item.get("code") == "ambiguous_task_alias_reference"
        and item.get("path") == str(snapshot_path)
        for item in plan["blockers"]
    )

    source = plan["source"]
    assert isinstance(source, dict)
    attribution_path = workspace / "snapshot-attribution.yaml"
    attribution_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "taskledger_layout6_to_layout7_attribution",
                "source_fingerprint": source["source_fingerprint"],
                "events": [],
                "workspace_snapshots": [
                    {
                        "source_ledger_ref": blocker["source_ledger_ref"],
                        "relative_path": blocker["relative_path"],
                        "source_sha256": blocker["source_sha256"],
                        "task_uuid": first_uuid,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    reviewed_plan = plan_layout6_to_layout7(workspace, attribution_map=attribution_path)
    assert reviewed_plan["status"] == "ready", reviewed_plan["blockers"]
    reviewed_source = reviewed_plan["source"]
    assert isinstance(reviewed_source, dict)
    resolution = reviewed_source["workspace_snapshot_resolutions"][0]
    assert resolution["task_uuid"] == first_uuid
    assert resolution["basis"] == "operator_reviewed_layout_migration"
    assert reviewed_plan["plan_id"] != plan["plan_id"]


def test_layout6_snapshot_payload_conflicting_with_run_owner_blocks(
    tmp_path: Path,
) -> None:
    import json

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    first_path = data / "ledgers" / "main" / "tasks" / first_uuid / "task.md"
    metadata, body = read_markdown_front_matter(first_path)
    metadata["id"] = "task-0037"
    write_markdown_front_matter(first_path, metadata, body)
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0037", "duplicate-alias")

    relative_path = "task-0037/shared-snapshot.json"
    snapshot_path = (
        context.paths.runtime_root
        / "checkouts"
        / "main"
        / "workspace-snapshots"
        / relative_path
    )
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps({"task_uuid": first_uuid}), encoding="utf-8")
    snapshot_ref = f"legacy/workspace-snapshots/{relative_path}"
    _write_snapshot_run_reference(data, second_uuid, "task-0037", snapshot_ref)

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "blocked"
    blockers = [
        blocker
        for blocker in plan["blockers"]
        if blocker.get("path") == str(snapshot_path)
    ]
    assert len(blockers) == 1
    assert blockers[0]["code"] == "workspace_snapshot_owner_conflict"
    assert blockers[0]["candidate_task_uuids"] == sorted((first_uuid, second_uuid))


def test_layout6_snapshot_uses_unique_path_alias(
    tmp_path: Path,
) -> None:
    workspace, _task_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    snapshot_path = (
        context.paths.runtime_root
        / "checkouts"
        / "main"
        / "workspace-snapshots"
        / "task-0001"
        / "alias-snapshot.json"
    )
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_bytes = b'{ "files": ["README.md"] }\n'
    snapshot_path.write_bytes(snapshot_bytes)

    plan = plan_layout6_to_layout7(workspace)

    assert plan["status"] == "ready", plan["blockers"]
    assert plan["source"]["workspace_snapshot_resolution_summary"] == {
        "unique_path_alias": 1
    }
    assert plan["source"]["workspace_snapshot_resolutions"][0]["basis"] == (
        "unique_path_alias"
    )
    apply_layout6_to_layout7(workspace, plan_id=str(plan["plan_id"]))
    migrated = load_project_context(workspace, require_initialized=False)
    target = migrated.paths.runtime_root / "workspace-snapshots" / _task_uuid
    assert (target / snapshot_path.name).read_bytes() == snapshot_bytes


def test_readio_shaped_layout6_attribution_migrates_all_secondary_state(
    tmp_path: Path,
) -> None:
    import json

    from typer.testing import CliRunner

    from taskledger.cli import app
    from taskledger.domain.actor import ActorRef
    from taskledger.domain.event import TaskEvent

    workspace, first_uuid = _layout6_project(tmp_path)
    context = load_project_context(workspace, require_initialized=False)
    data = context.paths.data_root
    second_uuid = str(uuid7())
    _write_layout6_task(data, second_uuid, "task-0001", "duplicate-alias")

    global_event = TaskEvent(
        ts="2024-01-02T03:04:05+00:00",
        event="test.global",
        task_id="*",
        actor=ActorRef(),
        event_id="evt-readio-global",
    )
    global_event_path = context.paths.events_dir / "2024-01-02.ndjson"
    global_event_path.parent.mkdir(parents=True, exist_ok=True)
    global_event_bytes = (json.dumps(global_event.to_dict()) + "\n").encode()
    global_event_path.write_bytes(global_event_bytes)

    events = [
        TaskEvent(
            ts=f"2025-02-03T04:05:0{index}+00:00",
            event="task.updated",
            task_id="task-0001",
            actor=ActorRef(),
            event_id=f"evt-readio-{index}",
        )
        for index in (1, 2)
    ]
    event_path = (
        context.paths.logs_root / "ledgers" / "main" / "events" / "2025-02-03.ndjson"
    )
    event_path.parent.mkdir(parents=True, exist_ok=True)
    event_bytes = "".join(
        json.dumps(event.to_dict()) + "\n" for event in events
    ).encode()
    event_path.write_bytes(event_bytes)

    relative_snapshot_path = "task-0001/run-0003.workspace-snapshot.json"
    snapshot_path = (
        context.paths.runtime_root
        / "checkouts"
        / "main"
        / "workspace-snapshots"
        / relative_snapshot_path
    )
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_bytes = b'{ "files": ["README.md"], "task_uuid": null }\n'
    snapshot_path.write_bytes(snapshot_bytes)
    snapshot_ref = f"legacy/workspace-snapshots/{relative_snapshot_path}"
    _write_snapshot_run_reference(
        data, first_uuid, "task-0001", snapshot_ref, run_id="run-0003"
    )
    _write_snapshot_run_reference(
        data, second_uuid, "task-0001", snapshot_ref, run_id="run-0003"
    )

    plan = plan_layout6_to_layout7(workspace)
    assert plan["status"] == "blocked"
    source = plan["source"]
    assert isinstance(source, dict)
    assert source["global_event_count"] == 1
    event_rows = source["unresolved_event_attributions"]
    assert len(event_rows) == 2
    snapshot_blockers = [
        blocker
        for blocker in plan["blockers"]
        if blocker.get("code") == "ambiguous_workspace_snapshot_owner"
    ]
    assert len(snapshot_blockers) == 1
    snapshot_blocker = snapshot_blockers[0]
    assert snapshot_blocker["candidate_task_uuids"] == sorted((first_uuid, second_uuid))

    attribution_path = workspace / "readio-attribution.json"
    attribution_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "taskledger_layout6_to_layout7_attribution",
                "source_fingerprint": source["source_fingerprint"],
                "events": [
                    {
                        "source_ledger_ref": row["source_ledger_ref"],
                        "relative_path": row["relative_path"],
                        "event_id": row["event_id"],
                        "raw_sha256": row["raw_sha256"],
                        "task_uuid": owner,
                    }
                    for row, owner in zip(
                        event_rows, (first_uuid, second_uuid), strict=True
                    )
                ],
                "workspace_snapshots": [
                    {
                        "source_ledger_ref": snapshot_blocker["source_ledger_ref"],
                        "relative_path": snapshot_blocker["relative_path"],
                        "source_sha256": snapshot_blocker["source_sha256"],
                        "task_uuid": first_uuid,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    reviewed_plan = plan_layout6_to_layout7(workspace, attribution_map=attribution_path)
    assert reviewed_plan["status"] == "ready", reviewed_plan["blockers"]
    assert reviewed_plan["plan_id"] != plan["plan_id"]
    assert global_event_path.read_bytes() == global_event_bytes
    assert event_path.read_bytes() == event_bytes
    assert snapshot_path.read_bytes() == snapshot_bytes

    applied = apply_layout6_to_layout7(
        workspace,
        plan_id=str(reviewed_plan["plan_id"]),
        attribution_map=attribution_path,
    )
    assert applied["status"] == "applied"
    migrated = load_project_context(workspace, require_initialized=False)
    for task_uuid in (first_uuid, second_uuid):
        assert (migrated.paths.tasks_dir / task_uuid / "task.md").is_file()

    global_records = [
        json.loads(line)
        for line in (migrated.paths.events_dir / global_event_path.name)
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(global_records) == 1
    assert global_records[0]["event_id"] == "evt-readio-global"
    assert global_records[0]["task_id"] == "*"
    assert global_records[0].get("task_uuid") is None

    migrated_events = [
        json.loads(line)
        for line in (migrated.paths.events_dir / event_path.name)
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert {event["event_id"]: event["task_uuid"] for event in migrated_events} == {
        "evt-readio-1": first_uuid,
        "evt-readio-2": second_uuid,
    }
    target_snapshot = (
        migrated.paths.runtime_root
        / "workspace-snapshots"
        / first_uuid
        / snapshot_path.name
    )
    assert target_snapshot.read_bytes() == snapshot_bytes

    backups = applied["backup_paths"]
    assert isinstance(backups, dict)
    logs_backup = Path(backups["logs"])
    runtime_backup = Path(backups["runtime"])
    assert (
        logs_backup / "events" / global_event_path.name
    ).read_bytes() == global_event_bytes
    assert (
        logs_backup / "ledgers" / "main" / "events" / event_path.name
    ).read_bytes() == event_bytes
    assert (
        runtime_backup
        / "checkouts"
        / "main"
        / "workspace-snapshots"
        / relative_snapshot_path
    ).read_bytes() == snapshot_bytes

    receipt = json.loads(Path(applied["receipt_path"]).read_text(encoding="utf-8"))
    assert receipt["reviewed_attribution"]["event_decision_count"] == 2
    assert receipt["reviewed_attribution"]["snapshot_decision_count"] == 1
    assert (
        receipt["workspace_snapshot_resolution_summary"][
            "operator_reviewed_layout_migration"
        ]
        == 1
    )

    doctor = CliRunner().invoke(app, ["--root", str(workspace), "doctor"])
    assert doctor.exit_code == 0, doctor.stdout
    assert "healthy: true" in doctor.stdout.lower()
    repeated = apply_layout6_to_layout7(
        workspace,
        plan_id=str(reviewed_plan["plan_id"]),
        attribution_map=attribution_path,
    )
    assert repeated["status"] == "already_applied"
