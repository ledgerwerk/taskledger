from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from filelock import FileLock

from taskledger.domain.external_work import (
    ExternalWorkCommand,
    ExternalWorkRecord,
    ExternalWorkRunManifest,
    ExternalWorkValidation,
)
from taskledger.errors import LaunchError
from taskledger.ids import parse_uuid7
from taskledger.storage.artifact_policy import BoundedText, bound_text_to_bytes
from taskledger.storage.atomic import atomic_write_text
from taskledger.storage.frontmatter import (
    read_markdown_front_matter,
    write_markdown_front_matter,
)
from taskledger.storage.paths import TaskledgerStoragePaths
from taskledger.storage.project_context import require_mutable_project_context
from taskledger.storage.workspace_paths import (
    resolve_taskledger_paths,
    taskledger_paths_from_context,
)
from taskledger.timeutils import utc_now_iso

_ARTIFACT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


@dataclass(frozen=True, slots=True)
class ExternalWorkArtifactWrite:
    """Result metadata for bounded local evidence storage.

    Effects:
    pure
    """

    ref: str
    original_bytes: int
    stored_bytes: int
    limit_bytes: int
    truncated: bool


def external_work_root(workspace_root: Path) -> Path:
    """Return the collection path within the resolved canonical data mount.

    Effects:
    filesystem-read
    """
    return resolve_taskledger_paths(workspace_root).project_dir / "external-work"


def _record_path(data_root: Path, external_work_id: str) -> Path:
    try:
        parse_uuid7(external_work_id)
    except ValueError as exc:
        raise LaunchError(
            f"Invalid external work UUIDv7: {external_work_id!r}."
        ) from exc
    return data_root / "external-work" / "records" / f"{external_work_id}.md"


def _lock_path(runtime_root: Path) -> Path:
    return runtime_root / "external-work.lock"


def _read_record(path: Path) -> ExternalWorkRecord:
    if path.is_symlink():
        raise LaunchError(f"External work record must not be a symlink: {path}.")
    metadata, _body = read_markdown_front_matter(path)
    record = ExternalWorkRecord.from_dict(metadata)
    if path.stem != record.external_work_id:
        raise LaunchError(
            f"External work record filename does not match its ID: {path}."
        )
    return record


def _list_records(data_root: Path) -> list[ExternalWorkRecord]:
    external_root = data_root / "external-work"
    records_dir = external_root / "records"
    if not external_root.exists() and not external_root.is_symlink():
        return []
    if external_root.is_symlink() or not external_root.is_dir():
        raise LaunchError(f"External work path is not a directory: {external_root}.")
    if not records_dir.exists() and not records_dir.is_symlink():
        return []
    if records_dir.is_symlink() or not records_dir.is_dir():
        raise LaunchError(
            f"External work records path is not a directory: {records_dir}."
        )
    records = [_read_record(path) for path in sorted(records_dir.glob("*.md"))]
    return sorted(records, key=lambda item: (item.updated_at, item.external_work_id))


def list_external_work(workspace_root: Path) -> list[ExternalWorkRecord]:
    """Read local external work records without creating collection state.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    return _list_records(paths.project_dir)


def load_external_work(
    workspace_root: Path, external_work_id: str
) -> ExternalWorkRecord:
    """Load one local external work record by its stable UUIDv7.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    record_path = _record_path(paths.project_dir, external_work_id)
    if not record_path.is_file():
        raise LaunchError(f"External work record not found: {external_work_id}.")
    return _read_record(record_path)


def find_external_work(
    workspace_root: Path, identity_key: tuple[str, str, str, str]
) -> ExternalWorkRecord | None:
    """Find the unique local record for an origin run and target identity.

    Effects:
    filesystem-read
    """
    matches = [
        record
        for record in list_external_work(workspace_root)
        if record.identity_key == identity_key
    ]
    if len(matches) > 1:
        raise LaunchError(
            "Duplicate external work records share one origin-run target identity.",
            details={"external_work_ids": [item.external_work_id for item in matches]},
            code="EXTERNAL_WORK_DUPLICATE_IDENTITY",
        )
    return matches[0] if matches else None


