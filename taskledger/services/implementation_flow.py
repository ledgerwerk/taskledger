from __future__ import annotations

import os
import shlex
from dataclasses import replace
from pathlib import Path

from taskledger.domain.external_work import external_work_target_is_finalized
from taskledger.domain.models import ActorRef, HarnessRef, TaskRecord, TaskRunRecord
from taskledger.domain.policies import implementation_mutation_decision
from taskledger.domain.states import (
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_INVALID_TRANSITION,
    IMPLEMENTABLE_TASK_STAGES,
)
from taskledger.errors import LaunchError
from taskledger.services import command_runner
from taskledger.services.command_runner import (
    _command_output,
    _command_summary,
    _write_command_artifact,
)
from taskledger.services.run_store import (
    _lock_for_mutation,
    _release_lock,
    _require_lock,
    _require_run,
    _require_running_run,
    _start_run,
)
from taskledger.services.task_collections import (
    _require_todos_complete_for_implementation_finish,
    append_todo_evidence_ref,
    resolve_evidence_todo,
)
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.services.task_queries import _require_accepted_plan_record
from taskledger.services.task_queries import (
    ensure_dependencies_done as _ensure_dependencies_done,
)
from taskledger.services.task_views import _lifecycle_payload
from taskledger.storage.task_store import (
    list_changes,
    resolve_task,
    save_run,
    save_task,
)
from taskledger.timeutils import utc_now_iso


