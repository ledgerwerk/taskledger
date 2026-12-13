"""Read-only adapter for the layout-6 branch-scoped Taskledger paths."""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError

try:
    tomllib = importlib.import_module("tomllib")
except ModuleNotFoundError:  # pragma: no cover
    tomllib = importlib.import_module("tomli")

_LAYOUT6_REF_PATTERN = re.compile(r"^[a-zA-Z0-9._-]{1,80}$")


@dataclass(frozen=True, slots=True)
class Layout6BranchState:
    """Validated branch-scoped layout-6 selection state.

    Effects:
    pure
    """

    ref: str = "main"
    parent_ref: str | None = None
    branch_guard: str = "off"


@dataclass(frozen=True, slots=True)
class Layout6Namespace:
    """Resolve deterministic legacy paths for one layout-6 ref.

    Effects:
    pure
    """

    ref: str
    data_dir: Path
    logs_dir: Path
    indexes_dir: Path
    runtime_dir: Path

    @property
    def tasks_dir(self) -> Path:
        """Return the tasks directory for this namespace.

        Effects:
        pure
        """
        return self.data_dir / "tasks"

    @property
    def introductions_dir(self) -> Path:
        """Return the introductions directory for this namespace.

        Effects:
        pure
        """
        return self.data_dir / "intros"

    @property
    def releases_dir(self) -> Path:
        """Return the releases directory for this namespace.

        Effects:
        pure
        """
        return self.data_dir / "releases"

    @property
    def tombstones_dir(self) -> Path:
        """Return the tombstones directory for this namespace.

        Effects:
        pure
        """
        return self.data_dir / "tombstones"

    @property
    def events_dir(self) -> Path:
        """Return the events directory for this namespace.

        Effects:
        pure
        """
        return self.logs_dir / "events"

    @property
    def agent_logs_dir(self) -> Path:
        """Return the agent-log directory for this namespace.

        Effects:
        pure
        """
        return self.logs_dir / "agent-logs"

    @property
    def locks_dir(self) -> Path:
        """Return the lock directory for this namespace.

        Effects:
        pure
        """
        return self.runtime_dir / "locks"

    @property
    def active_task_path(self) -> Path:
        """Return the active-task pointer path for this namespace.

        Effects:
        pure
        """
        return self.runtime_dir / "active-task.yaml"

    @property
    def workspace_snapshots_dir(self) -> Path:
        """Return the workspace-snapshot directory for this namespace.

        Effects:
        pure
        """
        return self.runtime_dir / "workspace-snapshots"

    @property
    def repo_registry_path(self) -> Path:
        """Return the repository registry path for this namespace.

        Effects:
        pure
        """
        return self.data_dir / "repos.json"


@dataclass(frozen=True, slots=True)
class Layout6Source:
    """Discovered legacy namespaces and their selected reference.

    Effects:
    pure
    """

    selected_ref: str
    namespaces: tuple[Layout6Namespace, ...]

    @property
    def refs(self) -> tuple[str, ...]:
        """Return namespace refs in their stored deterministic order.

        Effects:
        pure
        """
        return tuple(namespace.ref for namespace in self.namespaces)

    def namespace(self, ref: str) -> Layout6Namespace:
        """Return the namespace with the requested ref.

        Effects:
        pure
        """
        for namespace in self.namespaces:
            if namespace.ref == ref:
                return namespace
        raise KeyError(ref)


def validate_layout6_ref(value: str) -> str:
    """Validate a layout-6 reference against its safe path format.

    Effects:
    pure
    """
    if not value or not _LAYOUT6_REF_PATTERN.fullmatch(value) or ".." in value:
        raise LaunchError(
            f"TASKLEDGER_LAYOUT6_STATE_INVALID: Invalid layout-6 ledger ref {value!r}.",
            code="TASKLEDGER_LAYOUT6_STATE_INVALID",
            details={"ledger_ref": value},
            remediation=["Inspect the layout-6 state.toml and source directory names."],
        )
    return value


