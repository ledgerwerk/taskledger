from __future__ import annotations

import os
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from taskledger.errors import LaunchError
from taskledger.services.git_utils import git_root, run_git
from taskledger.storage.paths import probe_taskledger_project
from taskledger.storage.project_context import load_project_context

ExternalProjectStatus = Literal[
    "eligible",
    "ambiguous_worktree",
    "uninitialized",
    "incompatible",
    "read_only",
    "not_git",
]

_SKIP_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".ledger",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".cache",
        "dist",
        "build",
        "target",
    }
)


@dataclass(frozen=True, slots=True)
class ExternalProjectCandidate:
    """One locally discovered repository and its read-only Taskledger status.

    Effects:
    pure
    """

    root: Path
    project_uuid: str | None
    project_name: str | None
    status: ExternalProjectStatus
    reason: str | None = None

    @property
    def eligible(self) -> bool:
        """Return whether the candidate has an exact initialized local ledger.

        Effects:
        pure
        """
        return self.status == "eligible"

    def to_dict(self) -> dict[str, object]:
        """Serialize discovery status with its local runtime path.

        Effects:
        pure
        """
        return {
            "root": self.root.as_posix(),
            "project_uuid": self.project_uuid,
            "project_name": self.project_name,
            "status": self.status,
            "eligible": self.eligible,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class ExternalProjectDiscovery:
    """Bounded read-only repository discovery results.

    Effects:
    pure
    """

    candidates: tuple[ExternalProjectCandidate, ...]
    truncated: bool
    scanned_entries: int
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize candidate details and explicit truncation state.

        Effects:
        pure
        """
        return {
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "truncated": self.truncated,
            "scanned_entries": self.scanned_entries,
            "warnings": list(self.warnings),
        }


def _path_without_symlinks(path: Path, *, base: Path | None = None) -> Path:
    raw = path.expanduser()
    if not raw.is_absolute():
        raw = (base or Path.cwd()) / raw
    cursor = Path(raw.anchor)
    for part in raw.parts[1:]:
        if part == "..":
            cursor = cursor.parent
        elif part != ".":
            cursor = cursor / part
            if cursor.is_symlink():
                raise LaunchError(
                    f"Repository discovery does not follow symlinks: {cursor}.",
                    details={"failure": "path_symlink", "path": str(cursor)},
                )
    resolved = Path(os.path.abspath(raw))
    if not resolved.exists():
        raise LaunchError(
            f"Repository path does not exist: {resolved}.",
            details={"failure": "path_missing", "path": str(resolved)},
        )
    return resolved


def _candidate_for_root(root: Path) -> ExternalProjectCandidate:
    repository_root = git_root(root)
    if repository_root is None or repository_root != root.resolve():
        return ExternalProjectCandidate(
            root=root,
            project_uuid=None,
            project_name=None,
            status="not_git",
            reason="Path is not the root of a Git repository.",
        )
    try:
        probe = probe_taskledger_project(repository_root)
    except LaunchError as exc:
        return ExternalProjectCandidate(
            root=repository_root,
            project_uuid=None,
            project_name=None,
            status="incompatible",
            reason=str(exc),
        )
    if probe.project_root != repository_root:
        return ExternalProjectCandidate(
            root=repository_root,
            project_uuid=None,
            project_name=None,
            status="uninitialized",
            reason=(
                "An ancestor project has Taskledger, but this repository "
                "root does not. Automatic initialization is disabled."
            ),
        )
    if probe.source == "legacy":
        return ExternalProjectCandidate(
            root=repository_root,
            project_uuid=None,
            project_name=None,
            status="incompatible",
            reason="Legacy Taskledger storage requires the Ledgermigrate handoff.",
        )
    if probe.source != "canonical" or not probe.registration_present:
        return ExternalProjectCandidate(
            root=repository_root,
            project_uuid=None,
            project_name=None,
            status="uninitialized",
            reason=(
                "Taskledger is not registered at this repository root; "
                "no initialization was performed."
            ),
        )
    try:
        context = load_project_context(repository_root, require_initialized=True)
    except LaunchError as exc:
        return ExternalProjectCandidate(
            root=repository_root,
            project_uuid=None,
            project_name=None,
            status="incompatible",
            reason=str(exc),
        )
    if context.project_root != repository_root or context.project_uuid is None:
        return ExternalProjectCandidate(
            root=repository_root,
            project_uuid=context.project_uuid,
            project_name=str(context.project_name),
            status="incompatible",
            reason=(
                "Resolved Taskledger context does not bind exactly "
                "to this repository root."
            ),
        )
    if not os.access(context.paths.data_root, os.W_OK) or not os.access(
        context.paths.runtime_root, os.W_OK
    ):
        return ExternalProjectCandidate(
            root=repository_root,
            project_uuid=context.project_uuid,
            project_name=str(context.project_name),
            status="read_only",
            reason="Resolved data or runtime mount is not writable by this process.",
        )
    return ExternalProjectCandidate(
        root=repository_root,
        project_uuid=context.project_uuid,
        project_name=str(context.project_name),
        status="eligible",
    )


def resolve_external_project(
    path: Path, *, origin_root: Path | None = None
) -> ExternalProjectCandidate:
    """Resolve one explicit path to an exact initialized local project without writes.

    Effects:
    filesystem-read
    process-execution
    """
    try:
        safe_path = _path_without_symlinks(path, base=origin_root)
    except LaunchError as exc:
        return ExternalProjectCandidate(
            root=path,
            project_uuid=None,
            project_name=None,
            status="incompatible",
            reason=str(exc),
        )
    repository_root = git_root(safe_path)
    if repository_root is None:
        return ExternalProjectCandidate(
            root=safe_path,
            project_uuid=None,
            project_name=None,
            status="not_git",
            reason="Path is not inside a Git repository.",
        )
    return _candidate_for_root(repository_root)


_WORKTREE_ENUMERATION_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class WorktreeEntry:
    """One read-only ``git worktree list`` record.

    Effects:
    pure
    """

    root: Path
    prunable: bool = False
    locked: bool = False


@dataclass(frozen=True, slots=True)
class WorktreeIdentityObservation:
    """One classified worktree root for external target identity checks.

    Effects:
    pure
    """

    root: Path
    status: Literal["target", "ignored", "absent", "conflict", "indeterminate"]
    project_uuid: str | None = None
    reason: str | None = None


def identity_verification_incomplete_error(reason: str) -> LaunchError:
    """Build the shared failure for incomplete identity verification.

    Effects:
    pure
    """
    return LaunchError(
        f"External target identity verification is incomplete: {reason}",
        code="EXTERNAL_WORK_TARGET_AMBIGUOUS",
        details={"failure": "identity_verification_incomplete"},
    )


def duplicate_identity_error(
    target_project_uuid: str, roots: Sequence[Path]
) -> LaunchError:
    """Build the shared failure listing every root carrying the expected UUID.

    Effects:
    pure
    """
    unique = sorted({path.resolve().as_posix() for path in roots})
    return LaunchError(
        f"Expected project UUID {target_project_uuid} is initialized at "
        f"multiple distinct roots: {', '.join(unique)}. Correct the project "
        "identity configuration so the UUID identifies one root before "
        "resolving this target.",
        code="EXTERNAL_WORK_TARGET_AMBIGUOUS",
        details={
            "failure": "duplicate_identity",
            "target_project_uuid": target_project_uuid,
            "roots": unique,
        },
    )


def resolve_locator_path(path: Path, *, base: Path | None = None) -> Path:
    """Resolve a persisted locator to its exact path without following symlinks.

    Effects:
    filesystem-read
    """
    return _path_without_symlinks(path, base=base)


def parse_worktree_listing(text: str) -> tuple[WorktreeEntry, ...]:
    """Parse ``git worktree list --porcelain`` output into exact entries.

    Effects:
    pure
    """
    pieces = text.split("\0") if "\0" in text else text.splitlines()
    records: list[list[str]] = []
    current: list[str] = []
    for piece in pieces:
        if piece == "":
            if current:
                records.append(current)
                current = []
            continue
        current.append(piece)
    if current:
        records.append(current)
    entries: list[WorktreeEntry] = []
    for record in records:
        head = record[0]
        if not head.startswith("worktree "):
            raise LaunchError(
                "Git worktree listing is malformed: a record does not start "
                "with a worktree entry."
            )
        root_text = head.removeprefix("worktree ")
        if not root_text:
            raise LaunchError(
                "Git worktree listing is malformed: a worktree entry has an empty path."
            )
        prunable = False
        locked = False
        for attribute in record[1:]:
            keyword = attribute.split(" ", 1)[0]
            if keyword not in {
                "bare",
                "detached",
                "branch",
                "HEAD",
                "locked",
                "prunable",
            }:
                raise LaunchError(
                    f"Git worktree listing is malformed: unknown attribute "
                    f"{attribute!r}."
                )
            if keyword == "locked":
                locked = True
            elif keyword == "prunable":
                prunable = True
        entries.append(
            WorktreeEntry(root=Path(root_text), prunable=prunable, locked=locked)
        )
    return tuple(entries)


def enumerate_worktree_entries(root: Path) -> tuple[WorktreeEntry, ...]:
    """Enumerate a repository's worktrees read-only with a bounded runtime.

    Effects:
    process-execution
    """
    try:
        result = run_git(
            root,
            "worktree",
            "list",
            "--porcelain",
            "-z",
            check=False,
            timeout=_WORKTREE_ENUMERATION_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            result = run_git(
                root,
                "worktree",
                "list",
                "--porcelain",
                check=False,
                timeout=_WORKTREE_ENUMERATION_TIMEOUT_SECONDS,
            )
    except LaunchError as exc:
        raise identity_verification_incomplete_error(str(exc)) from exc
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise identity_verification_incomplete_error(
            f"Git worktree enumeration failed in {root.as_posix()}: "
            f"{stderr or f'exit {result.returncode}'}"
        )
    try:
        entries = parse_worktree_listing(result.stdout)
    except LaunchError as exc:
        raise identity_verification_incomplete_error(str(exc)) from exc
    if not entries:
        raise identity_verification_incomplete_error(
            f"Git worktree enumeration returned no entries for {root.as_posix()}."
        )
    return entries


def _classify_auxiliary_root(
    safe_path: Path, target_project_uuid: str
) -> WorktreeIdentityObservation:
    """Classify one auxiliary worktree root by its initialized project identity.

    Effects:
    filesystem-read
    """
    try:
        with os.scandir(safe_path):
            pass
    except OSError as exc:
        return WorktreeIdentityObservation(
            root=safe_path,
            status="indeterminate",
            reason=f"Worktree checkout is unreadable: {exc}",
        )
    try:
        probe = probe_taskledger_project(safe_path)
    except LaunchError as exc:
        return WorktreeIdentityObservation(
            root=safe_path,
            status="indeterminate",
            reason=str(exc),
        )
    if probe.source == "none" or probe.project_root != safe_path.resolve():
        return WorktreeIdentityObservation(
            root=safe_path,
            status="ignored",
            reason="Live auxiliary checkout has no initialized project.",
        )
    if probe.source == "legacy":
        return WorktreeIdentityObservation(
            root=safe_path,
            status="indeterminate",
            reason="Legacy Taskledger identity cannot be verified.",
        )
    if not probe.registration_present:
        return WorktreeIdentityObservation(
            root=safe_path,
            status="ignored",
            reason="Taskledger is not registered at this auxiliary root.",
        )
    try:
        context = load_project_context(safe_path, require_initialized=True)
    except LaunchError as exc:
        try:
            load_project_context(safe_path, require_initialized=False)
        except LaunchError:
            return WorktreeIdentityObservation(
                root=safe_path,
                status="indeterminate",
                reason=str(exc),
            )
        return WorktreeIdentityObservation(
            root=safe_path,
            status="ignored",
            reason=(
                "Live auxiliary checkout carries project metadata but is "
                "not an initialized project."
            ),
        )
    if context.project_root != safe_path.resolve() or context.project_uuid is None:
        return WorktreeIdentityObservation(
            root=safe_path,
            status="indeterminate",
            reason="Auxiliary project identity does not bind exactly to this root.",
        )
    if context.project_uuid == target_project_uuid:
        return WorktreeIdentityObservation(
            root=safe_path,
            status="conflict",
            project_uuid=context.project_uuid,
            reason="Distinct initialized root carries the expected project UUID.",
        )
    return WorktreeIdentityObservation(
        root=safe_path,
        status="ignored",
        project_uuid=context.project_uuid,
        reason="Auxiliary root is an initialized project with a different identity.",
    )


def classify_worktree_identities(
    target_root: Path, target_project_uuid: str
) -> tuple[WorktreeIdentityObservation, ...]:
    """Classify every worktree root of a verified target repository.

    Auxiliary checkouts without an initialized project are ignored, confirmed
    absent checkouts are ignored without touching their metadata, and unreadable
    or symlinked roots stay indeterminate.

    Effects:
    filesystem-read
    process-execution
    """
    target_resolved = target_root.resolve()
    observations: list[WorktreeIdentityObservation] = []
    seen: set[str] = set()
    for entry in enumerate_worktree_entries(target_root):
        resolved = Path(os.path.abspath(entry.root)).resolve()
        if resolved.as_posix() in seen:
            continue
        seen.add(resolved.as_posix())
        if resolved == target_resolved:
            observations.append(
                WorktreeIdentityObservation(root=resolved, status="target")
            )
            continue
        try:
            entry.root.lstat()
        except FileNotFoundError:
            observations.append(
                WorktreeIdentityObservation(
                    root=entry.root,
                    status="absent",
                    reason="Worktree checkout is absent; stale metadata is preserved.",
                )
            )
            continue
        except OSError as exc:
            observations.append(
                WorktreeIdentityObservation(
                    root=entry.root,
                    status="indeterminate",
                    reason=f"Worktree checkout is unreadable: {exc}",
                )
            )
            continue
        try:
            safe_path = _path_without_symlinks(entry.root)
        except LaunchError as exc:
            observations.append(
                WorktreeIdentityObservation(
                    root=entry.root,
                    status="indeterminate",
                    reason=str(exc),
                )
            )
            continue
        observations.append(_classify_auxiliary_root(safe_path, target_project_uuid))
    return tuple(observations)


def verify_worktree_identities(
    target_root: Path,
    target_project_uuid: str,
    *,
    additional_same_uuid_roots: Iterable[Path] = (),
) -> tuple[WorktreeIdentityObservation, ...]:
    """Refuse duplicate or indeterminate identities among a target's worktrees.

    Effects:
    filesystem-read
    process-execution
    """
    observations = classify_worktree_identities(target_root, target_project_uuid)
    target_resolved = target_root.resolve()
    conflicts: dict[str, Path] = {}
    for observation in observations:
        if observation.status == "conflict":
            conflicts.setdefault(
                observation.root.resolve().as_posix(), observation.root.resolve()
            )
    for root in additional_same_uuid_roots:
        resolved = Path(os.path.abspath(root)).resolve()
        if resolved != target_resolved:
            conflicts.setdefault(resolved.as_posix(), resolved)
    if conflicts:
        raise duplicate_identity_error(
            target_project_uuid, [target_resolved, *conflicts.values()]
        )
    for observation in observations:
        if observation.status == "indeterminate":
            raise identity_verification_incomplete_error(
                f"worktree root {observation.root.as_posix()} could not be "
                f"classified ({observation.reason or 'identity is indeterminate'})"
            )
    return observations


@dataclass(slots=True)
class _DiscoveryState:
    started: float
    time_budget_seconds: float
    max_candidates: int
    max_entries: int
    roots: dict[str, Path] = field(default_factory=dict)
    scanned_entries: int = 0
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)

    def add_root(self, path: Path, *, require_repository_root: bool = False) -> None:
        if time.monotonic() - self.started > self.time_budget_seconds:
            self.truncated = True
            return
        try:
            safe_path = _path_without_symlinks(path)
        except LaunchError as exc:
            self.warnings.append(str(exc))
            return
        root = git_root(safe_path)
        if root is None:
            return
        root = root.resolve()
        if require_repository_root and root != safe_path.resolve():
            return
        key = root.as_posix()
        if key in self.roots:
            return
        if len(self.roots) >= self.max_candidates:
            self.truncated = True
            return
        self.roots[key] = root

    def child_directories(self, directory: Path) -> list[Path]:
        children: list[Path] = []
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if time.monotonic() - self.started > self.time_budget_seconds:
                        self.truncated = True
                        break
                    self.scanned_entries += 1
                    if self.scanned_entries > self.max_entries:
                        self.truncated = True
                        break
                    if entry.is_symlink():
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            child = Path(entry.path)
                            marker = child / ".git"
                            if (
                                entry.name not in _SKIP_DIRECTORY_NAMES
                                or marker.is_file()
                                or marker.is_dir()
                            ):
                                children.append(child)
                    except OSError:
                        continue
        except OSError as exc:
            self.warnings.append(f"Could not inspect {directory}: {exc}")
        return sorted(children, key=lambda item: item.name)

    def scan_siblings(self, origin_root: Path) -> None:
        for sibling in self.child_directories(origin_root.parent):
            if sibling.resolve() == origin_root:
                continue
            marker = sibling / ".git"
            if marker.is_file() or marker.is_dir():
                self.add_root(sibling, require_repository_root=True)
            if self.truncated:
                break

    def scan_nested(self, origin_root: Path, *, max_depth: int) -> None:
        stack: list[tuple[Path, int]] = [(origin_root, 0)]
        while stack and not self.truncated:
            directory, depth = stack.pop()
            if depth >= max_depth:
                continue
            for child in self.child_directories(directory):
                marker = child / ".git"
                if marker.is_file() or marker.is_dir():
                    self.add_root(child, require_repository_root=True)
                elif depth + 1 < max_depth:
                    stack.append((child, depth + 1))

    def scan_worktrees(self, origin_root: Path) -> None:
        if self.truncated:
            return
        try:
            entries = enumerate_worktree_entries(origin_root)
        except LaunchError as exc:
            self.warnings.append(
                f"Could not enumerate worktrees of {origin_root.as_posix()}: {exc}"
            )
            return
        for count, entry in enumerate(entries, start=1):
            if count > self.max_candidates:
                self.truncated = True
                break
            self.add_root(entry.root)

    def add_encountered(self, paths: tuple[Path, ...], *, base: Path) -> None:
        for path in paths:
            if self.truncated:
                break
            try:
                safe_path = _path_without_symlinks(path, base=base)
            except LaunchError as exc:
                self.warnings.append(str(exc))
                continue
            self.add_root(safe_path)


def _mark_ambiguous_worktrees(
    candidates: list[ExternalProjectCandidate],
) -> list[ExternalProjectCandidate]:
    by_identity: dict[str, list[int]] = {}
    for index, candidate in enumerate(candidates):
        if candidate.project_uuid is not None:
            by_identity.setdefault(candidate.project_uuid, []).append(index)
    for project_uuid, indexes in by_identity.items():
        if len({candidates[index].root for index in indexes}) < 2:
            continue
        reason = (
            f"Project UUID {project_uuid} resolves to multiple local repository roots; "
            "worktree participation is ambiguous."
        )
        for index in indexes:
            candidates[index] = replace(
                candidates[index], status="ambiguous_worktree", reason=reason
            )
    return candidates


def discover_external_projects(
    origin_root: Path,
    *,
    encountered_paths: tuple[Path, ...] = (),
    max_depth: int = 3,
    max_candidates: int = 64,
    max_entries: int = 512,
    time_budget_seconds: float = 2.0,
) -> ExternalProjectDiscovery:
    """Discover sibling, nested, known-worktree, and encountered repositories.

    Discovery is read-only, scoped to the origin and immediate siblings, and bounded
    by depth, entry, candidate, and elapsed-time limits. It does not initialize ledgers.

    Effects:
    filesystem-read
    process-execution
    system-time
    """
    if (
        max_depth < 0
        or max_candidates < 1
        or max_entries < 1
        or time_budget_seconds <= 0
    ):
        raise LaunchError("External project discovery limits must be positive.")
    origin = _path_without_symlinks(origin_root)
    origin_git_root = git_root(origin)
    if origin_git_root is None:
        raise LaunchError(f"Origin path is not inside a Git repository: {origin}.")
    origin_git_root = origin_git_root.resolve()
    state = _DiscoveryState(
        started=time.monotonic(),
        time_budget_seconds=time_budget_seconds,
        max_candidates=max_candidates,
        max_entries=max_entries,
    )
    state.add_root(origin_git_root, require_repository_root=True)
    state.scan_siblings(origin_git_root)
    state.scan_nested(origin_git_root, max_depth=max_depth)
    state.scan_worktrees(origin_git_root)
    state.add_encountered(encountered_paths, base=origin_git_root)

    candidates = [
        _candidate_for_root(root)
        for root in sorted(state.roots.values(), key=lambda item: item.as_posix())
    ]
    candidates = _mark_ambiguous_worktrees(candidates)
    ordered = tuple(
        sorted(
            candidates,
            key=lambda item: (item.root.as_posix(), item.project_uuid or ""),
        )
    )
    return ExternalProjectDiscovery(
        candidates=ordered,
        truncated=state.truncated,
        scanned_entries=state.scanned_entries,
        warnings=tuple(sorted(set(state.warnings))),
    )