def _write_record(data_root: Path, record: ExternalWorkRecord) -> None:
    external_root = data_root / "external-work"
    records_dir = external_root / "records"
    if external_root.is_symlink() or records_dir.is_symlink():
        raise LaunchError(
            "External work record path must not use symlinked directories."
        )
    external_root.mkdir(parents=True, exist_ok=True)
    records_dir.mkdir(parents=True, exist_ok=True)
    if external_root.is_symlink() or records_dir.is_symlink():
        raise LaunchError(
            "External work record path must not use symlinked directories."
        )
    try:
        records_dir.resolve().relative_to(data_root.resolve())
    except ValueError as exc:
        raise LaunchError("External work record path escapes the data mount.") from exc
    path = _record_path(data_root, record.external_work_id)
    if path.is_symlink():
        raise LaunchError(f"External work record must not be a symlink: {path}.")
    body = f"# External work {record.external_work_id}\n\n{record.summary.strip()}\n"
    write_markdown_front_matter(path, record.to_dict(), body)
    try:
        records_dir.resolve().relative_to(data_root.resolve())
    except ValueError as exc:
        raise LaunchError("External work record path escapes the data mount.") from exc
    path = _record_path(data_root, record.external_work_id)
    body = f"# External work {record.external_work_id}\n\n{record.summary.strip()}\n"
    write_markdown_front_matter(path, record.to_dict(), body)


def _mutable_paths(
    workspace_root: Path, target_project_uuid: str
) -> TaskledgerStoragePaths:
    context = require_mutable_project_context(workspace_root)
    if context.project_uuid != target_project_uuid:
        raise LaunchError(
            "External work target UUID does not match the initialized local project.",
            details={"expected": context.project_uuid, "received": target_project_uuid},
            code="EXTERNAL_WORK_TARGET_MISMATCH",
        )
    return taskledger_paths_from_context(context)


def get_or_create_external_work(
    workspace_root: Path, proposed: ExternalWorkRecord
) -> tuple[ExternalWorkRecord, bool]:
    """Persist one stable origin-run target mapping, returning whether it was new.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = _mutable_paths(workspace_root, proposed.target_project_uuid)
    with FileLock(str(_lock_path(paths.runtime_root))):
        matches = [
            record
            for record in _list_records(paths.project_dir)
            if record.identity_key == proposed.identity_key
        ]
        if len(matches) > 1:
            raise LaunchError(
                "Duplicate external work records share one origin-run target identity.",
                details={
                    "external_work_ids": [item.external_work_id for item in matches]
                },
                code="EXTERNAL_WORK_DUPLICATE_IDENTITY",
            )
        if matches:
            return matches[0], False
        path = _record_path(paths.project_dir, proposed.external_work_id)
        if path.exists():
            raise LaunchError(
                f"External work record ID already exists: {proposed.external_work_id}."
            )
        _write_record(paths.project_dir, proposed)
        return proposed, True


def save_external_work(
    workspace_root: Path, record: ExternalWorkRecord
) -> ExternalWorkRecord:
    """Atomically create or update one record without changing its identity key.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = _mutable_paths(workspace_root, record.target_project_uuid)
    with FileLock(str(_lock_path(paths.runtime_root))):
        record_path = _record_path(paths.project_dir, record.external_work_id)
        if record_path.exists():
            existing = _read_record(record_path)
            if existing.identity_key != record.identity_key:
                raise LaunchError("External work identity fields cannot be changed.")
        else:
            matches = [
                item
                for item in _list_records(paths.project_dir)
                if item.identity_key == record.identity_key
            ]
            if matches:
                raise LaunchError(
                    "A different external work record already owns "
                    "this origin-run target identity.",
                    details={"external_work_id": matches[0].external_work_id},
                    code="EXTERNAL_WORK_DUPLICATE_IDENTITY",
                )
        _write_record(paths.project_dir, record)
    return record