def start_implementation(
    workspace_root: Path,
    task_ref: str,
    *,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
    repair_expired_lock: bool = False,
) -> dict[str, object]:
    """Start an implementation run after plan and lifecycle checks pass.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="start implementation for")
    return _start_implementation_for_task(
        workspace_root,
        task,
        actor=actor,
        harness=harness,
    )


def _start_implementation_for_task(
    workspace_root: Path,
    task: TaskRecord,
    *,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
    repair_expired_lock: bool = False,
) -> dict[str, object]:
    if task.status_stage not in IMPLEMENTABLE_TASK_STAGES:
        raise _cli_error(
            "Implementation requires approved or failed_validation state.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    _require_accepted_plan_record(workspace_root, task, action="Implementation")
    _ensure_dependencies_done(workspace_root, task)
    run = _start_run(
        workspace_root,
        task,
        run_type="implementation",
        stage="implementing",
        actor=actor,
        harness=harness,
    )
    updated = replace(
        resolve_task(workspace_root, task.id),
        latest_implementation_run=run.run_id,
        status_stage="implementing",
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "implementation.started",
        {"run_id": run.run_id},
    )
    from taskledger.services.external_work_tracking import (
        capture_external_work_baselines,
    )

    warnings = capture_external_work_baselines(workspace_root, updated, run)
    return _lifecycle_payload(
        "implement start",
        replace(updated, status_stage=task.status_stage),
        warnings=warnings,
        changed=True,
        run=run,
        lock=_require_lock(workspace_root, updated.id),
    )


def restart_implementation(
    workspace_root: Path,
    task_ref: str,
    *,
    summary: str,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
    repair_expired_lock: bool = False,
) -> dict[str, object]:
    """Restart implementation with a new run under lifecycle policy.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="restart implementation for")
    if task.status_stage != "failed_validation":
        raise _cli_error(
            "Implementation restart requires failed_validation state.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    _require_accepted_plan_record(
        workspace_root,
        task,
        action="Implementation restart",
    )
    if task.latest_validation_run is None:
        raise _cli_error(
            "Implementation restart requires a failed validation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    validation_run = _require_run(workspace_root, task, task.latest_validation_run)
    if (
        validation_run.run_type != "validation"
        or validation_run.status not in {"failed", "blocked"}
        or validation_run.result not in {"failed", "blocked"}
    ):
        raise _cli_error(
            (
                "Implementation restart requires the latest validation run "
                "to be failed or blocked."
            ),
            EXIT_CODE_INVALID_TRANSITION,
        )
    if task.latest_implementation_run is None:
        raise _cli_error(
            "Implementation restart requires a previous implementation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    previous_run = _require_run(workspace_root, task, task.latest_implementation_run)
    if previous_run.run_type != "implementation":
        raise _cli_error(
            "Implementation restart requires a previous implementation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    restart_summary = summary.strip()
    if not restart_summary:
        raise _cli_error(
            "Implementation restart requires a non-empty summary.",
            EXIT_CODE_BAD_INPUT,
        )
    _ensure_dependencies_done(workspace_root, task)
    run = _start_run(
        workspace_root,
        task,
        run_type="implementation",
        stage="implementing",
        actor=actor,
        harness=harness,
    )
    restarted = replace(
        run,
        resumes_run_id=previous_run.run_id,
        worklog=(
            f"Restart summary: {restart_summary}",
            (
                "Restarted after "
                f"validation run {validation_run.run_id} "
                f"({validation_run.result})."
            ),
            *run.worklog,
        ),
    )
    save_run(workspace_root, restarted)
    updated = replace(
        resolve_task(workspace_root, task.id),
        latest_implementation_run=restarted.run_id,
        status_stage="implementing",
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "implementation.started",
        {
            "run_id": restarted.run_id,
            "restart": True,
            "summary": restart_summary,
            "after_validation_run": validation_run.run_id,
            "resumes_run_id": previous_run.run_id,
        },
    )
    return _lifecycle_payload(
        "implement restart",
        replace(updated, status_stage=task.status_stage),
        warnings=[],
        changed=True,
        run=restarted,
        lock=_require_lock(workspace_root, updated.id),
    )


def resume_implementation(
    workspace_root: Path,
    task_ref: str,
    *,
    run_id: str | None = None,
    reason: str,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
    repair_expired_lock: bool = False,
) -> dict[str, object]:
    """Resume an existing implementation run and reacquire its lock.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="resume implementation for")
    resume_reason = reason.strip()
    if not resume_reason:
        raise _cli_error(
            "Implementation resume requires --reason.",
            EXIT_CODE_BAD_INPUT,
        )
    if task.status_stage not in {"approved", "implementing"}:
        raise _cli_error(
            "Implementation resume requires approved or implementing state.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    _require_accepted_plan_record(
        workspace_root,
        task,
        action="Implementation resume",
    )
    selected_run_id = run_id or task.latest_implementation_run
    run = _require_run(workspace_root, task, selected_run_id)
    if run.run_type != "implementation" or run.status != "running":
        raise _cli_error(
            "Implementation resume requires a running implementation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    from taskledger.services.actors import resolve_effective_identity

    resolved_actor, resolved_harness = resolve_effective_identity(
        workspace_root,
        actor=actor,
        harness=harness,
        cwd=workspace_root,
        role="implementer",
    )
    from taskledger.services.run_recovery import reacquire_run_lock

    resumed = reacquire_run_lock(
        workspace_root,
        task=task,
        run=run,
        expected_stage="implementing",
        reason=resume_reason,
        actor=resolved_actor,
        harness=resolved_harness,
        repair_expired_lock=repair_expired_lock,
    )
    if resumed.already_active:
        payload = _lifecycle_payload(
            "implement resume",
            task,
            warnings=[],
            changed=False,
            run=run,
            lock=resumed.lock,
        )
        payload["already_active"] = True
        payload["next_command"] = f"taskledger next-action --task {task.id}"
        return payload
    lock = resumed.lock
    from taskledger.services.external_work_tracking import (
        recover_pending_external_work_commands,
    )

    recovery_warnings = recover_pending_external_work_commands(workspace_root, run)
    updated = replace(
        task,
        latest_implementation_run=run.run_id,
        status_stage="implementing",
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "run.resumed",
        {
            "run_id": run.run_id,
            "run_type": "implementation",
            "reason": resume_reason,
        },
    )
    return _lifecycle_payload(
        "implement resume",
        replace(updated, status_stage=task.status_stage),
        warnings=recovery_warnings,
        changed=True,
        run=run,
        lock=lock,
    )


def _require_running_implementation_with_decision(
    workspace_root: Path,
    task_ref: str,
    *,
    action: str,
) -> tuple[TaskRecord, TaskRunRecord]:
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation=action + " on")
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
            action=action,
        )
    )
    return task, run


def log_implementation(
    workspace_root: Path,
    task_ref: str,
    *,
    message: str,
) -> TaskRunRecord:
    """Append a progress message to the active implementation run.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task, run = _require_running_implementation_with_decision(
        workspace_root,
        task_ref,
        action="log implementation work",
    )
    updated = replace(run, worklog=(*run.worklog, message.strip()))
    save_run(workspace_root, updated)
    _append_event(
        workspace_root,
        task.id,
        "implementation.logged",
        {"run_id": run.run_id, "message": message.strip()},
    )
    return updated


def add_implementation_deviation(
    workspace_root: Path,
    task_ref: str,
    *,
    message: str,
) -> TaskRunRecord:
    """Record an implementation deviation on the active run.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task, run = _require_running_implementation_with_decision(
        workspace_root,
        task_ref,
        action="record implementation deviations",
    )
    updated = replace(
        run,
        deviations_from_plan=(*run.deviations_from_plan, message.strip()),
    )
    save_run(workspace_root, updated)
    _append_event(
        workspace_root,
        task.id,
        "implementation.logged",
        {"run_id": run.run_id, "deviation": message.strip()},
    )
    return updated


def add_implementation_artifact(
    workspace_root: Path,
    task_ref: str,
    *,
    path: str,
    summary: str,
) -> TaskRunRecord:
    """Attach an artifact reference to the active implementation run.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task, run = _require_running_implementation_with_decision(
        workspace_root,
        task_ref,
        action="record implementation artifacts",
    )
    updated = replace(
        run,
        artifact_refs=(*run.artifact_refs, f"{path}: {summary.strip()}"),
    )
    save_run(workspace_root, updated)
    _append_event(
        workspace_root,
        task.id,
        "implementation.logged",
        {"run_id": run.run_id, "artifact": path, "summary": summary.strip()},
    )
    return updated


def run_implementation_command(
    workspace_root: Path,
    task_ref: str,
    *,
    argv: tuple[str, ...],
    command_cwd: Path | None = None,
    todo_id: str | None = None,
) -> dict[str, object]:
    """Execute a managed command and record origin and target evidence.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    import time

    from taskledger.domain.external_work import ExternalWorkCommand
    from taskledger.ids import uuid7
    from taskledger.services.agent_logging import record_managed_shell_command
    from taskledger.services.external_work_tracking import (
        ensure_external_target_not_excluded,
        redact_external_work_output,
        resolve_external_command_target,
        touch_external_work,
    )
    from taskledger.services.workspace_snapshot import (
        SNAPSHOT_FORMAT,
        capture_workspace_content_snapshot,
        workspace_snapshot_fingerprint,
    )
    from taskledger.storage.external_work import (
        append_external_work_command,
        write_external_work_artifact,
    )
    from taskledger.timeutils import utc_now_iso

    if not argv:
        raise _cli_error(
            "implement command requires a command to run.",
            EXIT_CODE_BAD_INPUT,
        )
    task, run = _require_running_implementation_with_decision(
        workspace_root,
        task_ref,
        action="record implementation commands",
    )

    focused_todo = resolve_evidence_todo(workspace_root, task.id, todo_id)
    execution_cwd = Path(os.path.abspath((command_cwd or workspace_root).expanduser()))
    external_target = resolve_external_command_target(workspace_root, execution_cwd)
    if external_target is not None and external_target.project_uuid is not None:
        ensure_external_target_not_excluded(
            workspace_root, run.run_id, external_target.project_uuid
        )
    external_work_id: str | None = None
    execution_workspace_root = workspace_root
    pending_external_command: ExternalWorkCommand | None = None
    if external_target is not None:
        touched = touch_external_work(workspace_root, task.id, external_target.root)
        work_id = touched.get("external_work_id")
        if not isinstance(work_id, str):
            raise LaunchError("External work touch did not return a record identity.")
        external_work_id = work_id
        execution_workspace_root = external_target.root
        target_initial_snapshot = capture_workspace_content_snapshot(
            external_target.root
        )
        pending_external_command = ExternalWorkCommand(
            evidence_id=f"impl-{uuid7()}",
            timestamp=utc_now_iso(),
            argv=argv,
            cwd=execution_cwd.relative_to(external_target.root).as_posix(),
            exit_code=None,
            duration_ms=0,
            snapshot_fingerprint=workspace_snapshot_fingerprint(
                target_initial_snapshot
            ),
            actor=run.actor,
            harness=run.harness,
            status="pending",
        )
        append_external_work_command(
            external_target.root, external_work_id, pending_external_command
        )

    started = time.monotonic()
    try:
        completed = command_runner.run_managed_command(
            argv,
            cwd=execution_cwd,
            workspace_root=execution_workspace_root,
            prefer_workspace_virtualenv=external_target is not None,
        )
    except BaseException:
        if (
            external_target is not None
            and external_work_id is not None
            and pending_external_command is not None
        ):
            try:
                append_external_work_command(
                    external_target.root,
                    external_work_id,
                    replace(pending_external_command, status="unknown"),
                )
            except LaunchError:
                pass
        raise
    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    command_snapshot = capture_workspace_content_snapshot(workspace_root)
    target_snapshot = (
        capture_workspace_content_snapshot(external_target.root)
        if external_target is not None
        else None
    )
    record_managed_shell_command(
        workspace_root,
        task_id=task.id,
        run_id=run.run_id,
        run_type="implementation",
        argv=argv,
        exit_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        command_cwd=execution_cwd,
    )
    output = _command_output(argv, completed.stdout, completed.stderr)
    artifact_result = None
    if len(output) > 4000 or output.count("\n") > 50:
        artifact_result = _write_command_artifact(
            workspace_root,
            task.id,
            run.run_id,
            output,
        )
    artifact_ref = artifact_result.ref if artifact_result is not None else None
    external_snapshot_fingerprint = (
        workspace_snapshot_fingerprint(target_snapshot)
        if target_snapshot is not None
        else None
    )
    from taskledger.services.check_tracking import add_check, classify_check_command

    check = add_check(
        workspace_root,
        task_ref,
        argv=argv,
        command=shlex.join(argv),
        exit_code=completed.returncode,
        summary=_command_summary(
            argv, completed.returncode, artifact_ref, artifact_result
        ),
        category=classify_check_command(argv),
        cwd=str(execution_cwd),
        workspace_git_commit=command_snapshot.git_commit,
        workspace_content_hash=command_snapshot.content_hash,
        workspace_paths_hash=command_snapshot.paths_hash,
        workspace_entry_count=command_snapshot.entry_count,
        workspace_snapshot_format=SNAPSHOT_FORMAT,
        external_target_project_uuid=(
            external_target.project_uuid if external_target is not None else None
        ),
        external_target_snapshot_fingerprint=external_snapshot_fingerprint,
        artifact_refs=((artifact_ref,) if artifact_ref else ()),
    )

    external_artifact = None
    if (
        external_target is not None
        and external_work_id is not None
        and pending_external_command is not None
        and target_snapshot is not None
    ):
        target_output = redact_external_work_output(
            workspace_root,
            external_target.root,
            output,
        )
        artifact = write_external_work_artifact(
            external_target.root,
            external_work_id,
            pending_external_command.evidence_id,
            target_output,
        )
        external_artifact = artifact
        command_evidence = replace(
            pending_external_command,
            exit_code=completed.returncode,
            duration_ms=duration_ms,
            snapshot_fingerprint=workspace_snapshot_fingerprint(target_snapshot),
            artifact_ref=artifact.ref,
            status="recorded",
        )
        append_external_work_command(
            external_target.root,
            external_work_id,
            command_evidence,
        )
    if focused_todo is not None:
        append_todo_evidence_ref(
            workspace_root, task.id, focused_todo.id, check_id=check.check_id
        )
    result: dict[str, object] = {
        "kind": "implementation_check",
        "task_id": check.task_id,
        "check": check.to_dict(),
        "change": None,
        "exit_code": completed.returncode,
        "cwd": str(execution_cwd),
        "artifact_path": artifact_ref,
        "artifact_truncated": artifact_result.truncated if artifact_result else False,
        "artifact_original_bytes": artifact_result.original_bytes
        if artifact_result
        else None,
        "artifact_stored_bytes": artifact_result.stored_bytes
        if artifact_result
        else None,
        "artifact_limit_bytes": artifact_result.limit_bytes
        if artifact_result
        else None,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }
    if external_target is not None and external_artifact is not None:
        result.update(
            {
                "external_work_id": external_work_id,
                "external_target_project_uuid": external_target.project_uuid,
                "external_artifact_path": external_artifact.ref,
                "external_artifact_truncated": external_artifact.truncated,
                "external_artifact_original_bytes": external_artifact.original_bytes,
                "external_artifact_stored_bytes": external_artifact.stored_bytes,
                "external_artifact_limit_bytes": external_artifact.limit_bytes,
            }
        )
    return result


def finish_implementation(
    workspace_root: Path,
    task_ref: str,
    *,
    summary: str,
) -> dict[str, object]:
    """Finish the active implementation after checking its todo gate.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="finish implementation for")
    run = _require_running_run(
        workspace_root,
        task,
        task.latest_implementation_run,
        expected_type="implementation",
    )
    warnings = _implementation_finish_warnings(workspace_root, task.id, run.run_id)
    _require_todos_complete_for_implementation_finish(workspace_root, task)
    from taskledger.services.external_work_tracking import reconcile_external_work_run
    from taskledger.storage.external_work import find_external_work_run

    warnings.extend(reconcile_external_work_run(workspace_root, task, run))
    manifest = find_external_work_run(workspace_root, run.run_id)
    pending_targets = []
    for target in manifest.targets if manifest is not None else ():
        if external_work_target_is_finalized(target):
            continue
        reason = target.finalization_error or "target finalization is pending"
        if target.source == "explicit" or target.external_work_id is not None:
            allowed_action = (
                "Finalize the existing target work evidence and retry finish; "
                "this target cannot be excluded."
            )
        elif "changes lack explicit touch attribution" in reason:
            allowed_action = (
                "After verifying no work from this run was performed there, use "
                f"`taskledger implement external resolve --task {task.id} "
                f"--target {target.target_project_uuid} --disposition not-in-scope "
                '--reason "<truthful reason>"`. Do not touch retroactively; a clean '
                "commit does not remove a baseline content delta."
            )
        else:
            allowed_action = (
                "Restore and verify the exact target identity, then retry finish; "
                "do not use an exclusion for unresolved identity or evidence."
            )
        pending_targets.append(
            {
                "target_project_uuid": target.target_project_uuid,
                "project_name": target.project_name,
                "source": target.source,
                "finalization_state": target.finalization_state,
                "reason": reason,
                "allowed_action": allowed_action,
            }
        )
    if pending_targets:
        raise LaunchError(
            "External work finalization is incomplete; "
            "resolve targets and retry finish.",
            code="EXTERNAL_WORK_FINALIZATION_PENDING",
            details={"targets": pending_targets},
            remediation=["Resume the implementation run and retry `implement finish`."],
        )
    from taskledger.services.git_utils import capture_workspace_snapshot
    from taskledger.services.workspace_snapshot import (
        SNAPSHOT_FORMAT,
        capture_workspace_content_snapshot,
        compare_implementation_snapshot,
        save_workspace_snapshot_manifest,
        workspace_snapshot_manifest_path,
    )

    snapshot = capture_workspace_snapshot(workspace_root)
    snapshot_path = workspace_snapshot_manifest_path(
        workspace_root, task.id, run.run_id
    )
    content_snapshot = capture_workspace_content_snapshot(
        workspace_root, snapshot_path=snapshot_path
    )
    snapshot_ref = save_workspace_snapshot_manifest(
        workspace_root, task.id, run.run_id, content_snapshot
    )
    finished = replace(
        run,
        status="finished",
        finished_at=utc_now_iso(),
        summary=summary.strip(),
        workspace_git_commit=snapshot.git_commit,
        workspace_dirty=snapshot.dirty,
        workspace_diff_hash=snapshot.diff_hash,
        workspace_status_hash=snapshot.status_hash,
        workspace_snapshot_at=snapshot.captured_at,
        workspace_content_hash=content_snapshot.content_hash,
        workspace_paths_hash=content_snapshot.paths_hash,
        workspace_entry_count=content_snapshot.entry_count,
        workspace_snapshot_format=SNAPSHOT_FORMAT,
        workspace_snapshot_ref=snapshot_ref,
    )
    evaluation = compare_implementation_snapshot(workspace_root, task, finished)
    if not evaluation.ok:
        raise LaunchError(
            "Implementation finish produced an unstable snapshot baseline.",
            code="SNAPSHOT_REFRESH_UNSTABLE",
            exit_code=4,
            details={"evaluation": evaluation.to_dict()},
            remediation=["Run `taskledger doctor` and inspect snapshot storage."],
        )
    save_run(workspace_root, finished)
    updated = replace(task, status_stage="implemented", updated_at=utc_now_iso())
    save_task(workspace_root, updated)
    _release_lock(
        workspace_root,
        task=updated,
        expected_stage="implementing",
        run_id=run.run_id,
        target_stage="implemented",
        event_name="stage.completed",
    )
    _append_event(
        workspace_root,
        updated.id,
        "implementation.finished",
        {"run_id": run.run_id},
    )
    return _lifecycle_payload(
        "implement finish",
        updated,
        warnings=warnings,
        changed=True,
        run=finished,
    )


def _implementation_finish_warnings(
    workspace_root: Path,
    task_id: str,
    run_id: str,
) -> list[str]:
    changes = [
        change
        for change in list_changes(workspace_root, task_id)
        if change.implementation_run == run_id
    ]
    if not changes:
        return []

    has_manual_change = any(change.kind != "scan" for change in changes)
    has_git_scan = any(change.kind == "scan" for change in changes)
    if not has_manual_change or has_git_scan:
        return []

    if not _is_git_workspace(workspace_root):
        return []

    return [
        (
            "Warning: implementation has manual change records but no git-backed "
            "scan. Recommended: taskledger implement scan-changes --from-git "
            '--summary "Implementation diff summary."'
        )
    ]


def _is_git_workspace(workspace_root: Path) -> bool:
    try:
        probe = command_runner.run_command(
            ("git", "rev-parse", "--is-inside-work-tree"),
            cwd=workspace_root,
        )
    except OSError:
        return False
    return probe.returncode == 0
