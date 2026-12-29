"""Stable handoff guidance for historical Taskledger formats."""

from __future__ import annotations

from pathlib import Path
from shlex import quote

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError


def migration_required_handoff(
    workspace_root: Path,
    *,
    storage_layout_version: int | None = None,
    source_format: str | None = None,
    additional_details: dict[str, object] | None = None,
) -> LaunchError:
    """Build the stable external handoff for supported historical formats.

    post[]: __return__.code == "TASKLEDGER_MIGRATION_REQUIRED"
    Effects:
        filesystem-read
    """
    project_root = workspace_root.resolve()
    project_arg = quote(str(project_root))
    if source_format is None:
        source_format = (
            f"taskledger:layout-{storage_layout_version}"
            if storage_layout_version is not None and storage_layout_version >= 4
            else "taskledger:pre-storage-meta"
        )
    description = (
        f"Old storage layout {storage_layout_version} detected."
        if storage_layout_version is not None
        else "Legacy Taskledger format detected."
    )
    plan_path = "/tmp/taskledger-migration.json"
    remediation = [
        f"ledgermigrate inspect --tool taskledger --project {project_arg}",
        (
            f"ledgermigrate plan --tool taskledger --project {project_arg} "
            f"--output {plan_path}"
        ),
        f"ledgermigrate apply --plan {plan_path}",
        "taskledger doctor",
    ]
    message = (
        f"TASKLEDGER_MIGRATION_REQUIRED: {description} "
        "This Taskledger version detects but does not migrate it. Install or "
        "upgrade ledgermigrate and run:\n"
        + "\n".join(f"  {command}" for command in remediation)
    )
    details: dict[str, object] = {
        "project_root": str(project_root),
        "source_format": source_format,
        "target_version": TASKLEDGER_STORAGE_LAYOUT_VERSION,
        "remediation": remediation,
        "next_commands": remediation,
    }
    if storage_layout_version is not None:
        details["storage_layout_version"] = storage_layout_version
    if additional_details is not None:
        details.update(additional_details)
    return LaunchError(
        message,
        code="TASKLEDGER_MIGRATION_REQUIRED",
        details=details,
        remediation=remediation,
    )