def write_external_work_artifact(
    workspace_root: Path,
    external_work_id: str,
    evidence_id: str,
    content: str,
) -> ExternalWorkArtifactWrite:
    """Write bounded evidence beside the local record and return a portable ref.

    Effects:
    filesystem-read
    filesystem-write
    """
    if _ARTIFACT_ID.fullmatch(evidence_id) is None:
        raise LaunchError("External work artifact evidence ID is not a safe filename.")
    paths = resolve_taskledger_paths(workspace_root)
    record = load_external_work(workspace_root, external_work_id)
    mutable_paths = _mutable_paths(workspace_root, record.target_project_uuid)
    if mutable_paths.project_dir != paths.project_dir:
        raise LaunchError(
            "External work storage changed while resolving its artifact path."
        )
    with FileLock(str(_lock_path(paths.runtime_root))):
        external_root = paths.project_dir / "external-work"
        artifacts_root = external_root / "artifacts"
        artifact_dir = artifacts_root / external_work_id
        for directory in (external_root, artifacts_root, artifact_dir):
            if directory.is_symlink():
                raise LaunchError(
                    "External work artifact path must not use symlinked directories."
                )
            directory.mkdir(parents=True, exist_ok=True)
        try:
            artifact_dir.resolve().relative_to(paths.project_dir.resolve())
        except ValueError as exc:
            raise LaunchError(
                "External work artifact path escapes the data mount."
            ) from exc
        artifact_path = artifact_dir / f"{evidence_id}.log"
        bounded: BoundedText = bound_text_to_bytes(
            content, max_bytes=_record_limit(workspace_root)
        )
        if artifact_path.is_file():
            if artifact_path.read_text(encoding="utf-8") != bounded.text:
                raise LaunchError(
                    f"External work evidence ID has conflicting content: {evidence_id}."
                )
        else:
            atomic_write_text(artifact_path, bounded.text)
    return ExternalWorkArtifactWrite(
        ref=artifact_path.relative_to(paths.project_dir).as_posix(),
        original_bytes=bounded.original_bytes,
        stored_bytes=bounded.stored_bytes,
        limit_bytes=bounded.limit_bytes,
        truncated=bounded.truncated,
    )


def restore_external_work_artifact(
    workspace_root: Path,
    external_work_id: str,
    ref: str,
    content: str,
) -> str:
    """Restore one exact portable artifact without silently truncating it.

    Effects:
    filesystem-read
    filesystem-write
    """
    parts = Path(ref).parts
    if (
        "\\" in ref
        or len(parts) != 4
        or parts[0] != "external-work"
        or parts[1] != "artifacts"
        or parts[2] != external_work_id
        or Path(ref).is_absolute()
        or ".." in parts
        or _ARTIFACT_ID.fullmatch(Path(parts[3]).stem) is None
        or Path(parts[3]).suffix != ".log"
    ):
        raise LaunchError("Invalid external work artifact reference.")
    record = load_external_work(workspace_root, external_work_id)
    paths = _mutable_paths(workspace_root, record.target_project_uuid)
    if len(content.encode("utf-8")) > _record_limit(workspace_root):
        raise LaunchError(
            "Imported external work artifact exceeds the configured size limit."
        )
    with FileLock(str(_lock_path(paths.runtime_root))):
        external_root = paths.project_dir / "external-work"
        artifacts_root = external_root / "artifacts"
        artifact_dir = artifacts_root / external_work_id
        for directory in (external_root, artifacts_root, artifact_dir):
            if directory.is_symlink():
                raise LaunchError(
                    "External work artifact path must not use symlinked directories."
                )
            directory.mkdir(parents=True, exist_ok=True)
        artifact_path = paths.project_dir.joinpath(*parts)
        try:
            artifact_path.resolve().relative_to(paths.project_dir.resolve())
        except ValueError as exc:
            raise LaunchError(
                "External work artifact path escapes the data mount."
            ) from exc
        if artifact_path.is_symlink():
            raise LaunchError("External work artifact must not be a symlink.")
        if artifact_path.exists():
            if (
                not artifact_path.is_file()
                or artifact_path.read_text(encoding="utf-8") != content
            ):
                raise LaunchError(
                    f"External work artifact conflicts with existing content: {ref}."
                )
        else:
            atomic_write_text(artifact_path, content)
    return ref


def _record_limit(workspace_root: Path) -> int:
    """Return the local configured output bound for external evidence.

    Effects:
    filesystem-read
    """
    from taskledger.storage.project_context import load_project_context

    return load_project_context(workspace_root).config.artifact_max_bytes


def read_external_work_artifact(workspace_root: Path, ref: str) -> str:
    """Read a portable data-mount-relative external work artifact reference.

    Effects:
    filesystem-read
    """
    parts = Path(ref).parts
    if (
        len(parts) != 4
        or parts[0] != "external-work"
        or parts[1] != "artifacts"
        or Path(ref).is_absolute()
        or ".." in parts
        or _ARTIFACT_ID.fullmatch(Path(parts[3]).stem) is None
        or Path(parts[3]).suffix != ".log"
    ):
        raise LaunchError("Invalid external work artifact reference.")
    try:
        parse_uuid7(parts[2])
    except ValueError as exc:
        raise LaunchError("Invalid external work artifact reference.") from exc
    paths = resolve_taskledger_paths(workspace_root)
    artifact_path = paths.project_dir.joinpath(*parts)
    if artifact_path.is_symlink() or not artifact_path.is_file():
        raise LaunchError(f"External work artifact not found: {ref}.")
    try:
        artifact_path.resolve().relative_to(paths.project_dir.resolve())
    except ValueError as exc:
        raise LaunchError(
            "External work artifact path escapes the data mount."
        ) from exc
    return artifact_path.read_text(encoding="utf-8")