def read_layout6_branch_state(data_root: Path) -> Layout6BranchState:
    """Read and validate the layout-6 branch state file.

    Effects:
    filesystem-read
    """
    path = _checked_path(data_root, "state.toml")
    if not path.exists():
        return Layout6BranchState()
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaunchError(
            f"TASKLEDGER_LAYOUT6_STATE_INVALID: Unable to read {path}: {exc}",
            code="TASKLEDGER_LAYOUT6_STATE_INVALID",
            details={"path": str(path)},
        ) from exc
    if not isinstance(document, dict) or document.get("schema_version", 2) != 2:
        raise LaunchError(
            f"TASKLEDGER_LAYOUT6_STATE_INVALID: Unsupported state file {path}.",
            code="TASKLEDGER_LAYOUT6_STATE_INVALID",
            details={"path": str(path)},
        )
    raw_ref = document.get("ledger_ref", "main")
    if not isinstance(raw_ref, str):
        raise LaunchError(
            f"TASKLEDGER_LAYOUT6_STATE_INVALID: ledger_ref in {path} must be a string.",
            code="TASKLEDGER_LAYOUT6_STATE_INVALID",
            details={"path": str(path)},
        )
    ref = validate_layout6_ref(raw_ref)
    raw_parent = document.get("ledger_parent_ref", "")
    if not isinstance(raw_parent, str):
        raise LaunchError(
            (
                "TASKLEDGER_LAYOUT6_STATE_INVALID: ledger_parent_ref in "
                f"{path} must be a string."
            ),
            code="TASKLEDGER_LAYOUT6_STATE_INVALID",
            details={"path": str(path)},
        )
    parent_ref = validate_layout6_ref(raw_parent) if raw_parent else None
    branch_guard = document.get("ledger_branch_guard", "off")
    if not isinstance(branch_guard, str) or branch_guard not in {
        "off",
        "warn",
        "error",
    }:
        raise LaunchError(
            f"TASKLEDGER_LAYOUT6_STATE_INVALID: Invalid ledger_branch_guard in {path}.",
            code="TASKLEDGER_LAYOUT6_STATE_INVALID",
            details={"path": str(path), "ledger_branch_guard": branch_guard},
        )
    return Layout6BranchState(
        ref=ref,
        parent_ref=parent_ref,
        branch_guard=branch_guard,
    )


def _checked_path(root: Path, *parts: str) -> Path:
    resolved_root = root.resolve(strict=False)
    candidate = root.joinpath(*parts)
    try:
        candidate.resolve(strict=False).relative_to(resolved_root)
    except ValueError as exc:
        raise LaunchError(
            (
                "TASKLEDGER_LAYOUT6_SOURCE_UNSAFE: Source path escapes mount "
                f"{root}: {candidate}"
            ),
            code="TASKLEDGER_LAYOUT6_SOURCE_UNSAFE",
            details={"root": str(root), "path": str(candidate)},
        ) from exc
    return candidate


def _refs_from_mount(root: Path, parent_name: str) -> set[str]:
    parent = _checked_path(root, parent_name)
    if not parent.exists():
        return set()
    if not parent.is_dir():
        raise LaunchError(
            f"TASKLEDGER_LAYOUT6_SOURCE_INVALID: Expected a directory at {parent}.",
            code="TASKLEDGER_LAYOUT6_SOURCE_INVALID",
            details={"path": str(parent)},
        )
    try:
        entries = tuple(parent.iterdir())
    except OSError as exc:
        raise LaunchError(
            f"TASKLEDGER_LAYOUT6_SOURCE_INVALID: Unable to inspect {parent}: {exc}",
            code="TASKLEDGER_LAYOUT6_SOURCE_INVALID",
            details={"path": str(parent)},
        ) from exc
    refs: set[str] = set()
    for entry in entries:
        ref = validate_layout6_ref(entry.name)
        checked = _checked_path(root, parent_name, ref)
        if entry.is_symlink():
            raise LaunchError(
                (
                    "TASKLEDGER_LAYOUT6_SOURCE_UNSAFE: Namespace path is a "
                    f"symlink: {entry}."
                ),
                code="TASKLEDGER_LAYOUT6_SOURCE_UNSAFE",
                details={"path": str(entry), "ledger_ref": ref},
            )
        if checked.is_dir():
            refs.add(ref)
    return refs


