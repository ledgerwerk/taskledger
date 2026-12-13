from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ledgercore.paths import find_config_upwards

from taskledger.errors import LaunchError
from taskledger.storage.project_config import load_project_config_document

CANONICAL_PROJECT_CONFIG_FILENAME = "taskledger.toml"
PROJECT_CONFIG_FILENAMES = (".taskledger.toml", CANONICAL_PROJECT_CONFIG_FILENAME)
DEFAULT_TASKLEDGER_DIR_NAME = ".taskledger"
LEGACY_PROJECT_CONFIG_FILENAME = "project.toml"


@dataclass(slots=True, frozen=True)
class ProjectLocator:
    """Located Taskledger project roots and configuration paths.

    Effects:
    pure
    """

    workspace_root: Path
    config_path: Path
    taskledger_dir: Path
    source: Literal["explicit", "dotfile", "toml", "legacy", "default", "canonical"]


@dataclass(slots=True, frozen=True)
class TaskledgerProjectProbe:
    """Probe a project boundary without resolving storage mounts.

    Effects:
    pure
    """

    project_root: Path
    source: Literal["canonical", "legacy", "none"]
    manifest_path: Path | None
    registration_present: bool
    tool_config_path: Path | None
    orphan_config_present: bool


@dataclass(slots=True, frozen=True)
class ProjectPaths:
    """Resolved project paths for Taskledger-owned project files.

    Effects:
    pure
    """

    workspace_root: Path
    project_dir: Path
    taskledger_dir: Path
    config_path: Path
    releases_dir: Path
    repos_dir: Path
    repo_index_path: Path


@dataclass(slots=True, frozen=True)
class TaskledgerStoragePaths:
    """Resolved Ledgercore mounts and Taskledger path roots.

    Effects:
    pure
    """

    workspace_root: Path
    taskledger_root: Path
    runtime_root: Path

    ledger_dir: Path
    project_dir: Path
    introductions_dir: Path
    releases_dir: Path
    tasks_dir: Path
    plans_dir: Path
    questions_dir: Path
    runs_dir: Path
    changes_dir: Path
    events_dir: Path
    indexes_dir: Path
    active_task_path: Path
    actor_path: Path
    harness_path: Path
    active_locks_index_path: Path
    dependencies_index_path: Path
    introductions_index_path: Path
    project_uuid: str | None = None

    source_ledger_ref: str | None = None


def resolve_taskledger_root(workspace_root: Path) -> Path:
    """Resolve the configured Taskledger data root.

    Effects:
    filesystem-read

    post[]: __return__.is_absolute()
    """
    return load_project_locator(workspace_root).taskledger_dir


def discover_workspace_root(start: Path) -> Path:
    """Find the enclosing project root from a starting path.

    Effects:
    filesystem-read

    post[]: __return__.is_absolute()
    """
    return probe_taskledger_project(start).project_root


def find_project_config(start: Path) -> Path | None:
    """Find a recognized project configuration above the start path.

    Effects:
    filesystem-read
    """
    start_path = start if start.is_dir() else start.parent
    return find_config_upwards(start_path, PROJECT_CONFIG_FILENAMES)


def probe_taskledger_project(start: Path) -> TaskledgerProjectProbe:
    """Probe canonical and legacy project markers from a start path.

    Effects:
    filesystem-read

    post[]: __return__.project_root.is_absolute()
    """
    start_path = start if start.is_dir() else start.parent
    for current in _search_roots(start_path):
        manifest_path = current / ".ledger" / "ledger.toml"
        if manifest_path.is_file():
            from ledgercore import LedgerCoreError, read_ledger_manifest

            try:
                manifest = read_ledger_manifest(manifest_path)
            except LedgerCoreError as exc:
                raise LaunchError(
                    "CANONICAL_MANIFEST_INVALID: Unable to read "
                    f"{manifest_path}: {exc}",
                    code="CANONICAL_MANIFEST_INVALID",
                    details={"manifest_path": str(manifest_path)},
                ) from exc
            config_path = current / ".ledger" / "taskledger" / "config.toml"
            registration_present = "taskledger" in getattr(manifest, "ledgers", {})
            return TaskledgerProjectProbe(
                project_root=current.resolve(),
                source="canonical",
                manifest_path=manifest_path.resolve(),
                registration_present=registration_present,
                tool_config_path=config_path.resolve(),
                orphan_config_present=(
                    config_path.is_file() and not registration_present
                ),
            )
    legacy_config_path = find_project_config(start_path)
    if legacy_config_path is not None:
        return TaskledgerProjectProbe(
            project_root=legacy_config_path.parent.resolve(),
            source="legacy",
            manifest_path=None,
            registration_present=False,
            tool_config_path=legacy_config_path.resolve(),
            orphan_config_present=False,
        )
    legacy_root = _find_legacy_workspace_root(start_path)
    if legacy_root is not None:
        legacy_dir = legacy_root / DEFAULT_TASKLEDGER_DIR_NAME
        legacy_config_path = legacy_dir / LEGACY_PROJECT_CONFIG_FILENAME
        return TaskledgerProjectProbe(
            project_root=legacy_root.resolve(),
            source="legacy",
            manifest_path=None,
            registration_present=False,
            tool_config_path=legacy_config_path.resolve(),
            orphan_config_present=False,
        )
    return TaskledgerProjectProbe(
        project_root=start_path.resolve(),
        source="none",
        manifest_path=None,
        registration_present=False,
        tool_config_path=None,
        orphan_config_present=False,
    )


