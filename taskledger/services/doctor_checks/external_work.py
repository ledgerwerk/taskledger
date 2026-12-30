"""Read-only integrity diagnostics for local external-work evidence."""

from __future__ import annotations

from pathlib import Path

from taskledger.domain.external_work import external_work_target_is_finalized
from taskledger.errors import LaunchError
from taskledger.storage.external_work import (
    list_external_work,
    list_external_work_runs,
    read_external_work_artifact,
)


def external_work_integrity_diagnostics(
    workspace_root: Path,
) -> list[dict[str, object]]:
    """Report malformed, duplicate, dangling, and pending external-work evidence.

    Effects:
    filesystem-read
    """
    diagnostics: list[dict[str, object]] = []
    try:
        records = list_external_work(workspace_root)
    except LaunchError as exc:
        diagnostics.append(
            {
                "severity": "error",
                "code": "EXTERNAL_WORK_RECORD_INVALID",
                "phase": "external_work",
                "message": str(exc),
            }
        )
        records = []
    try:
        manifests = list_external_work_runs(workspace_root)
    except LaunchError as exc:
        diagnostics.append(
            {
                "severity": "error",
                "code": "EXTERNAL_WORK_RUN_INVALID",
                "phase": "external_work",
                "message": str(exc),
            }
        )
        manifests = []

    identities: dict[tuple[str, str, str, str], list[str]] = {}
    evidence_owners: dict[str, str] = {}
    for record in records:
        identities.setdefault(record.identity_key, []).append(record.external_work_id)
        evidence_ids = (
            *(change.evidence_id for change in record.changes),
            *(command.evidence_id for command in record.commands),
            *(validation.evidence_id for validation in record.validations),
        )
        for evidence_id in evidence_ids:
            previous = evidence_owners.setdefault(evidence_id, record.external_work_id)
            if previous != record.external_work_id:
                diagnostics.append(
                    {
                        "severity": "error",
                        "code": "EXTERNAL_WORK_DUPLICATE_EVIDENCE_ID",
                        "phase": "external_work",
                        "message": (
                            f"Evidence {evidence_id} is shared by external work "
                            f"records {previous} and {record.external_work_id}."
                        ),
                    }
                )
        refs = [record.baseline_ref, record.final_snapshot_ref]
        refs.extend(command.artifact_ref for command in record.commands)
        refs.extend(validation.artifact_ref for validation in record.validations)
        for ref in (item for item in refs if item is not None):
            try:
                read_external_work_artifact(workspace_root, ref)
            except LaunchError as exc:
                diagnostics.append(
                    {
                        "severity": "error",
                        "code": "EXTERNAL_WORK_ARTIFACT_MISSING",
                        "phase": "external_work",
                        "external_work_id": record.external_work_id,
                        "artifact_ref": ref,
                        "message": str(exc),
                    }
                )
        for command in record.commands:
            if command.status in {"pending", "unknown"}:
                diagnostics.append(
                    {
                        "severity": "warning",
                        "code": "EXTERNAL_WORK_COMMAND_RESULT_UNKNOWN",
                        "phase": "external_work",
                        "external_work_id": record.external_work_id,
                        "evidence_id": command.evidence_id,
                        "message": (
                            "External command result is pending or unknown; do not "
                            "replay it automatically, validate the target state."
                        ),
                    }
                )
    for identity, work_ids in identities.items():
        if len(work_ids) > 1:
            diagnostics.append(
                {
                    "severity": "error",
                    "code": "EXTERNAL_WORK_DUPLICATE_IDENTITY",
                    "phase": "external_work",
                    "external_work_ids": work_ids,
                    "identity": list(identity),
                    "message": (
                        "Multiple external work records share one "
                        "origin-run target identity."
                    ),
                }
            )
    for manifest in manifests:
        for target in manifest.targets:
            if target.finalization_state == "pending":
                diagnostics.append(
                    {
                        "severity": "warning",
                        "code": "EXTERNAL_WORK_FINALIZATION_PENDING",
                        "phase": "external_work",
                        "implementation_run": manifest.implementation_run,
                        "target_project_uuid": target.target_project_uuid,
                        "message": target.finalization_error
                        or "External target finalization is pending.",
                    }
                )
            elif (
                target.resolution is not None
                and not external_work_target_is_finalized(target)
            ):
                diagnostics.append(
                    {
                        "severity": "warning",
                        "code": "EXTERNAL_WORK_RESOLUTION_STALE",
                        "phase": "external_work",
                        "implementation_run": manifest.implementation_run,
                        "target_project_uuid": target.target_project_uuid,
                        "message": target.finalization_error
                        or "External target resolution must be reviewed again.",
                    }
                )
    return diagnostics