def discover_layout6_source(
    data_root: Path,
    logs_root: Path,
    indexes_root: Path,
    runtime_root: Path,
) -> Layout6Source:
    """Discover layout-6 namespaces without creating or changing any paths.

    Effects:
    filesystem-read
    """
    selected_ref = read_layout6_branch_state(data_root).ref
    refs = {selected_ref}
    refs.update(_refs_from_mount(data_root, "ledgers"))
    refs.update(_refs_from_mount(logs_root, "ledgers"))
    refs.update(_refs_from_mount(indexes_root, "ledgers"))
    refs.update(_refs_from_mount(runtime_root, "checkouts"))
    namespaces = tuple(
        Layout6Namespace(
            ref=ref,
            data_dir=_checked_path(data_root, "ledgers", ref),
            logs_dir=_checked_path(logs_root, "ledgers", ref),
            indexes_dir=_checked_path(indexes_root, "ledgers", ref),
            runtime_dir=_checked_path(runtime_root, "checkouts", ref),
        )
        for ref in sorted(refs)
    )
    return Layout6Source(selected_ref=selected_ref, namespaces=namespaces)


if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths
    from taskledger.storage.project_context import TaskledgerProjectContext


def discover_layout6_source_for_context(
    context: TaskledgerProjectContext,
) -> Layout6Source:
    """Discover legacy namespaces from an already loaded project context.

    Effects:
    filesystem-read
    """
    paths = context.paths
    return discover_layout6_source(
        paths.data_root,
        paths.logs_root,
        paths.indexes_root,
        paths.runtime_root,
    )


def taskledger_paths_for_layout6_namespace(
    context: TaskledgerProjectContext,
    namespace: Layout6Namespace,
) -> TaskledgerStoragePaths:
    """Build storage paths for one discovered layout-6 namespace.

    Effects:
    pure
    """
    from taskledger.storage.paths import TaskledgerStoragePaths

    paths = context.paths
    return TaskledgerStoragePaths(
        workspace_root=context.project_root,
        taskledger_root=paths.data_root,
        runtime_root=namespace.runtime_dir,
        ledger_dir=namespace.data_dir,
        project_dir=namespace.data_dir,
        introductions_dir=namespace.introductions_dir,
        releases_dir=namespace.releases_dir,
        tasks_dir=namespace.tasks_dir,
        plans_dir=namespace.data_dir / "plans",
        questions_dir=namespace.data_dir / "questions",
        runs_dir=namespace.data_dir / "runs",
        changes_dir=namespace.data_dir / "changes",
        events_dir=namespace.events_dir,
        indexes_dir=namespace.indexes_dir,
        active_task_path=namespace.active_task_path,
        actor_path=namespace.runtime_dir / "actor.yaml",
        harness_path=namespace.runtime_dir / "harness.yaml",
        active_locks_index_path=namespace.indexes_dir / "active_locks.json",
        dependencies_index_path=namespace.indexes_dir / "dependencies.json",
        introductions_index_path=namespace.indexes_dir / "introductions.json",
        project_uuid=context.project_uuid,
        source_ledger_ref=namespace.ref,
    )


def taskledger_paths_for_layout6_ref(
    context: TaskledgerProjectContext, ref: str
) -> TaskledgerStoragePaths:
    """Resolve storage paths for a layout-6 ref in the loaded context.

    Effects:
    filesystem-read
    """
    source = discover_layout6_source_for_context(context)
    return taskledger_paths_for_layout6_namespace(context, source.namespace(ref))
