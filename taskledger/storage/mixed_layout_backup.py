"""Scoped backup creation and verification for mixed-layout recovery."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError
from taskledger.timeutils import utc_now_iso

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


def _recovery_backup_sources(
    paths: TaskledgerStoragePaths,
) -> tuple[list[str], list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    sources = (
        ("selected-ledger-data", paths.ledger_dir),
        ("selected-ledger-events", paths.events_dir),
        ("ledger-manifest", paths.workspace_root / ".ledger" / "ledger.toml"),
        ("ledger-local-config", paths.workspace_root / ".ledger" / "ledger.local.toml"),
        (
            "taskledger-config",
            paths.workspace_root / ".ledger" / "taskledger" / "config.toml",
        ),
        (
            "taskledger-project-marker",
            paths.workspace_root / ".ledger" / "taskledger" / ".ledger-project.toml",
        ),
        ("storage-metadata", paths.taskledger_root / "storage.yaml"),
        ("active-task", paths.active_task_path),
    )
    scope: list[str] = []
    directories: list[dict[str, str]] = []
    files: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    for label, source in sources:
        scope.append(label)
        if source.is_symlink():
            raise LaunchError(f"Recovery backup refuses symlink source: {source}.")
        if not source.exists():
            missing.append({"scope": label, "source": str(source)})
            continue
        nodes = [(source, label)]
        if source.is_dir():
            nodes.extend(
                (path, f"{label}/{path.relative_to(source).as_posix()}")
                for path in sorted(source.rglob("*"))
            )
        for path, archive_path in nodes:
            if path.is_symlink():
                raise LaunchError(f"Recovery backup refuses symlink source: {path}.")
            if path in {
                paths.ledger_dir / ".task-directory-uuidv7-migration.lock",
                paths.ledger_dir / ".task-identity-allocation.lock",
            }:
                continue
            if path.is_dir():
                directories.append({"archive_path": archive_path, "source": str(path)})
            elif path.is_file():
                files.append(
                    {
                        "archive_path": archive_path,
                        "source": str(path),
                        "sha256": _sha256_file(path),
                    }
                )
            else:
                raise LaunchError(f"Recovery backup refuses special file: {path}.")
    return scope, directories, files, missing


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_recovery_backup(
    path: Path,
    files: list[dict[str, str]],
    directories: list[dict[str, str]] | None = None,
) -> None:
    try:
        with tarfile.open(path, "r:gz") as archive:
            for item in directories or []:
                member = archive.getmember(str(item["archive_path"]))
                if not member.isdir():
                    raise LaunchError("Recovery backup directory is invalid.")
            for item in files:
                member = archive.getmember(str(item["archive_path"]))
                if not member.isfile():
                    raise LaunchError("Recovery backup member is not a regular file.")
                stream = archive.extractfile(member)
                if stream is None:
                    raise LaunchError("Recovery backup contains an unreadable file.")
                digest = hashlib.sha256()
                with stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                if digest.hexdigest() != item["sha256"]:
                    raise LaunchError("Recovery backup content verification failed.")
    except (OSError, tarfile.TarError, KeyError) as exc:
        raise LaunchError(f"Recovery backup verification failed: {exc}.") from exc


def create_verified_recovery_backup(
    paths: TaskledgerStoragePaths,
    journal: dict[str, object],
    *,
    path_fingerprint: Callable[[Path], str],
    path_for_fingerprint: Callable[[TaskledgerStoragePaths, str], Path],
    plan_changed: Callable[[str, str | None], LaunchError],
) -> dict[str, object]:
    """Create, verify, and register a scoped recovery backup.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    transaction_id = journal.get("transaction_id")
    if not isinstance(transaction_id, str):
        raise LaunchError("Recovery transaction has no backup identity.")
    backup_root = paths.workspace_root / ".ledger" / "backups" / "mixed-layout-recovery"
    for directory in (backup_root.parent.parent, backup_root.parent, backup_root):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise LaunchError(f"Unsafe recovery backup directory: {directory}.")
        directory.mkdir(parents=True, exist_ok=True)
    backup_path = backup_root / f"{transaction_id}.tar.gz"
    if backup_path.exists() or backup_path.is_symlink():
        raise LaunchError(f"Recovery backup already exists: {backup_path}.")
    scope, directories, files, missing = _recovery_backup_sources(paths)
    manifest = {
        "schema_version": 1,
        "transaction_id": transaction_id,
        "scope": scope,
        "directories": [item["archive_path"] for item in directories],
        "files": [
            {"archive_path": item["archive_path"], "sha256": item["sha256"]}
            for item in files
        ],
        "missing": missing,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    with tempfile.NamedTemporaryFile(
        prefix=".mixed-recovery-", suffix=".tar.gz", dir=backup_root, delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with tarfile.open(temporary_path, "w:gz") as archive:
            for item in (*directories, *files):
                archive.add(
                    Path(item["source"]),
                    arcname=item["archive_path"],
                    recursive=False,
                )
            manifest_info = tarfile.TarInfo("_taskledger_backup_manifest.json")
            manifest_info.size = len(manifest_bytes)
            manifest_info.mode = 0o600
            archive.addfile(manifest_info, io.BytesIO(manifest_bytes))
        _verify_recovery_backup(temporary_path, files, directories)
        if _recovery_backup_sources(paths) != (
            scope,
            directories,
            files,
            missing,
        ):
            raise LaunchError(
                "Recovery backup sources changed while the backup was written."
            )
        source_fingerprints = journal.get("source_fingerprints")
        if isinstance(source_fingerprints, list):
            for item in source_fingerprints:
                if not isinstance(item, dict):
                    raise LaunchError(
                        "Recovery backup source fingerprints are invalid."
                    )
                relative = item.get("path")
                expected = item.get("sha256")
                if (
                    not isinstance(relative, str)
                    or not isinstance(expected, str)
                    or path_fingerprint(path_for_fingerprint(paths, relative))
                    != expected
                ):
                    raise plan_changed(str(journal.get("plan_id")), None)
        temporary_path.rename(backup_path)
        backup_hash = _sha256_file(backup_path)
        _verify_recovery_backup(backup_path, files, directories)
        return {
            "path": str(backup_path),
            "sha256": backup_hash,
            "created_at": utc_now_iso(),
            "verified": True,
            "scope": scope,
            "file_count": len(files),
            "schema_version": 1,
        }
    finally:
        temporary_path.unlink(missing_ok=True)


def verify_journal_recovery_backup(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    """Verify a journal's required backup and its recorded digest.

    Effects:
    filesystem-read
    """
    if journal.get("backup_required") is not True:
        return
    backup = journal.get("backup")
    transaction_id = journal.get("transaction_id")
    if not isinstance(backup, dict) or not isinstance(transaction_id, str):
        raise LaunchError("Mixed-recovery journal is missing its required backup.")
    expected_path = (
        paths.workspace_root
        / ".ledger"
        / "backups"
        / "mixed-layout-recovery"
        / f"{transaction_id}.tar.gz"
    )
    backup_path = Path(str(backup.get("path")))
    if (
        backup_path != expected_path
        or backup_path.is_symlink()
        or not backup_path.is_file()
        or _sha256_file(backup_path) != backup.get("sha256")
    ):
        raise LaunchError(
            "Mixed-recovery backup is missing or changed.",
            code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
        )
    try:
        with tarfile.open(backup_path, "r:gz") as archive:
            manifest_member = archive.getmember("_taskledger_backup_manifest.json")
            manifest_stream = archive.extractfile(manifest_member)
            if manifest_stream is None:
                raise LaunchError("Recovery backup manifest is unreadable.")
            with manifest_stream:
                manifest = json.loads(manifest_stream.read().decode("utf-8"))
    except (OSError, ValueError, tarfile.TarError, KeyError) as exc:
        raise LaunchError(f"Recovery backup manifest is invalid: {exc}.") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != 1
        or manifest.get("transaction_id") != transaction_id
        or manifest.get("scope") != backup.get("scope")
        or not isinstance(manifest.get("directories"), list)
        or not isinstance(manifest.get("files"), list)
        or not all(isinstance(item, str) for item in manifest["directories"])
        or not all(isinstance(item, dict) for item in manifest["files"])
        or len(manifest["files"]) != backup.get("file_count")
    ):
        raise LaunchError("Recovery backup manifest does not match its journal.")
    files = manifest["files"]
    if not all(
        isinstance(item.get("archive_path"), str)
        and isinstance(item.get("sha256"), str)
        and len(item["sha256"]) == 64
        for item in files
    ):
        raise LaunchError("Recovery backup file manifest is invalid.")
    directories = [{"archive_path": item} for item in manifest["directories"]]
    _verify_recovery_backup(backup_path, files, directories)
