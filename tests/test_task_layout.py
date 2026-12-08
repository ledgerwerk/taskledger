from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.task_layout import inspect_task_directory_layout
from taskledger.storage.workspace_paths import taskledger_paths_from_context

UUID_TASK_DIR = "0190a5e0-0000-7000-8000-000000000001"


def _project(root: Path):
    context, _created = init_canonical_project_state(
        root,
        project_uuid=str(uuid4()),
        data_storage="project",
    )
    return context


def test_fresh_layout_uses_project_scoped_paths(tmp_path: Path) -> None:
    context = _project(tmp_path / "project")
    paths = taskledger_paths_from_context(context)

    assert paths.taskledger_root == context.paths.data_root
    assert paths.ledger_dir == context.paths.data_root
    assert paths.tasks_dir == context.paths.data_root / "tasks"
    assert paths.events_dir == context.paths.logs_root / "events"
    assert paths.indexes_dir == context.paths.indexes_root
    assert not (context.paths.data_root / "ledgers").exists()
    assert not (context.paths.logs_root / "ledgers").exists()
    assert not (context.paths.indexes_root / "ledgers").exists()
    assert not (context.paths.runtime_root / "checkouts").exists()
    assert not (context.paths.data_root / "state.toml").exists()


def test_layout_inspection_scans_one_project_task_namespace(tmp_path: Path) -> None:
    context = _project(tmp_path / "project")
    paths = taskledger_paths_from_context(context)
    task_dir = paths.tasks_dir / UUID_TASK_DIR
    task_dir.mkdir(parents=True)

    inspection = inspect_task_directory_layout(context.project_root)

    assert inspection.current is True
    assert len(inspection.ledgers) == 1
    assert inspection.ledgers[0].ledger_ref is None
    assert inspection.ledgers[0].uuid_dirs == (UUID_TASK_DIR,)


def test_layout_inspection_rejects_symlinked_task_directories(
    tmp_path: Path,
) -> None:
    context = _project(tmp_path / "project")
    paths = taskledger_paths_from_context(context)
    target = tmp_path / "external-task"
    target.mkdir()
    (paths.tasks_dir / "task-0001").symlink_to(target, target_is_directory=True)

    inspection = inspect_task_directory_layout(context.project_root)

    assert inspection.current is False
    assert inspection.repairable is False
    assert inspection.ledgers[0].kind == "invalid"
    assert any("symlink" in entry for entry in inspection.ledgers[0].invalid_entries)
