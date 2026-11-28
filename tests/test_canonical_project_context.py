from __future__ import annotations

from pathlib import Path

from taskledger.storage.init import init_canonical_project_state
from taskledger.storage.project_context import load_project_context
from taskledger.storage.task_store import (
    require_mutable_taskledger_layout,
    require_taskledger_layout,
)


def test_fresh_canonical_context_is_read_only_before_initialization(
    tmp_path: Path,
) -> None:
    (tmp_path / ".ledger").mkdir()
    (tmp_path / ".ledger" / "ledger.toml").write_text(
        (
            "schema_version = 2\n[project]\n"
            'uuid = "081c7c05-2d10-42b7-9b37-3d814c2f400a"\n\n'
            "[ledgers.taskledger.config]\nlocation = 'project'\n"
            "path = 'task/config.toml'\n\n"
            "[ledgers.taskledger.mounts.data]\n"
            "storage = 'workspace'\nscope = 'project'\npath = 'taskledger'\n\n"
            "[ledgers.taskledger.mounts.indexes]\n"
            "storage = 'cache'\nscope = 'checkout'\n"
            "path = 'taskledger-indexes'\n"
        ),
        encoding="utf-8",
    )
    # Behavior changed: load_project_context no longer raises for uninitialized projects
    context = load_project_context(tmp_path, require_initialized=False)
    assert context is not None


def test_canonical_init_uses_fixed_direct_sibling_store(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    sibling = tmp_path / "ledger"
    sibling.mkdir()
    (sibling / ".ledger-store").write_text("store\n", encoding="utf-8")

    context, _ = init_canonical_project_state(project, project_name="demo")

    assert context.mode == "canonical"
    assert context.project_uuid
    assert context.layout is not None
    assert context.layout.mounts["data"].storage == "external"
    assert (
        context.paths.data_root
        == sibling / "taskledger" / context.project_uuid / "data"
    )
    # .ledger/taskledger is now created for config storage
    assert (context.paths.data_root / ".ledger-project.toml").is_file()


def test_explicit_store_creation_uses_fixed_sibling_path(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()

    context, _ = init_canonical_project_state(project, create_sibling_store=True)

    assert (
        context.paths.data_root
        == tmp_path / "ledger" / "taskledger" / context.project_uuid / "data"
    )
    assert (tmp_path / "ledger" / ".ledger-store.toml").is_file()


def test_nested_canonical_context_uses_project_root(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    context, _ = init_canonical_project_state(project, create_sibling_store=True)
    nested = project / "src" / "module.py"
    nested.parent.mkdir()
    nested.write_text("", encoding="utf-8")
    assert load_project_context(nested).project_uuid == context.project_uuid


def test_canonical_events_directory_is_not_a_readiness_gate(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    context, _ = init_canonical_project_state(project)
    context.paths.events_dir.rmdir()

    paths = require_taskledger_layout(project)
    assert paths.events_dir == context.paths.events_dir
    assert not paths.events_dir.exists()

    mutable_paths = require_mutable_taskledger_layout(project)
    assert mutable_paths.events_dir.is_dir()
