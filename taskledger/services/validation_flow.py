from __future__ import annotations

import getpass
import os
import shlex
from dataclasses import replace
from pathlib import Path
from typing import Literal, cast

from taskledger.domain.models import (
    ActorRef,
    CriterionWaiver,
    HarnessRef,
    PlanRecord,
    TaskRecord,
    TaskRunRecord,
    ValidationCheck,
)
from taskledger.domain.policies import validation_check_decision
from taskledger.domain.states import (
    EXIT_CODE_BAD_INPUT,
    EXIT_CODE_GENERIC_FAILURE,
    EXIT_CODE_INVALID_TRANSITION,
    TaskStatusStage,
    normalize_validation_check_status,
    normalize_validation_result,
)
from taskledger.errors import LaunchError
from taskledger.services import command_runner
from taskledger.services.check_reuse import evaluate_implementation_check_reuse
from taskledger.services.command_runner import (
    _command_output,
    _command_summary,
    _write_command_artifact,
)
from taskledger.services.run_store import (
    _lock_for_mutation,
    _release_lock,
    _require_lock,
    _require_matching_active_lock,
    _require_run,
    _require_running_run,
    _start_run,
)
from taskledger.services.task_events import append_task_event as _append_event
from taskledger.services.task_policy import cli_error as _cli_error
from taskledger.services.task_policy import enforce_decision as _enforce_decision
from taskledger.services.task_policy import ensure_not_archived as _ensure_not_archived
from taskledger.services.task_views import _lifecycle_payload
from taskledger.services.validation import (
    build_validation_gate_report as _build_validation_gate_report,
)
from taskledger.storage.task_store import (
    resolve_plan,
    resolve_task,
    save_run,
    save_task,
)
from taskledger.timeutils import utc_now_iso


