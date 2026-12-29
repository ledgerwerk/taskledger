"""Check tracking service for implementation verification commands."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Literal

from taskledger.domain.models import ImplementationCheckRecord
from taskledger.domain.policies import implementation_mutation_decision
from taskledger.ids import next_project_id
from taskledger.services.run_store import (
    _lock_for_mutation,
    _require_running_run,
)
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.storage.task_store import (
    list_checks,
    resolve_task,
    save_check,
    save_run,
    save_task,
)
from taskledger.timeutils import utc_now_iso


def add_check(
    workspace_root: Path,
    task_ref: str,
    *,
    argv: tuple[str, ...],
    command: str,
    exit_code: int | None,
    summary: str | None = None,
    category: Literal[
        "test",
        "lint",
        "format",
        "typecheck",
        "build",
        "security",
        "other",
    ] = "other",
    artifact_refs: tuple[str, ...] = (),
    cwd: str | None = None,
    workspace_git_commit: str | None = None,
    workspace_content_hash: str | None = None,
    workspace_paths_hash: str | None = None,
    workspace_entry_count: int | None = None,
    workspace_snapshot_format: str | None = None,
    external_target_project_uuid: str | None = None,
    external_target_snapshot_fingerprint: str | None = None,
) -> ImplementationCheckRecord:
    """Record an implementation check and attach it to the active run.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="record checks on")
    run = _require_running_run(
        workspace_root,
        task,
        task.latest_implementation_run,
        expected_type="implementation",
    )
    _enforce_decision(
        implementation_mutation_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            run=run,
            action="record implementation checks",
        )
    )
    status: Literal["passed", "failed", "unknown"] = (
        "passed"
        if exit_code == 0
        else ("failed" if exit_code is not None else "unknown")
    )
    check = ImplementationCheckRecord(
        check_id=next_project_id(
            "check",
            [item.check_id for item in list_checks(workspace_root, task.id)],
        ),
        task_id=task.id,
        implementation_run=run.run_id,
        timestamp=utc_now_iso(),
        command=command,
        argv=argv,
        exit_code=exit_code,
        status=status,
        category=category,
        summary=(summary or "").strip() or None,
        cwd=cwd,
        workspace_git_commit=workspace_git_commit,
        workspace_content_hash=workspace_content_hash,
        workspace_paths_hash=workspace_paths_hash,
        workspace_entry_count=workspace_entry_count,
        workspace_snapshot_format=workspace_snapshot_format,
        external_target_project_uuid=external_target_project_uuid,
        external_target_snapshot_fingerprint=external_target_snapshot_fingerprint,
    )
    save_check(workspace_root, check)
    save_run(
        workspace_root,
        replace(
            run,
            check_refs=(*run.check_refs, check.check_id),
            artifact_refs=(*run.artifact_refs, *artifact_refs),
        ),
    )
    save_task(
        workspace_root,
        replace(
            task,
            updated_at=utc_now_iso(),
        ),
    )
    _append_event(
        workspace_root,
        task.id,
        "implementation.check.logged",
        {"check_id": check.check_id, "command": command},
    )
    return check


def classify_check_command(
    argv: tuple[str, ...],
) -> Literal["test", "lint", "format", "typecheck", "build", "security", "other"]:
    """Classify a verification command into a stable category.

    Effects:
    pure
    """
    if not argv:
        return "other"
    normalized = tuple(part.lower() for part in argv)
    if "pytest" in normalized:
        return "test"
    if (
        len(normalized) >= 3
        and normalized[:2] == ("python", "-m")
        and normalized[2] == "pytest"
    ):
        return "test"
    if normalized[0] == "ruff":
        if "format" in normalized:
            return "format"
        return "lint"
    if normalized[0] in {"mypy", "pyright", "pyre"}:
        return "typecheck"
    if normalized[0] in {"tox", "nox"}:
        return "test"
    if normalized[0] in {"npm", "pnpm", "yarn"} and "test" in normalized:
        return "test"
    return "other"