def load_project_locator(
    start: Path,
    *,
    taskledger_dir_override: Path | None = None,
    config_filename: str = CANONICAL_PROJECT_CONFIG_FILENAME,
) -> ProjectLocator:
    """Resolve project configuration and Taskledger storage locations.

    Effects:
    filesystem-read

    post[]: __return__.workspace_root.is_absolute()
    """
    start_path = start.expanduser().resolve()
    if taskledger_dir_override is None:
        from ledgercore import locate_ledger_project

        canonical = locate_ledger_project(start_path)
        if canonical is not None and canonical.source == "canonical":
            from ledgercore import read_ledger_manifest

            manifest = read_ledger_manifest(canonical.manifest_path)
            if (
                getattr(manifest, "schema_version", None) == 3
                and "taskledger" not in manifest.ledgers
            ):
                return ProjectLocator(
                    workspace_root=canonical.project_root,
                    config_path=(
                        canonical.project_root
                        / ".ledger"
                        / "taskledger"
                        / "config.toml"
                    ),
                    taskledger_dir=canonical.project_root / ".ledger" / "taskledger",
                    source="canonical",
                )
            from taskledger.ledgercore_adapter.storage import (
                DATA_MOUNT,
                load_taskledger_ledger_layout,
            )

            bundle = load_taskledger_ledger_layout(start_path, validate_storage=False)
            layout = bundle.resolved_layout
            return ProjectLocator(
                workspace_root=canonical.project_root,
                config_path=(
                    layout.tool_config_path
                    or canonical.project_root / ".ledger" / "taskledger" / "config.toml"
                ),
                taskledger_dir=layout.mounts[DATA_MOUNT].path,
                source="canonical",
            )
    config_path = find_project_config(start_path)
    if config_path is not None:
        workspace_root = config_path.parent
        taskledger_dir = (
            _resolve_path(taskledger_dir_override, workspace_root=workspace_root)
            if taskledger_dir_override is not None
            else _taskledger_dir_from_config(config_path, workspace_root=workspace_root)
        )
        return ProjectLocator(
            workspace_root=workspace_root,
            config_path=config_path,
            taskledger_dir=taskledger_dir,
            source=(
                "explicit"
                if taskledger_dir_override is not None
                else "dotfile"
                if config_path.name.startswith(".")
                else "toml"
            ),
        )

    legacy_workspace_root = _find_legacy_workspace_root(start_path)
    if legacy_workspace_root is not None:
        legacy_config_path = (
            legacy_workspace_root
            / DEFAULT_TASKLEDGER_DIR_NAME
            / LEGACY_PROJECT_CONFIG_FILENAME
        )
        workspace_root = legacy_workspace_root
        return ProjectLocator(
            workspace_root=workspace_root,
            config_path=(
                legacy_config_path
                if legacy_config_path.exists()
                else workspace_root / config_filename
            ),
            taskledger_dir=(
                _resolve_path(taskledger_dir_override, workspace_root=workspace_root)
                if taskledger_dir_override is not None
                else workspace_root / DEFAULT_TASKLEDGER_DIR_NAME
            ),
            source="explicit" if taskledger_dir_override is not None else "legacy",
        )

    workspace_root = start_path
    return ProjectLocator(
        workspace_root=workspace_root,
        config_path=workspace_root / config_filename,
        taskledger_dir=(
            _resolve_path(taskledger_dir_override, workspace_root=workspace_root)
            if taskledger_dir_override is not None
            else workspace_root / DEFAULT_TASKLEDGER_DIR_NAME
        ),
        source="explicit" if taskledger_dir_override is not None else "default",
    )


def project_paths_for_root(
    workspace_root: Path,
    project_dir: Path,
    *,
    config_path: Path | None = None,
) -> ProjectPaths:
    """Construct project paths from explicit roots without creating files.

    Effects:
    pure
    """
    return ProjectPaths(
        workspace_root=workspace_root,
        project_dir=project_dir,
        taskledger_dir=project_dir,
        config_path=config_path or workspace_root / CANONICAL_PROJECT_CONFIG_FILENAME,
        releases_dir=project_dir / "releases",
        repos_dir=project_dir,
        repo_index_path=project_dir / "repos.json",
    )


def _search_roots(start: Path) -> tuple[Path, ...]:
    current = start if start.is_dir() else start.parent
    return (current, *current.parents)


def _find_legacy_workspace_root(start: Path) -> Path | None:
    for current in _search_roots(start):
        taskledger_dir = current / DEFAULT_TASKLEDGER_DIR_NAME
        if (taskledger_dir / "storage.yaml").exists() or (
            taskledger_dir / "ledgers"
        ).is_dir():
            return current
    return None


def _taskledger_dir_from_config(config_path: Path, *, workspace_root: Path) -> Path:
    document = load_project_config_document(config_path)
    raw_value = document.get("taskledger_dir")
    if not isinstance(raw_value, str) or not raw_value.strip():
        return workspace_root / DEFAULT_TASKLEDGER_DIR_NAME
    return _resolve_path(raw_value, workspace_root=workspace_root)


def _resolve_path(value: str | Path, *, workspace_root: Path) -> Path:
    raw_value = os.path.expandvars(os.fspath(value))
    path = Path(raw_value).expanduser()
    if not path.is_absolute():
        path = workspace_root / path
    return path.resolve()