def start_validation(
    workspace_root: Path,
    task_ref: str,
    *,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
    refresh_implementation_snapshot_first: bool = False,
    refresh_reason: str | None = None,
) -> dict[str, object]:
    """Start validation for a finished implementation run.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="start validation for")
    if task.status_stage != "implemented":
        raise _cli_error(
            "Validation requires implemented state.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    impl_run = _require_run(workspace_root, task, task.latest_implementation_run)
    if impl_run.run_type != "implementation" or impl_run.status != "finished":
        raise _cli_error(
            "Validation requires a finished implementation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if refresh_implementation_snapshot_first:
        from taskledger.services.workspace_snapshot import (
            refresh_implementation_snapshot,
        )

        if refresh_reason is None or not refresh_reason.strip():
            raise _cli_error(
                "--reason is required with --refresh-implementation-snapshot.",
                EXIT_CODE_BAD_INPUT,
            )
        refresh_implementation_snapshot(
            workspace_root,
            task.id,
            reason=refresh_reason,
            actor=actor,
            harness=harness,
        )
        task = resolve_task(workspace_root, task.id)
        impl_run = _require_run(workspace_root, task, task.latest_implementation_run)
    _ensure_implementation_snapshot_current(workspace_root, task, impl_run)
    run = _start_run(
        workspace_root,
        task,
        run_type="validation",
        stage="validating",
        actor=actor,
        harness=harness,
    )
    updated_run = replace(run, based_on_implementation_run=impl_run.run_id)
    save_run(workspace_root, updated_run)
    updated = replace(
        resolve_task(workspace_root, task.id),
        latest_validation_run=updated_run.run_id,
        updated_at=utc_now_iso(),
    )
    save_task(workspace_root, updated)
    _append_event(
        workspace_root,
        updated.id,
        "validation.started",
        {"run_id": updated_run.run_id},
    )
    return _lifecycle_payload(
        "validate start",
        updated,
        warnings=[],
        changed=True,
        run=updated_run,
        lock=_require_lock(workspace_root, updated.id),
    )


def resume_validation(
    workspace_root: Path,
    task_ref: str,
    *,
    run_id: str | None = None,
    reason: str,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
    repair_expired_lock: bool = False,
) -> dict[str, object]:
    """Resume the latest validation run and reacquire its lifecycle lock.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="resume validation for")
    resume_reason = reason.strip()
    if not resume_reason:
        raise _cli_error("Validation resume requires --reason.", EXIT_CODE_BAD_INPUT)
    if task.status_stage != "implemented":
        raise _cli_error(
            "Validation resume requires implemented state.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    selected_run_id = run_id or task.latest_validation_run
    if selected_run_id is None or selected_run_id != task.latest_validation_run:
        raise _cli_error(
            "Validation resume requires the latest validation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    run = _require_run(workspace_root, task, selected_run_id)
    if run.run_type != "validation" or run.status != "running":
        raise _cli_error(
            "Validation resume requires a running validation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    if not run.based_on_implementation_run:
        raise _cli_error(
            "Validation run has no implementation basis and cannot be resumed.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    implementation_run = _require_run(
        workspace_root, task, run.based_on_implementation_run
    )
    if (
        run.based_on_implementation_run != task.latest_implementation_run
        or implementation_run.run_type != "implementation"
        or implementation_run.status != "finished"
    ):
        raise _cli_error(
            "Validation run is not based on the task's current finished "
            "implementation run.",
            EXIT_CODE_INVALID_TRANSITION,
        )
    from taskledger.services.actors import resolve_effective_identity
    from taskledger.services.run_recovery import reacquire_run_lock

    resolved_actor, resolved_harness = resolve_effective_identity(
        workspace_root,
        actor=actor,
        harness=harness,
        cwd=workspace_root,
        role="validator",
    )
    resumed = reacquire_run_lock(
        workspace_root,
        task=task,
        run=run,
        expected_stage="validating",
        reason=resume_reason,
        actor=resolved_actor,
        harness=resolved_harness,
        repair_expired_lock=repair_expired_lock,
    )
    payload = _lifecycle_payload(
        "validate resume",
        task,
        warnings=[],
        changed=not resumed.already_active,
        run=run,
        lock=resumed.lock,
    )
    payload["already_active"] = resumed.already_active
    payload["repaired_expired_lock"] = resumed.repaired_expired_lock
    payload["previous_lock_id"] = resumed.previous_lock_id
    if not resumed.already_active:
        _append_event(
            workspace_root,
            task.id,
            "run.resumed",
            {
                "run_id": run.run_id,
                "run_type": "validation",
                "reason": resume_reason,
                "repaired_expired_lock": resumed.repaired_expired_lock,
                "previous_lock_id": resumed.previous_lock_id,
                "new_lock_id": resumed.lock.lock_id,
            },
        )
    payload["next_command"] = f"taskledger next-action --task {task.id}"
    return payload


def validation_status(
    workspace_root: Path,
    task_ref: str,
    *,
    run_id: str | None = None,
) -> dict[str, object]:
    """Show validation status and checks for one task run.

    Effects:
    filesystem-read
    """
    task = resolve_task(workspace_root, task_ref)
    run = None
    if run_id:
        from taskledger.storage.task_store import resolve_run

        run = resolve_run(workspace_root, task.id, run_id)

    report = _build_validation_gate_report(workspace_root, task, run)
    if task.latest_implementation_run is not None:
        impl_run = _require_run(workspace_root, task, task.latest_implementation_run)
        if impl_run.run_type == "implementation":
            from taskledger.services.workspace_snapshot import (
                compare_implementation_snapshot,
            )

            evaluation = compare_implementation_snapshot(workspace_root, task, impl_run)
            report["implementation_snapshot"] = evaluation.to_dict()
    from taskledger.services.check_reuse import reusable_implementation_checks

    if run is None and task.latest_validation_run is not None:
        from taskledger.storage.task_store import resolve_run

        run = resolve_run(workspace_root, task.id, task.latest_validation_run)
    if run is not None and run.run_type == "validation":
        report["implementation_check_reuse"] = [
            evaluation.to_dict()
            for evaluation in reusable_implementation_checks(workspace_root, task, run)
        ]
        if run.based_on_implementation_run is not None:
            from taskledger.services.external_work_tracking import (
                external_work_validation_issues,
            )
            from taskledger.storage.external_work import find_external_work_run

            manifest = find_external_work_run(
                workspace_root, run.based_on_implementation_run
            )
            if manifest is not None and manifest.targets:
                implementation_run = _require_run(
                    workspace_root, task, run.based_on_implementation_run
                )
                issues = external_work_validation_issues(
                    workspace_root, task, implementation_run, run
                )
                report["external_work_validation"] = {
                    "target_count": len(manifest.targets),
                    "current": not issues,
                    "issues": issues,
                }
    return {"kind": "validation_status", "result": report}


def _require_running_validation_with_decision(
    workspace_root: Path,
    task_ref: str,
) -> tuple[TaskRecord, TaskRunRecord]:
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="record validation checks on")
    run = _require_running_run(
        workspace_root,
        task,
        task.latest_validation_run,
        expected_type="validation",
    )
    _enforce_decision(
        validation_check_decision(
            task,
            _lock_for_mutation(workspace_root, task.id),
            run=run,
        )
    )
    return task, run


def run_validation_command(
    workspace_root: Path,
    task_ref: str,
    *,
    argv: tuple[str, ...],
    command_cwd: Path | None = None,
) -> dict[str, object]:
    """Run and durably record origin and target evidence during validation.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    import time

    from taskledger.domain.external_work import ExternalWorkValidation
    from taskledger.ids import uuid7
    from taskledger.services.agent_logging import record_managed_shell_command
    from taskledger.services.external_work_tracking import (
        prepare_external_validation_record,
        redact_external_work_output,
    )
    from taskledger.services.workspace_snapshot import (
        capture_workspace_content_snapshot,
        workspace_snapshot_fingerprint,
    )
    from taskledger.storage.external_work import (
        append_external_work_validation,
        write_external_work_artifact,
    )

    if not argv:
        raise _cli_error(
            "validate command requires a command to run.", EXIT_CODE_BAD_INPUT
        )
    task, run = _require_running_validation_with_decision(workspace_root, task_ref)
    if task.latest_implementation_run is None:
        raise LaunchError("Validation command has no implementation run basis.")
    implementation_run = _require_run(
        workspace_root, task, task.latest_implementation_run
    )
    execution_cwd = Path(os.path.abspath((command_cwd or workspace_root).expanduser()))
    external = prepare_external_validation_record(
        workspace_root, task, implementation_run, execution_cwd
    )
    external_target = external[0] if external is not None else None
    external_record = external[1] if external is not None else None
    execution_workspace_root = (
        external_target.root if external_target is not None else workspace_root
    )
    pending_external_validation: ExternalWorkValidation | None = None
    if external_target is not None and external_record is not None:
        target_initial_snapshot = capture_workspace_content_snapshot(
            external_target.root
        )
        pending_external_validation = ExternalWorkValidation(
            evidence_id=f"val-{uuid7()}",
            timestamp=utc_now_iso(),
            argv=argv,
            cwd=execution_cwd.relative_to(external_target.root).as_posix(),
            result="unknown",
            origin_validation_run=run.run_id,
            actor=run.actor,
            harness=run.harness,
            snapshot_fingerprint=workspace_snapshot_fingerprint(
                target_initial_snapshot
            ),
        )
        append_external_work_validation(
            external_target.root,
            external_record.external_work_id,
            pending_external_validation,
        )
    started = time.monotonic()
    completed = command_runner.run_managed_command(
        argv,
        cwd=execution_cwd,
        workspace_root=execution_workspace_root,
        prefer_workspace_virtualenv=external_target is not None,
    )
    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    target_snapshot = (
        capture_workspace_content_snapshot(external_target.root)
        if external_target is not None
        else None
    )
    record_managed_shell_command(
        workspace_root,
        task_id=task.id,
        run_id=run.run_id,
        run_type="validation",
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
            workspace_root, task.id, run.run_id, output
        )
    artifact_ref = artifact_result.ref if artifact_result is not None else None
    summary = _command_summary(
        argv, completed.returncode, artifact_ref, artifact_result
    )
    updated_run = replace(
        run,
        worklog=(*run.worklog, summary),
        artifact_refs=(*run.artifact_refs, *((artifact_ref,) if artifact_ref else ())),
    )
    save_run(workspace_root, updated_run)
    save_task(
        workspace_root,
        replace(task, updated_at=utc_now_iso()),
    )
    event_data: dict[str, object] = {
        "run_id": run.run_id,
        "command": shlex.join(argv),
        "exit_code": completed.returncode,
        "artifact_ref": artifact_ref,
    }
    if external_target is not None and external_record is not None:
        event_data["external_work_id"] = external_record.external_work_id
    _append_event(
        workspace_root,
        task.id,
        "validation.command",
        event_data,
    )

    external_artifact = None
    external_validation_id = (
        pending_external_validation.evidence_id
        if pending_external_validation is not None
        else None
    )
    if (
        external_target is not None
        and external_record is not None
        and target_snapshot is not None
        and pending_external_validation is not None
    ):
        target_output = redact_external_work_output(
            workspace_root, external_target.root, output
        )
        artifact = write_external_work_artifact(
            external_target.root,
            external_record.external_work_id,
            pending_external_validation.evidence_id,
            target_output,
        )
        external_artifact = artifact
        validation = replace(
            pending_external_validation,
            result="passed" if completed.returncode == 0 else "failed",
            exit_code=completed.returncode,
            duration_ms=duration_ms,
            snapshot_fingerprint=workspace_snapshot_fingerprint(target_snapshot),
            artifact_ref=artifact.ref,
        )
        append_external_work_validation(
            external_target.root,
            external_record.external_work_id,
            validation,
        )
    result: dict[str, object] = {
        "kind": "validation_command",
        "task_id": task.id,
        "run_id": run.run_id,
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
    if external_target is not None and external_record is not None:
        result.update(
            {
                "external_work_id": external_record.external_work_id,
                "external_target_project_uuid": external_target.project_uuid,
                "external_validation_id": external_validation_id,
                "external_artifact_path": (
                    external_artifact.ref if external_artifact else None
                ),
                "external_artifact_truncated": (
                    external_artifact.truncated if external_artifact else False
                ),
            }
        )
    return result


def add_validation_check(
    workspace_root: Path,
    task_ref: str,
    *,
    name: str | None = None,
    criterion_id: str | None = None,
    status: str,
    details: str | None = None,
    evidence: tuple[str, ...] = (),
    implementation_check_refs: tuple[str, ...] = (),
) -> TaskRunRecord:
    """Add a criterion-linked validation check to the running validation.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task, run = _require_running_validation_with_decision(workspace_root, task_ref)
    normalized_status = normalize_validation_check_status(status)
    check_id = f"check-{len(run.checks) + 1:04d}"
    resolved_criterion = criterion_id.strip() if criterion_id else None
    if normalized_status != "not_run" and resolved_criterion is None:
        raise _cli_error(
            "Validation checks must reference --criterion unless status is not_run.",
            EXIT_CODE_BAD_INPUT,
        )

    if resolved_criterion is not None:
        if task.accepted_plan_version is None:
            raise _cli_error(
                "Cannot add criterion check without an accepted plan. "
                "Accept a plan first with: task accept-plan",
                EXIT_CODE_BAD_INPUT,
            )
        accepted_plan = resolve_plan(
            workspace_root,
            task.id,
            version=task.accepted_plan_version,
        )
        resolved_criterion = _resolve_criterion_ref(
            workspace_root,
            accepted_plan,
            resolved_criterion,
        )

    normalized_implementation_check_refs = tuple(
        item.strip() for item in implementation_check_refs if item.strip()
    )
    if normalized_implementation_check_refs:
        from taskledger.services.workspace_snapshot import (
            capture_workspace_content_snapshot,
        )
        from taskledger.storage.task_store import resolve_check

        current_state = capture_workspace_content_snapshot(workspace_root)
        for implementation_check_id in normalized_implementation_check_refs:
            implementation_check = resolve_check(
                workspace_root, task.id, implementation_check_id
            )
            evaluation = evaluate_implementation_check_reuse(
                workspace_root,
                task,
                run,
                implementation_check,
                current_state=current_state,
            )
            if not evaluation.eligible:
                raise LaunchError(
                    f"Cannot reuse implementation check {implementation_check_id}: "
                    f"{evaluation.message}",
                    details=evaluation.to_dict(),
                    code="IMPLEMENTATION_CHECK_NOT_REUSABLE",
                    exit_code=EXIT_CODE_BAD_INPUT,
                )
    resolved_evidence = tuple(item.strip() for item in evidence if item.strip())
    if normalized_implementation_check_refs:
        resolved_evidence = (
            *resolved_evidence,
            *(
                f"implementation check {item}: exact snapshot reuse"
                for item in normalized_implementation_check_refs
            ),
        )
    check = ValidationCheck(
        name=(name or resolved_criterion or check_id).strip(),
        id=check_id,
        criterion_id=resolved_criterion,
        status=normalized_status,
        details=details.strip() if details else None,
        evidence=resolved_evidence,
        implementation_check_refs=normalized_implementation_check_refs,
    )
    updated = replace(run, checks=(*run.checks, check))
    save_run(workspace_root, updated)
    _append_event(
        workspace_root,
        task.id,
        "validation.check.logged",
        {
            "run_id": run.run_id,
            "check_id": check.id,
            "criterion_id": check.criterion_id,
            "status": check.status,
            "implementation_check_refs": list(check.implementation_check_refs),
            "evidence": " | ".join(check.evidence),
            "details": check.details,
        },
    )
    return updated


def waive_criterion(
    workspace_root: Path,
    task_ref: str,
    *,
    criterion_id: str,
    reason: str,
    actor_name: str | None = None,
) -> TaskRunRecord:
    """Record an explicitly authorized waiver for a validation criterion.

    Effects:
    filesystem-read
    filesystem-write
    process-identity
    system-time
    """
    task, run = _require_running_validation_with_decision(workspace_root, task_ref)

    if task.accepted_plan_version is None:
        raise _cli_error(
            "Cannot waive criterion without an accepted plan.",
            EXIT_CODE_BAD_INPUT,
        )

    accepted_plan = resolve_plan(
        workspace_root,
        task.id,
        version=task.accepted_plan_version,
    )
    resolved_criterion = _resolve_criterion_ref(
        workspace_root,
        accepted_plan,
        criterion_id,
    )

    if not reason.strip():
        raise _cli_error("Waiver reason is required.", EXIT_CODE_BAD_INPUT)

    waiver = CriterionWaiver(
        actor=ActorRef(
            actor_type="user",
            actor_name=(actor_name or getpass.getuser() or "user").strip(),
            tool="manual",
        ),
        reason=reason.strip(),
    )

    check_id = f"check-{len(run.checks) + 1:04d}"
    check = ValidationCheck(
        name=resolved_criterion,
        id=check_id,
        criterion_id=resolved_criterion,
        status="pass",
        waiver=waiver,
    )

    updated = replace(run, checks=(*run.checks, check))
    save_run(workspace_root, updated)
    _append_event(
        workspace_root,
        task.id,
        "validation.criterion.waived",
        {
            "run_id": run.run_id,
            "check_id": check.id,
            "criterion_id": resolved_criterion,
            "reason": reason.strip(),
        },
    )
    return updated


def finish_validation(
    workspace_root: Path,
    task_ref: str,
    *,
    result: str,
    summary: str,
    recommendation: str | None = None,
) -> dict[str, object]:
    """Finish validation after enforcing mandatory evidence and todo gates.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    task = resolve_task(workspace_root, task_ref)
    _ensure_not_archived(task, operation="finish validation for")
    run = _require_running_run(
        workspace_root,
        task,
        task.latest_validation_run,
        expected_type="validation",
    )
    normalized_result = normalize_validation_result(result)
    active_lock = _require_matching_active_lock(
        workspace_root,
        task_id=task.id,
        expected_stage="validating",
        run_id=run.run_id,
    )
    if normalized_result == "passed" and run.based_on_implementation_run is not None:
        from taskledger.services.external_work_tracking import (
            external_work_validation_issues,
        )

        implementation_run = _require_run(
            workspace_root, task, run.based_on_implementation_run
        )
        external_issues = external_work_validation_issues(
            workspace_root, task, implementation_run, run
        )
        if external_issues:
            raise LaunchError(
                "External target validation is missing, failed, or stale.",
                code="EXTERNAL_WORK_VALIDATION_NOT_CURRENT",
                exit_code=EXIT_CODE_INVALID_TRANSITION,
                details={"issues": external_issues},
            )
    if normalized_result == "passed":
        _ensure_validation_can_pass(workspace_root, task, run)
    if normalized_result == "passed" and run.based_on_implementation_run is not None:
        from taskledger.services.external_work_tracking import (
            finish_external_work_records,
        )

        implementation_run = _require_run(
            workspace_root, task, run.based_on_implementation_run
        )
        finish_external_work_records(
            workspace_root,
            implementation_run,
            status="completed",
            summary=summary,
        )
    target_stage: TaskStatusStage = (
        "done" if normalized_result == "passed" else "failed_validation"
    )
    if normalized_result == "passed":
        run_status = "finished"
    elif normalized_result == "blocked":
        run_status = "blocked"
    else:
        run_status = "failed"
    finished = replace(
        run,
        status=cast(
            Literal[
                "running",
                "paused",
                "finished",
                "passed",
                "failed",
                "blocked",
                "aborted",
            ],
            run_status,
        ),
        finished_at=utc_now_iso(),
        summary=summary.strip(),
        recommendation=recommendation,
        result=normalized_result,
    )
    save_run(workspace_root, finished)
    updated = replace(task, status_stage=target_stage, updated_at=utc_now_iso())
    save_task(workspace_root, updated)
    _release_lock(
        workspace_root,
        task=updated,
        expected_stage="validating",
        run_id=run.run_id,
        target_stage=target_stage,
        event_name="stage.completed"
        if normalized_result == "passed"
        else "stage.failed",
        extra_data={"result": normalized_result},
        expected_lock_id=active_lock.lock_id,
    )
    _append_event(
        workspace_root,
        updated.id,
        "validation.finished",
        {"run_id": run.run_id, "result": normalized_result},
    )
    return _lifecycle_payload(
        "validate finish",
        updated,
        warnings=[],
        changed=True,
        run=finished,
        result=normalized_result,
    )


def _resolve_criterion_ref(
    workspace_root: Path,
    plan: PlanRecord,
    criterion_ref: str,
) -> str:
    if not plan.criteria:
        raise _cli_error(
            "No acceptance criteria defined in plan.",
            EXIT_CODE_BAD_INPUT,
        )

    normalized_ref = criterion_ref.strip().lower()
    try:
        from taskledger.refs import local_id_from_ref

        normalized_ref = local_id_from_ref(workspace_root, normalized_ref, kind="ac")
    except LaunchError:
        pass

    for criterion in plan.criteria:
        c_id_lower = criterion.id.lower()

        if c_id_lower == normalized_ref:
            return criterion.id

        parts = c_id_lower.split("-")
        if len(parts) == 2:
            prefix, number = parts

            if normalized_ref == f"{prefix}-{number}":
                return criterion.id

            ref_parts = normalized_ref.split("-")
            if len(ref_parts) == 2:
                ref_prefix, ref_number = ref_parts
                if ref_prefix == prefix:
                    try:
                        if int(ref_number) == int(number):
                            return criterion.id
                    except ValueError:
                        pass

            if normalized_ref == number:
                return criterion.id

            try:
                if int(normalized_ref) == int(number):
                    return criterion.id
            except ValueError:
                pass

    criterion_ids = ", ".join(sorted(c.id for c in plan.criteria))
    raise _cli_error(
        f"Unknown acceptance criterion: {criterion_ref}.\n"
        f"Known criteria: {criterion_ids}.",
        EXIT_CODE_BAD_INPUT,
    )


def _ensure_validation_can_pass(
    workspace_root: Path,
    task: TaskRecord,
    run: TaskRunRecord,
) -> None:
    report = _build_validation_gate_report(workspace_root, task, run)

    if not cast(bool, report["can_finish_passed"]):
        blockers = cast(list[dict[str, object]], report["blockers"])
        missing_criteria = []
        failing_criteria = []
        open_todos = []
        dependency_blockers = []

        for blocker in blockers:
            kind = blocker.get("kind")
            if kind == "criterion_missing":
                missing_criteria.append(blocker.get("ref"))
            elif kind == "criterion_fail":
                failing_criteria.append(blocker.get("ref"))
            elif kind == "todo_open":
                open_todos.append(blocker.get("ref"))
            elif kind == "dependency_blocker":
                dependency_blockers.append(blocker.get("ref"))

        raise _validation_incomplete(
            "Cannot mark validation passed because "
            "mandatory validation gates are incomplete.",
            {
                "missing_criteria": missing_criteria,
                "failing_criteria": failing_criteria,
                "open_mandatory_todos": open_todos,
                "dependency_blockers": dependency_blockers,
                "blockers": blockers,
            },
        )


def _validation_incomplete(message: str, details: dict[str, object]) -> LaunchError:
    error = LaunchError(message)
    error.taskledger_exit_code = EXIT_CODE_GENERIC_FAILURE
    error.taskledger_error_code = "VALIDATION_INCOMPLETE"
    error.taskledger_data = details
    return error


def _ensure_implementation_snapshot_current(
    workspace_root: Path,
    task: TaskRecord,
    impl_run: TaskRunRecord,
) -> None:
    """Block validation if the workspace differs from the implementation snapshot."""
    from taskledger.services.workspace_snapshot import compare_implementation_snapshot

    evaluation = compare_implementation_snapshot(workspace_root, task, impl_run)
    if evaluation.ok:
        return
    error = LaunchError(evaluation.message)
    error.taskledger_exit_code = EXIT_CODE_INVALID_TRANSITION
    error.taskledger_error_code = "IMPLEMENTATION_SNAPSHOT_MISMATCH"
    error.taskledger_data = evaluation.to_dict()
    if evaluation.command_hint:
        error.taskledger_remediation = [evaluation.command_hint]
    raise error
