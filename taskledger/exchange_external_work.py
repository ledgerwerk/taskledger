from __future__ import annotations

from pathlib import Path

from taskledger.domain.external_work import ExternalWorkRecord, ExternalWorkRunManifest
from taskledger.errors import LaunchError
from taskledger.storage.external_work import (
    list_external_work,
    list_external_work_runs,
    read_external_work_artifact,
    restore_external_work_artifact,
    save_external_work,
    save_external_work_run,
)


def _dict_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _export_external_work_payload(
    workspace_root: Path, selected_task_uuids: set[str] | None
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, str]]]:
    records = list_external_work(workspace_root) if selected_task_uuids is None else []
    manifests = [
        manifest
        for manifest in list_external_work_runs(workspace_root)
        if selected_task_uuids is None
        or manifest.origin_task_uuid in selected_task_uuids
    ]
    refs = {
        ref
        for record in records
        for ref in (
            record.baseline_ref,
            record.final_snapshot_ref,
            *(command.artifact_ref for command in record.commands),
            *(validation.artifact_ref for validation in record.validations),
        )
        if ref is not None
    }
    artifacts = [
        {"ref": ref, "content": read_external_work_artifact(workspace_root, ref)}
        for ref in sorted(refs)
    ]
    return (
        [record.to_dict() for record in records],
        [manifest.to_dict() for manifest in manifests],
        artifacts,
    )


def _import_external_work_payload(
    raw_v2: dict[str, object], workspace_root: Path
) -> None:
    records = [
        ExternalWorkRecord.from_dict(item)
        for item in _dict_list(raw_v2.get("external_work"))
    ]
    for record in records:
        save_external_work(workspace_root, record)
    for item in _dict_list(raw_v2.get("external_work_runs")):
        save_external_work_run(workspace_root, ExternalWorkRunManifest.from_dict(item))
    for item in _dict_list(raw_v2.get("external_work_artifacts")):
        ref = item.get("ref")
        content = item.get("content")
        if not isinstance(ref, str) or not isinstance(content, str):
            raise LaunchError(
                "Imported external work artifact must include text and ref."
            )
        parts = Path(ref).parts
        if len(parts) != 4:
            raise LaunchError("Invalid imported external work artifact reference.")
        restore_external_work_artifact(workspace_root, parts[2], ref, content)