def _run_manifest_path(data_root: Path, run_id: str) -> Path:
    if _ARTIFACT_ID.fullmatch(run_id) is None:
        raise LaunchError("External work implementation run ID is not a safe filename.")
    return data_root / "external-work" / "runs" / f"{run_id}.md"


def find_external_work_run(
    workspace_root: Path, run_id: str
) -> ExternalWorkRunManifest | None:
    """Find one origin-local run manifest without creating collection state.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    external_root = paths.project_dir / "external-work"
    runs_dir = external_root / "runs"
    for directory in (external_root, runs_dir):
        if directory.is_symlink():
            raise LaunchError(
                "External work run path must not use symlinked directories."
            )
        if directory.exists() and not directory.is_dir():
            raise LaunchError(
                f"External work run path is not a directory: {directory}."
            )
    path = _run_manifest_path(paths.project_dir, run_id)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise LaunchError(f"External work run manifest is not a regular file: {path}.")
    try:
        path.resolve().relative_to(paths.project_dir.resolve())
    except ValueError as exc:
        raise LaunchError("External work run manifest escapes the data mount.") from exc
    metadata, _body = read_markdown_front_matter(path)
    manifest = ExternalWorkRunManifest.from_dict(metadata)
    if manifest.implementation_run != run_id or path.stem != run_id:
        raise LaunchError(
            f"External work run manifest filename does not match {run_id}."
        )
    return manifest


def list_external_work_runs(workspace_root: Path) -> list[ExternalWorkRunManifest]:
    """List origin-local external work manifests without creating storage state.

    Effects:
    filesystem-read
    """
    paths = resolve_taskledger_paths(workspace_root)
    runs_dir = paths.project_dir / "external-work" / "runs"
    if not runs_dir.exists() and not runs_dir.is_symlink():
        return []
    if runs_dir.is_symlink() or not runs_dir.is_dir():
        raise LaunchError(f"External work run path is not a directory: {runs_dir}.")
    manifests: list[ExternalWorkRunManifest] = []
    for path in sorted(runs_dir.glob("*.md")):
        if path.is_symlink() or not path.is_file():
            raise LaunchError(
                f"External work run manifest is not a regular file: {path}."
            )
        manifest = find_external_work_run(workspace_root, path.stem)
        if manifest is None:
            raise LaunchError(f"External work run manifest disappeared: {path}.")
        manifests.append(manifest)
    return sorted(
        manifests, key=lambda item: (item.updated_at, item.implementation_run)
    )


def save_external_work_run(
    workspace_root: Path,
    manifest: ExternalWorkRunManifest,
    *,
    expected_manifest: ExternalWorkRunManifest | None = None,
    compare_expected: bool = False,
) -> ExternalWorkRunManifest:
    """Atomically create or update one origin-local run baseline manifest.

    Effects:
    filesystem-read
    filesystem-write
    """
    context = require_mutable_project_context(workspace_root)
    if context.project_uuid != manifest.origin_project_uuid:
        raise LaunchError(
            "External work run manifest origin UUID does not match the local project."
        )
    paths = taskledger_paths_from_context(context)
    with FileLock(str(_lock_path(paths.runtime_root))):
        external_root = paths.project_dir / "external-work"
        runs_dir = external_root / "runs"
        for directory in (external_root, runs_dir):
            if directory.is_symlink():
                raise LaunchError(
                    "External work run path must not use symlinked directories."
                )
            directory.mkdir(parents=True, exist_ok=True)
        try:
            runs_dir.resolve().relative_to(paths.project_dir.resolve())
        except ValueError as exc:
            raise LaunchError("External work run path escapes the data mount.") from exc
        path = _run_manifest_path(paths.project_dir, manifest.implementation_run)
        if path.is_symlink():
            raise LaunchError(
                f"External work run manifest must not be a symlink: {path}."
            )
        existing: ExternalWorkRunManifest | None = None
        if path.exists():
            metadata, _body = read_markdown_front_matter(path)
            existing = ExternalWorkRunManifest.from_dict(metadata)
            if (
                existing.origin_project_uuid != manifest.origin_project_uuid
                or existing.origin_task_uuid != manifest.origin_task_uuid
                or existing.implementation_run != manifest.implementation_run
            ):
                raise LaunchError(
                    "External work run manifest identity cannot be changed."
                )
        if compare_expected and existing != expected_manifest:
            raise LaunchError(
                "External work run manifest changed during target resolution.",
                code="EXTERNAL_WORK_RESOLUTION_STALE",
            )
        write_markdown_front_matter(
            path,
            manifest.to_dict(),
            f"# External work run {manifest.implementation_run}\n",
        )
    return manifest


def append_external_work_command(
    workspace_root: Path, external_work_id: str, command: ExternalWorkCommand
) -> ExternalWorkRecord:
    """Append one implementation command under the target storage lock.

    Effects:
    filesystem-read
    filesystem-write
    """
    initial = load_external_work(workspace_root, external_work_id)
    paths = _mutable_paths(workspace_root, initial.target_project_uuid)
    with FileLock(str(_lock_path(paths.runtime_root))):
        record_path = _record_path(paths.project_dir, external_work_id)
        if not record_path.is_file() or record_path.is_symlink():
            raise LaunchError(f"External work record not found: {external_work_id}.")
        record = _read_record(record_path)
        for index, existing in enumerate(record.commands):
            if existing.evidence_id != command.evidence_id:
                continue
            if existing == command:
                return record
            if existing.status == "pending" and command.status in {
                "recorded",
                "unknown",
            }:
                commands = list(record.commands)
                commands[index] = command
                updated = replace(
                    record,
                    updated_at=utc_now_iso(),
                    commands=tuple(commands),
                )
                _write_record(paths.project_dir, updated)
                return updated
            raise LaunchError(
                f"External work evidence ID has conflicting content: "
                f"{command.evidence_id}."
            )
        if record.status != "open":
            raise LaunchError("Cannot append a command to finalized external work.")
        updated = replace(
            record,
            updated_at=utc_now_iso(),
            commands=(*record.commands, command),
        )
        _write_record(paths.project_dir, updated)
    return updated


def append_external_work_validation(
    workspace_root: Path, external_work_id: str, validation: ExternalWorkValidation
) -> ExternalWorkRecord:
    """Append one validation attempt under the target storage lock.

    Effects:
    filesystem-read
    filesystem-write
    """
    initial = load_external_work(workspace_root, external_work_id)
    paths = _mutable_paths(workspace_root, initial.target_project_uuid)
    with FileLock(str(_lock_path(paths.runtime_root))):
        record_path = _record_path(paths.project_dir, external_work_id)
        if not record_path.is_file() or record_path.is_symlink():
            raise LaunchError(f"External work record not found: {external_work_id}.")
        record = _read_record(record_path)
        for index, existing in enumerate(record.validations):
            if existing.evidence_id != validation.evidence_id:
                continue
            if existing == validation:
                return record
            if existing.result == "unknown" and validation.result != "unknown":
                validations = list(record.validations)
                validations[index] = validation
                updated = replace(
                    record,
                    updated_at=utc_now_iso(),
                    validations=tuple(validations),
                )
                _write_record(paths.project_dir, updated)
                return updated
            raise LaunchError(
                f"External work evidence ID has conflicting content: "
                f"{validation.evidence_id}."
            )
        if record.status != "open":
            raise LaunchError("Cannot append validation to finalized external work.")
        updated = replace(
            record,
            updated_at=utc_now_iso(),
            validations=(*record.validations, validation),
        )
        _write_record(paths.project_dir, updated)
    return updated


def delete_empty_external_work(workspace_root: Path, external_work_id: str) -> bool:
    """Remove an open provisional record only when it has no evidence.

    Effects:
    filesystem-read
    filesystem-write
    """
    paths = resolve_taskledger_paths(workspace_root)
    record_path = _record_path(paths.project_dir, external_work_id)
    if not record_path.is_file() or record_path.is_symlink():
        return False
    initial = _read_record(record_path)
    mutable_paths = _mutable_paths(workspace_root, initial.target_project_uuid)
    with FileLock(str(_lock_path(mutable_paths.runtime_root))):
        if not record_path.is_file() or record_path.is_symlink():
            return False
        record = _read_record(record_path)
        if (
            record.status != "open"
            or record.changes
            or record.commands
            or record.validations
            or record.baseline_ref is not None
            or record.final_snapshot_ref is not None
        ):
            return False
        record_path.unlink()
    return True
