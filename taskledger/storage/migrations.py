"""Historical-format detection and read-only record-schema inspection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from taskledger.domain.states import TASKLEDGER_SCHEMA_VERSION
from taskledger.storage.migration_handoff import migration_required_handoff


@dataclass(frozen=True)
class MigrationNeeded:
    """Record whose persisted schema is below the current target.

    Effects:
        pure
    """

    path: Path
    object_type: str
    current_version: int
    target_version: int


@dataclass(frozen=True)
class MigrationScanIssue:
    """Malformed durable record found during a read-only schema scan.

    Effects:
        pure
    """

    path: Path
    object_type: str
    message: str


def _migration_taskledger_paths(workspace_root: Path) -> Any:
    from taskledger.storage.paths import probe_taskledger_project

    probe = probe_taskledger_project(workspace_root)
    if probe.source == "legacy":
        raise migration_required_handoff(
            probe.project_root,
            source_format="taskledger:pre-storage-meta",
        )

    from taskledger.storage.project_context import load_project_context
    from taskledger.storage.workspace_paths import taskledger_paths_from_context

    context = load_project_context(workspace_root, require_initialized=False)
    return taskledger_paths_from_context(context)


def scan_records_for_migration(workspace_root: Path) -> list[MigrationNeeded]:
    """List records with schemas below the current target schema.

    post[]: (
        all(
            item.current_version < item.target_version
            for item in __return__
        )
    )
    Effects:
        filesystem-read
    """
    needed, _issues = inspect_records_for_migration(workspace_root)
    return needed


def inspect_records_for_migration(
    workspace_root: Path,
) -> tuple[list[MigrationNeeded], list[MigrationScanIssue]]:
    """Scan current task records for outdated schemas and malformed Markdown.

    post[]: (
        all(
            item.current_version < item.target_version
            for item in __return__[0]
        )
    )
    post[]: (
        all(
            isinstance(item, MigrationScanIssue)
            for item in __return__[1]
        )
    )
    Effects:
        filesystem-read
    """
    paths = _migration_taskledger_paths(workspace_root)
    needed: list[MigrationNeeded] = []
    issues: list[MigrationScanIssue] = []
    if not paths.tasks_dir.exists():
        return needed, issues

    for task_dir in sorted(paths.tasks_dir.iterdir()):
        if not task_dir.is_dir() or task_dir.is_symlink():
            continue
        for name, object_type in (
            ("plans", "plan"),
            ("questions", "question"),
            ("runs", "run"),
            ("changes", "change"),
            ("todos", "todo"),
            ("links", "link"),
            ("requirements", "requirement"),
            ("handoffs", "handoff"),
        ):
            _scan_dir(task_dir / name, object_type, needed, issues)
        task_md = task_dir / "task.md"
        if task_md.exists():
            _scan_file(task_md, "task", needed, issues)
    return needed, issues


def _scan_dir(
    directory: Path,
    object_type: str,
    needed: list[MigrationNeeded],
    issues: list[MigrationScanIssue],
) -> None:
    if not directory.exists():
        return
    for md_file in sorted(directory.glob("*.md")):
        _scan_file(md_file, object_type, needed, issues)


def _scan_file(
    path: Path,
    default_object_type: str,
    needed: list[MigrationNeeded],
    issues: list[MigrationScanIssue],
) -> None:
    from taskledger.storage.frontmatter import read_markdown_front_matter

    try:
        metadata, _ = read_markdown_front_matter(path)
    except Exception as exc:  # noqa: BLE001
        issues.append(
            MigrationScanIssue(
                path=path,
                object_type=default_object_type,
                message=f"Cannot parse {default_object_type} record {path}: {exc}",
            )
        )
        return
    version = metadata.get("schema_version")
    if not isinstance(version, int) or version < 1:
        return
    if version < TASKLEDGER_SCHEMA_VERSION:
        needed.append(
            MigrationNeeded(
                path=path,
                object_type=str(metadata.get("object_type", default_object_type)),
                current_version=version,
                target_version=TASKLEDGER_SCHEMA_VERSION,
            )
        )
