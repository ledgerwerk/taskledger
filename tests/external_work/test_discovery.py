from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from taskledger.services import external_work_discovery
from taskledger.services.external_work_discovery import (
    ExternalProjectCandidate,
    ExternalProjectDiscovery,
    discover_external_projects,
    resolve_external_project,
)
from taskledger.storage.init import init_canonical_project_state


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", path.as_posix()], check=True)
    return path


def _initialized_repo(path: Path, *, sibling_store: bool = False) -> Path:
    root = _git_repo(path)
    init_canonical_project_state(
        root,
        project_name=root.name,
        create_sibling_store=sibling_store,
        data_storage="project" if not sibling_store else "external",
    )
    return root


def _candidate(
    discovery: ExternalProjectDiscovery, root: Path
) -> ExternalProjectCandidate:
    return next(
        candidate for candidate in discovery.candidates if candidate.root == root
    )


def test_discovery_finds_origin_sibling_and_nested_repositories_read_only(
    tmp_path: Path,
) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    sibling = _initialized_repo(tmp_path / "sibling", sibling_store=True)
    uninitialized = _git_repo(tmp_path / "uninitialized")
    nested = _git_repo(origin / "vendor" / "nested")
    external = _git_repo(tmp_path / "outside" / "external")
    (origin / "vendor-link").symlink_to(external, target_is_directory=True)
    before = tuple(
        sorted(path.relative_to(uninitialized) for path in uninitialized.rglob("*"))
    )

    discovery = discover_external_projects(origin)

    assert _candidate(discovery, origin).status == "eligible"
    assert _candidate(discovery, sibling).status == "eligible"
    assert _candidate(discovery, uninitialized).status == "uninitialized"
    assert _candidate(discovery, nested).status == "uninitialized"
    assert external not in {candidate.root for candidate in discovery.candidates}
    assert (
        tuple(
            sorted(path.relative_to(uninitialized) for path in uninitialized.rglob("*"))
        )
        == before
    )
    assert not (uninitialized / ".ledger").exists()
    assert discovery.truncated is False


def test_explicit_resolution_uses_exact_project_root_and_resolved_mounts(
    tmp_path: Path,
) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    target = _initialized_repo(tmp_path / "target", sibling_store=True)

    candidate = resolve_external_project(Path("../target"), origin_root=origin)

    assert candidate.root == target
    assert candidate.status == "eligible"
    assert candidate.project_uuid is not None
    assert (
        tmp_path / "ledger" / "taskledger" / candidate.project_uuid / "data"
    ).is_dir()


def test_discovery_includes_explicitly_encountered_dependency(tmp_path: Path) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    dependency = _git_repo(tmp_path / "outside" / "dependency")

    discovery = discover_external_projects(
        origin, encountered_paths=(Path("../outside/dependency"),)
    )

    assert _candidate(discovery, dependency).status == "uninitialized"


def test_explicit_resolution_rejects_symlink_paths(tmp_path: Path) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    external = _initialized_repo(tmp_path / "external")
    alias = origin / "dependency"
    alias.symlink_to(external, target_is_directory=True)

    candidate = resolve_external_project(alias, origin_root=origin)

    assert candidate.status == "incompatible"
    assert "does not follow symlinks" in (candidate.reason or "")


def test_worktree_gitfile_is_discovered_and_duplicate_identity_is_ambiguous(
    tmp_path: Path,
) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    subprocess.run(
        ["git", "-C", origin.as_posix(), "add", "-f", ".ledger"],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            origin.as_posix(),
            "-c",
            "user.name=Taskledger Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "initialize project",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    worktree = tmp_path / "origin-worktree"
    subprocess.run(
        [
            "git",
            "-C",
            origin.as_posix(),
            "worktree",
            "add",
            "-q",
            "-b",
            "external-work-test",
            worktree.as_posix(),
        ],
        check=True,
    )
    assert (worktree / ".git").is_file()

    discovery = discover_external_projects(origin)

    assert _candidate(discovery, origin).status == "ambiguous_worktree"
    assert _candidate(discovery, worktree).status == "ambiguous_worktree"
    assert "multiple local repository roots" in (
        _candidate(discovery, worktree).reason or ""
    )


def test_discovery_reports_bounded_scan_truncation(tmp_path: Path) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    for index in range(5):
        _git_repo(tmp_path / f"sibling-{index}")

    discovery = discover_external_projects(origin, max_candidates=2)

    assert discovery.truncated is True
    assert len(discovery.candidates) == 2
    assert [candidate.root.as_posix() for candidate in discovery.candidates] == sorted(
        candidate.root.as_posix() for candidate in discovery.candidates
    )


def test_unregistered_project_is_not_implicitly_initialized(tmp_path: Path) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    target = _initialized_repo(tmp_path / "target")
    registration = target / ".ledger" / "ledger.toml"
    registration.unlink()

    candidate = resolve_external_project(Path("../target"), origin_root=origin)

    assert candidate.status == "uninitialized"
    assert "not registered at this repository root" in (candidate.reason or "")
    assert not registration.exists()


def test_read_only_destination_is_reported_without_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin = _initialized_repo(tmp_path / "origin")
    target = _initialized_repo(tmp_path / "target")
    original_access = external_work_discovery.os.access

    def no_write_access(path: str | bytes | os.PathLike[str], mode: int) -> bool:
        if mode == os.W_OK:
            return False
        return original_access(path, mode)

    monkeypatch.setattr(external_work_discovery.os, "access", no_write_access)
    candidate = resolve_external_project(Path("../target"), origin_root=origin)

    assert candidate.status == "read_only"
    assert "not writable" in (candidate.reason or "")
    assert (target / ".ledger" / "ledger.toml").is_file()
