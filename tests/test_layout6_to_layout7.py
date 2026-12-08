from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from taskledger.domain.task import TaskRecord
from taskledger.ids import uuid7
from taskledger.migrations.layout6_to_layout7 import (
    apply_layout6_to_layout7,
    plan_layout6_to_layout7,
)
from taskledger.storage.frontmatter import write_markdown_front_matter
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
