"""Archive artifact members and metadata helpers."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError
from taskledger.ids import slugify_project_ref
from taskledger.storage.artifact_policy import ABSOLUTE_MAX_ARTIFACT_BYTES
from taskledger.storage.task_store import require_taskledger_layout
from taskledger.timeutils import utc_now_iso

if TYPE_CHECKING:
    from taskledger.storage.task_store import TaskledgerStoragePaths

ARCHIVE_VERSION = 1
MANIFEST_MEMBER = "manifest.json"
PAYLOAD_MEMBER = "payload/taskledger-export.json"
ARTIFACTS_PREFIX = "artifacts/"
MAX_ARCHIVE_MEMBERS = 4096
MAX_MANIFEST_BYTES = 256_000
MAX_PAYLOAD_BYTES = 50_000_000
MAX_ARTIFACT_MEMBER_BYTES = ABSOLUTE_MAX_ARTIFACT_BYTES
MAX_TOTAL_ARTIFACT_BYTES = 100_000_000


def _add_file_member(tar: tarfile.TarFile, name: str, source_path: Path) -> None:
    size_bytes = source_path.stat().st_size
    if size_bytes > MAX_ARTIFACT_MEMBER_BYTES:
        raise LaunchError(
            "Cannot export oversized Taskledger artifact: "
            f"{source_path} ({size_bytes} bytes > {MAX_ARTIFACT_MEMBER_BYTES}). "
            "Run `taskledger doctor` and repair the artifact before exporting."
        )
    with source_path.open("rb") as source:
        data = source.read()
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = 0
    tar.addfile(info, io.BytesIO(data))


def _default_archive_path(project_slug: str, ledger_ref: str) -> Path:
    ts = utc_now_iso()
    safe_ts = ts.replace(":", "").replace("-", "").replace("+00:00", "Z").split(".")[0]
    safe_ledger = slugify_project_ref(ledger_ref, empty="main")
    filename = f"taskledger-export-{project_slug}-{safe_ledger}-{safe_ts}.tar.gz"
    return Path(filename)


def _default_task_archive_path(
    project_slug: str, ledger_ref: str, task_id: str
) -> Path:
    ts = utc_now_iso()
    safe_ts = ts.replace(":", "").replace("-", "").replace("+00:00", "Z").split(".")[0]
    safe_ledger = slugify_project_ref(ledger_ref, empty="main")
    filename = (
        f"taskledger-task-{project_slug}-{safe_ledger}-{task_id}-{safe_ts}.tar.gz"
    )
    return Path(filename)


def _relative_artifact_path(paths: TaskledgerStoragePaths, source_path: Path) -> str:
    try:
        return source_path.relative_to(paths.project_dir).as_posix()
    except ValueError:
        return "logs/" + source_path.relative_to(paths.events_dir.parent).as_posix()


def _collect_artifact_members(
    paths: TaskledgerStoragePaths,
    *,
    selected_task_ids: set[str] | None = None,
    max_bytes: int = MAX_ARTIFACT_MEMBER_BYTES,
) -> list[tuple[str, Path]]:
    from taskledger.storage.task_identity import task_identity_inventory

    members: list[tuple[str, Path]] = []
    inventory = task_identity_inventory(paths)
    sources = [
        identity.path / "artifacts"
        for identity in inventory.entries
        if identity.state == "live"
        and (selected_task_ids is None or identity.task_id in selected_task_ids)
    ]
    if selected_task_ids is None:
        sources.append(paths.events_dir.parent / "agent-logs" / "artifacts")
    for root in sources:
        if not root.is_dir():
            continue
        for source_path in sorted(root.rglob("*")):
            if not source_path.is_file() or source_path.is_symlink():
                continue
            size_bytes = source_path.stat().st_size
            if size_bytes > max_bytes:
                relative_path = _relative_artifact_path(paths, source_path)
                raise LaunchError(
                    "Cannot export oversized Taskledger artifact: "
                    f"{relative_path}\n{size_bytes} bytes > "
                    f"artifact_max_bytes={max_bytes}. "
                    "Run `taskledger doctor` and repair the artifact before exporting."
                )
            try:
                relative = source_path.relative_to(paths.project_dir)
                archive_root = ""
            except ValueError:
                relative = source_path.relative_to(paths.events_dir.parent)
                archive_root = "logs/"
            archive_name = f"{ARTIFACTS_PREFIX}{archive_root}{relative.as_posix()}"
            members.append((archive_name, source_path))
    members.sort(key=lambda item: item[0])
    return members


def _extract_artifact_members(
    source_path: Path,
    *,
    artifact_members: list[str],
    workspace_root: Path,
    task_id_map: Mapping[str, str] | None = None,
) -> int:
    if not artifact_members:
        return 0
    paths = require_taskledger_layout(workspace_root)
    with tarfile.open(source_path, "r:gz") as tar:
        members = {m.name: m for m in tar.getmembers()}
        extracted = 0
        for member_name in artifact_members:
            if member_name not in members:
                raise LaunchError(f"Archive member not found: {member_name!r}")
            if not member_name.startswith(ARTIFACTS_PREFIX):
                raise LaunchError(f"Unexpected archive member: {member_name!r}")
            relative = Path(member_name[len(ARTIFACTS_PREFIX) :])
            if relative.is_absolute() or ".." in relative.parts:
                raise LaunchError(f"Unsafe archive member path: {member_name!r}")
            parts = list(relative.parts)
            if "tasks" in parts:
                idx = parts.index("tasks")
                if idx + 1 < len(parts):
                    task_ref = parts[idx + 1]
                    if task_ref.startswith("task-"):
                        from taskledger.storage.task_identity import (
                            task_identity_for_ref,
                        )

                        mapped_task_id = (task_id_map or {}).get(task_ref, task_ref)
                        identity = task_identity_for_ref(paths, mapped_task_id)
                        parts[idx + 1] = str(identity.task_uuid)
                        relative = Path(*parts)
            info = members[member_name]
            stream = tar.extractfile(info)
            if stream is None:
                raise LaunchError(f"Archive member {member_name!r} cannot be read")
            content = stream.read()
            if relative.parts and relative.parts[0] == "logs":
                destination = paths.events_dir.parent / Path(*relative.parts[1:])
            else:
                destination = paths.project_dir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
            extracted += 1
    return extracted


def _validate_archive_members(
    members: dict[str, tarfile.TarInfo],
    *,
    max_artifact_bytes: int | None = None,
) -> list[str]:
    if MANIFEST_MEMBER not in members:
        raise LaunchError(f"Archive missing {MANIFEST_MEMBER}")
    if PAYLOAD_MEMBER not in members:
        raise LaunchError(f"Archive missing {PAYLOAD_MEMBER}")

    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise LaunchError(
            f"Archive contains too many members: {len(members)} > {MAX_ARCHIVE_MEMBERS}"
        )
    required = {MANIFEST_MEMBER, PAYLOAD_MEMBER}
    artifact_members: list[str] = []
    total_artifact_bytes = 0
    for name, info in members.items():
        if name.startswith("/") or ".." in Path(name).parts:
            raise LaunchError(f"Unsafe archive member path: {name!r}")
        if name in required:
            if not info.isfile():
                raise LaunchError(f"Archive member {name!r} is not a regular file")
            if name == MANIFEST_MEMBER and info.size > MAX_MANIFEST_BYTES:
                raise LaunchError(
                    "Archive manifest is too large: "
                    f"{info.size} > {MAX_MANIFEST_BYTES} bytes"
                )
            if name == PAYLOAD_MEMBER and info.size > MAX_PAYLOAD_BYTES:
                raise LaunchError(
                    "Archive payload is too large: "
                    f"{info.size} > {MAX_PAYLOAD_BYTES} bytes"
                )
            required.discard(name)
            continue
        if not name.startswith(ARTIFACTS_PREFIX):
            raise LaunchError(f"Unexpected archive member: {name!r}")
        if not info.isfile():
            raise LaunchError(f"Archive member {name!r} is not a regular file")
        artifact_limit = MAX_ARTIFACT_MEMBER_BYTES
        if max_artifact_bytes is not None:
            artifact_limit = min(artifact_limit, max_artifact_bytes)
        if info.size > artifact_limit:
            if artifact_limit < MAX_ARTIFACT_MEMBER_BYTES:
                raise LaunchError(
                    "Archive artifact member is too large for this Taskledger project: "
                    f"{name!r}\n{info.size} bytes > "
                    f"configured artifact_max_bytes={artifact_limit}."
                )
            raise LaunchError(
                "Archive artifact member is too large: "
                f"{name!r} ({info.size} > {artifact_limit} bytes)"
            )
        total_artifact_bytes += info.size
        if total_artifact_bytes > MAX_TOTAL_ARTIFACT_BYTES:
            raise LaunchError(
                "Archive artifact payload is too large: "
                f"{total_artifact_bytes} > {MAX_TOTAL_ARTIFACT_BYTES} bytes"
            )
        artifact_members.append(name)
    if required:
        raise LaunchError(f"Missing required archive members: {sorted(required)}")
    return sorted(artifact_members)


def _taskledger_version() -> str:
    from taskledger._version import __version__

    return __version__


def _sanitize_counts(raw: object) -> dict[str, object]:
    """Filter a dict to only include {str: int} entries."""
    result: dict[str, object] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, int):
                result[key] = value
    return result
