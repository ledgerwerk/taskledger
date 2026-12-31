from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path

from taskledger.domain.external_work import (
    ExternalWorkBaselineSource,
    ExternalWorkFinalizationState,
    ExternalWorkOrigin,
    ExternalWorkRecord,
    ExternalWorkRunManifest,
    ExternalWorkStatus,
    ExternalWorkTargetBaseline,
    ExternalWorkTargetResolution,
    external_work_target_is_finalized,
)
from taskledger.domain.run import TaskRunRecord
from taskledger.domain.task import TaskRecord
from taskledger.errors import LaunchError
from taskledger.ids import uuid7
from taskledger.services.actors import resolve_effective_identity
from taskledger.services.external_work_diff import (
    _observed_changes,
    _snapshot_summary,
)
from taskledger.services.external_work_discovery import (
    ExternalProjectCandidate,
    ExternalProjectDiscovery,
    discover_external_projects,
    duplicate_identity_error,
    identity_verification_incomplete_error,
    resolve_external_project,
    resolve_locator_path,
    verify_worktree_identities,
)
from taskledger.services.git_utils import git_root, run_git
from taskledger.services.implementation_flow import (
    _require_running_implementation_with_decision,
)
from taskledger.services.workspace_snapshot import (
    WorkspaceContentSnapshot,
    capture_workspace_content_snapshot,
    workspace_snapshot_fingerprint,
)
from taskledger.storage.external_work import (
    append_external_work_command,
    delete_empty_external_work,
    find_external_work,
    find_external_work_run,
    get_or_create_external_work,
    list_external_work,
    load_external_work,
    save_external_work,
    save_external_work_run,
    write_external_work_artifact,
)
from taskledger.storage.project_context import (
    TaskledgerProjectContext,
    load_project_context,
)
from taskledger.storage.task_store import resolve_task_or_active
from taskledger.timeutils import utc_now_iso


def _origin_task_uuid(task: TaskRecord) -> str:
    if task.task_uuid is None:
        raise LaunchError("External work requires the origin task's canonical UUID.")
    return task.task_uuid


def _target_locator(origin_root: Path, target_root: Path) -> str:
    try:
        return Path(os.path.relpath(target_root, origin_root)).as_posix()
    except ValueError as exc:
        raise LaunchError(
            "External target cannot be represented as a "
            "portable origin-relative locator."
        ) from exc


def _target_baseline(
    candidate: ExternalProjectCandidate,
    origin_root: Path,
    *,
    source: ExternalWorkBaselineSource,
) -> ExternalWorkTargetBaseline:
    if candidate.project_uuid is None:
        raise LaunchError("External target has no initialized project UUID.")
    snapshot = capture_workspace_content_snapshot(candidate.root)
    return ExternalWorkTargetBaseline(
        target_project_uuid=candidate.project_uuid,
        target_locator=_target_locator(origin_root, candidate.root),
        project_name=candidate.project_name,
        source=source,
        snapshot=snapshot.to_dict(),
    )


def capture_external_work_baselines(
    workspace_root: Path, task: TaskRecord, run: TaskRunRecord
) -> list[str]:
    """Capture eligible discovered targets before implementation changes.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    context = load_project_context(workspace_root)
    if context.project_uuid is None:
        return ["External work baselines require a stable origin project UUID."]
    if git_root(context.project_root) is None:
        return []
    origin_root = context.project_root
    warnings: list[str] = []
    try:
        discovery = discover_external_projects(origin_root)
    except LaunchError as exc:
        return [
            f"External work discovery failed; no target baselines were captured: {exc}"
        ]
    if discovery.truncated:
        warnings.append(
            "External project discovery was truncated; it is not exhaustive."
        )
    targets: list[ExternalWorkTargetBaseline] = []
    for candidate in discovery.candidates:
        if candidate.root == origin_root:
            continue
        if not candidate.eligible:
            warnings.append(
                f"External target {candidate.root} was not baselined "
                f"({candidate.status}): "
                f"{candidate.reason or 'no additional detail.'}"
            )
            continue
        if candidate.project_uuid == context.project_uuid:
            warnings.append(
                f"External target {candidate.root} shares the origin "
                "project UUID and is ambiguous."
            )
            continue
        try:
            targets.append(
                _target_baseline(candidate, origin_root, source="discovered")
            )
        except LaunchError as exc:
            warnings.append(
                f"External target {candidate.root} could not be baselined: {exc}"
            )
    if not targets:
        return warnings
    manifest = ExternalWorkRunManifest(
        origin_project_uuid=context.project_uuid,
        origin_task_uuid=_origin_task_uuid(task),
        implementation_run=run.run_id,
        started_at=run.started_at,
        updated_at=utc_now_iso(),
        targets=tuple(sorted(targets, key=lambda item: item.target_project_uuid)),
    )
    try:
        save_external_work_run(origin_root, manifest)
    except LaunchError as exc:
        warnings.append(f"External target baselines could not be persisted: {exc}")
    return warnings


def _new_manifest(
    origin_project_uuid: str, task: TaskRecord, run: TaskRunRecord
) -> ExternalWorkRunManifest:
    return ExternalWorkRunManifest(
        origin_project_uuid=origin_project_uuid,
        origin_task_uuid=_origin_task_uuid(task),
        implementation_run=run.run_id,
        started_at=run.started_at,
        updated_at=utc_now_iso(),
    )


def _save_manifest_target(
    origin_root: Path,
    manifest: ExternalWorkRunManifest,
    target: ExternalWorkTargetBaseline,
) -> ExternalWorkRunManifest:
    targets = [
        item
        for item in manifest.targets
        if item.target_project_uuid != target.target_project_uuid
    ]
    targets.append(target)
    persisted = find_external_work_run(origin_root, manifest.implementation_run)
    if persisted != manifest and (persisted is not None or manifest.targets):
        raise LaunchError(
            "External work run manifest changed during target update.",
            code="EXTERNAL_WORK_RESOLUTION_STALE",
        )
    updated = replace(
        manifest,
        updated_at=utc_now_iso(),
        targets=tuple(sorted(targets, key=lambda item: item.target_project_uuid)),
    )
    return save_external_work_run(
        origin_root,
        updated,
        expected_manifest=persisted,
        compare_expected=True,
    )


def _record_for_target(
    target_root: Path,
    origin_context: TaskledgerProjectContext,
    task: TaskRecord,
    run: TaskRunRecord,
    target_project_uuid: str,
) -> tuple[ExternalWorkRecord, bool]:
    origin_uuid = origin_context.project_uuid
    if origin_uuid is None:
        raise LaunchError("External work origin project has no stable UUID.")
    task_uuid = _origin_task_uuid(task)
    identity = (
        origin_uuid,
        task_uuid,
        run.run_id,
        target_project_uuid,
    )
    existing = find_external_work(target_root, identity)
    if existing is not None:
        return existing, False
    prior_attempts = [
        item
        for item in list_external_work(target_root)
        if item.origin.project_uuid == origin_uuid
        and item.origin.task_uuid == task_uuid
        and item.target_project_uuid == target_project_uuid
    ]
    previous_attempt = max(
        prior_attempts,
        key=lambda item: (item.updated_at, item.external_work_id),
        default=None,
    )
    proposed = ExternalWorkRecord(
        external_work_id=str(uuid7()),
        origin=ExternalWorkOrigin(
            project_uuid=origin_uuid,
            task_uuid=task_uuid,
            implementation_run=run.run_id,
            project_name=str(
                origin_context.project_name or origin_context.project_root.name
            ),
            task_title=task.title,
            task_alias=task.slug,
        ),
        target_project_uuid=target_project_uuid,
        status="open",
        started_at=run.started_at,
        previous_attempt_id=(
            previous_attempt.external_work_id if previous_attempt is not None else None
        ),
        updated_at=utc_now_iso(),
    )
    return get_or_create_external_work(target_root, proposed)


def _validate_exact_external_candidate(
    candidate: ExternalProjectCandidate,
    origin_project_uuid: str,
    discovery: ExternalProjectDiscovery | None,
) -> ExternalProjectCandidate:
    if discovery is not None:
        exact = next(
            (item for item in discovery.candidates if item.root == candidate.root), None
        )
        same_identity = [
            item
            for item in discovery.candidates
            if candidate.project_uuid is not None
            and item.project_uuid == candidate.project_uuid
            and item.root != candidate.root
        ]
        if same_identity:
            raise duplicate_identity_error(
                candidate.project_uuid or "",
                [candidate.root, *(item.root for item in same_identity)],
            )
        if exact is not None:
            candidate = exact
    if not candidate.eligible or candidate.project_uuid is None:
        raise LaunchError(
            f"External target is not eligible ({candidate.status}): "
            f"{candidate.reason or candidate.root}.",
            code="EXTERNAL_WORK_TARGET_NOT_ELIGIBLE",
            details=candidate.to_dict(),
        )
    if candidate.project_uuid == origin_project_uuid:
        raise LaunchError(
            "External command target shares the origin project UUID.",
            code="EXTERNAL_WORK_TARGET_AMBIGUOUS",
            details=candidate.to_dict(),
        )
    verify_worktree_identities(candidate.root, candidate.project_uuid)
    return candidate


def resolve_external_command_target(
    workspace_root: Path, command_cwd: Path
) -> ExternalProjectCandidate | None:
    """Resolve an explicit managed-command cwd to its initialized project root.

    Effects:
    filesystem-read
    process-execution
    """
    origin_context = load_project_context(workspace_root)
    if origin_context.project_uuid is None:
        raise LaunchError(
            "External command routing requires a stable origin project UUID."
        )
    origin_root = origin_context.project_root
    raw_cwd = command_cwd.expanduser()
    if not raw_cwd.is_absolute():
        raw_cwd = Path.cwd() / raw_cwd
    resolved_cwd = Path(os.path.abspath(raw_cwd))
    candidate = resolve_external_project(resolved_cwd, origin_root=origin_root)
    if (
        candidate.status == "incompatible"
        and candidate.reason is not None
        and "does not follow symlinks" in candidate.reason
    ):
        raise LaunchError(
            candidate.reason,
            code="EXTERNAL_WORK_TARGET_NOT_ELIGIBLE",
            details=candidate.to_dict(),
        )
    origin_git_root = git_root(origin_root)
    try:
        resolved_cwd.relative_to(origin_root.resolve())
        inside_origin = True
    except ValueError:
        inside_origin = False
    if inside_origin and candidate.status == "not_git":
        return None
    if inside_origin and not resolved_cwd.exists():
        return None
    if inside_origin and candidate.root == origin_git_root:
        return None
    if origin_git_root is None:
        raise LaunchError("External command routing requires an origin Git repository.")
    if candidate.root == origin_root:
        return None
    try:
        discovery = discover_external_projects(
            origin_root, encountered_paths=(resolved_cwd,)
        )
    except (LaunchError, OSError, RuntimeError):
        discovery = None
    return _validate_exact_external_candidate(
        candidate, origin_context.project_uuid, discovery
    )


def ensure_external_target_not_excluded(
    workspace_root: Path, implementation_run_id: str, target_project_uuid: str
) -> None:
    """Reject new evidence for a target already excluded from this run.

    Effects:
    filesystem-read
    """
    origin_root = load_project_context(workspace_root).project_root
    manifest = find_external_work_run(origin_root, implementation_run_id)
    if manifest is None:
        return
    baseline = next(
        (
            target
            for target in manifest.targets
            if target.target_project_uuid == target_project_uuid
        ),
        None,
    )
    if baseline is not None and baseline.resolution is not None:
        raise LaunchError(
            "This target has a not-in-scope decision for the implementation run; "
            "new work or validation evidence cannot be added to that run.",
            code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
            details={
                "target_project_uuid": target_project_uuid,
                "resolution": baseline.resolution.to_dict(),
            },
        )


def touch_external_work(
    workspace_root: Path, task_ref: str, target_path: Path
) -> dict[str, object]:
    """Register an initialized target and its baseline before an agent write.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    task, run = _require_running_implementation_with_decision(
        workspace_root,
        task_ref,
        action="register external implementation work",
    )
    origin_context = load_project_context(workspace_root)
    if origin_context.project_uuid is None:
        raise LaunchError("External work touch requires a stable origin project UUID.")
    origin_root = origin_context.project_root
    resolved_target_path = target_path.expanduser()
    if not resolved_target_path.is_absolute():
        resolved_target_path = origin_root / resolved_target_path
    candidate = resolve_external_command_target(workspace_root, resolved_target_path)
    if candidate is None:
        raise LaunchError(
            "External work target resolves to the origin project itself.",
            code="EXTERNAL_WORK_TARGET_IS_ORIGIN",
        )
    target_project_uuid = candidate.project_uuid
    if target_project_uuid is None:
        raise LaunchError("External work target has no initialized project UUID.")
    manifest = find_external_work_run(origin_root, run.run_id) or _new_manifest(
        origin_context.project_uuid, task, run
    )
    baseline = next(
        (
            item
            for item in manifest.targets
            if item.target_project_uuid == target_project_uuid
        ),
        None,
    )
    if baseline is None:
        baseline = _target_baseline(candidate, origin_root, source="explicit")
    else:
        if baseline.resolution is not None:
            raise LaunchError(
                "Resolved external targets cannot be touched; use explicit "
                "stale resolution replacement.",
                code="EXTERNAL_WORK_RESOLUTION_STALE",
            )
        baseline = replace(baseline, source="explicit")
    manifest = _save_manifest_target(origin_root, manifest, baseline)
    record, created = _record_for_target(
        candidate.root,
        origin_context,
        task,
        run,
        target_project_uuid,
    )
    baseline = replace(baseline, external_work_id=record.external_work_id)
    _save_manifest_target(origin_root, manifest, baseline)
    return {
        "kind": "external_work_touch",
        "task_id": task.id,
        "run_id": run.run_id,
        "target_project_uuid": target_project_uuid,
        "target_project_name": candidate.project_name,
        "external_work_id": record.external_work_id,
        "created": created,
        "baseline_captured": True,
    }


def list_external_work_targets(
    workspace_root: Path, task_ref: str
) -> dict[str, object]:
    """List persisted external target baselines and direct eligibility read-only.

    Effects:
    filesystem-read
    process-execution
    """
    task = resolve_task_or_active(workspace_root, task_ref)
    run_id = task.latest_implementation_run
    manifest = find_external_work_run(workspace_root, run_id) if run_id else None
    targets: list[dict[str, object]] = []
    if manifest is not None:
        origin_root = load_project_context(workspace_root).project_root
        for baseline in manifest.targets:
            candidate = resolve_external_project(
                Path(baseline.target_locator), origin_root=origin_root
            )
            same_identity = candidate.project_uuid == baseline.target_project_uuid
            eligible = candidate.eligible and same_identity
            if not same_identity:
                eligibility_reason = "Target identity changed or unavailable."
            elif eligible:
                eligibility_reason = None
            else:
                eligibility_reason = candidate.reason or candidate.status
            targets.append(
                {
                    "target_project_uuid": baseline.target_project_uuid,
                    "project_name": baseline.project_name,
                    "source": baseline.source,
                    "finalization_state": baseline.finalization_state,
                    "finalization_error": baseline.finalization_error,
                    "eligible": eligible,
                    "eligibility_reason": eligibility_reason,
                    "resolution": (
                        baseline.resolution.to_dict()
                        if baseline.resolution is not None
                        else None
                    ),
                    "resolution_history": [
                        item.to_dict() for item in baseline.resolution_history
                    ],
                }
            )
    return {
        "kind": "external_work_targets",
        "task_id": task.id,
        "run_id": run_id,
        "targets": targets,
    }


def _verify_exact_target_identity(
    baseline: ExternalWorkTargetBaseline,
    target_project_uuid: str,
    origin_root: Path,
) -> ExternalProjectCandidate:
    """Verify the manifest locator, exact initialized root, and identity uniqueness.

    Effects:
    filesystem-read
    process-execution
    """
    locator = Path(baseline.target_locator)
    try:
        locator_path = resolve_locator_path(locator, base=origin_root)
    except LaunchError as exc:
        if exc.details.get("failure") == "path_missing":
            raise LaunchError(
                f"Exact manifest locator {baseline.target_locator} is "
                "unavailable; restore the expected checkout.",
                details={
                    "target_project_uuid": target_project_uuid,
                    "failure": "target_unavailable",
                },
                code="EXTERNAL_WORK_RESOLUTION_STALE",
            ) from exc
        raise LaunchError(
            "External target locator or one of its path components is a "
            "prohibited symlink; use the supported canonical root "
            f"configuration. {exc}",
            details={
                "target_project_uuid": target_project_uuid,
                "failure": "locator_symlink",
            },
            code="EXTERNAL_WORK_RESOLUTION_STALE",
        ) from exc
    candidate = resolve_external_project(locator, origin_root=origin_root)
    if (
        candidate.project_uuid is not None
        and candidate.project_uuid != target_project_uuid
    ):
        raise LaunchError(
            f"External target identity changed: expected project UUID "
            f"{target_project_uuid}, observed {candidate.project_uuid}. "
            "Restore the correct target identity.",
            details={
                "target_project_uuid": target_project_uuid,
                "observed_project_uuid": candidate.project_uuid,
                "failure": "identity_changed",
            },
            code="EXTERNAL_WORK_RESOLUTION_STALE",
        )
    if not candidate.eligible or candidate.project_uuid is None:
        raise LaunchError(
            "External target identity is unavailable or no longer eligible.",
            details={
                "target_project_uuid": target_project_uuid,
                "source": baseline.source,
                "status": candidate.status,
                "reason": candidate.reason,
            },
            code="EXTERNAL_WORK_RESOLUTION_STALE",
        )
    if locator_path != candidate.root:
        raise LaunchError(
            "External target locator is not the exact initialized root: "
            f"expected {locator_path.as_posix()}, observed "
            f"{candidate.root.as_posix()}.",
            details={
                "target_project_uuid": target_project_uuid,
                "failure": "locator_not_exact_root",
                "locator_path": locator_path.as_posix(),
                "observed_root": candidate.root.as_posix(),
            },
            code="EXTERNAL_WORK_TARGET_AMBIGUOUS",
        )
    discovery = discover_external_projects(origin_root, encountered_paths=(locator,))
    if discovery.truncated:
        raise identity_verification_incomplete_error(
            f"project discovery reached a configured limit after "
            f"{discovery.scanned_entries} entries"
        )
    same_uuid_roots = [
        discovered.root
        for discovered in discovery.candidates
        if discovered.project_uuid == target_project_uuid
        and discovered.root != candidate.root
    ]
    if same_uuid_roots:
        raise duplicate_identity_error(
            target_project_uuid, [candidate.root, *same_uuid_roots]
        )
    exact = next(
        (item for item in discovery.candidates if item.root == candidate.root), None
    )
    if exact is not None and not exact.eligible:
        raise LaunchError(
            f"External target root {candidate.root.as_posix()} is not an "
            f"eligible project in discovery ({exact.status}): "
            f"{exact.reason or 'identity is ambiguous'}.",
            details={
                "target_project_uuid": target_project_uuid,
                "source": baseline.source,
                "status": exact.status,
                "reason": exact.reason,
            },
            code="EXTERNAL_WORK_TARGET_AMBIGUOUS",
        )
    verify_worktree_identities(candidate.root, target_project_uuid)
    return candidate


def resolve_external_work_target(
    workspace_root: Path,
    task_ref: str,
    target_project_uuid: str,
    *,
    disposition: str,
    reason: str,
    replace_stale: bool = False,
) -> dict[str, object]:
    """Record an exact, snapshot-bound target disposition in the origin manifest.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    task, run = _require_running_implementation_with_decision(
        workspace_root,
        task_ref,
        action="resolve external implementation target",
    )
    if disposition != "not-in-scope":
        raise LaunchError(
            f"Unsupported external work resolution disposition: {disposition!r}.",
            code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
        )
    reason = reason.strip()
    if not reason or len(reason) > 2000:
        raise LaunchError(
            "External work resolution reason must contain 1 to 2000 characters.",
            code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
        )

    origin_context = load_project_context(workspace_root)
    if origin_context.project_uuid is None:
        raise LaunchError("External work origin project has no stable UUID.")
    origin_root = origin_context.project_root
    manifest = find_external_work_run(origin_root, run.run_id)
    if manifest is None:
        raise LaunchError(
            "No external target baseline exists for the active implementation run.",
            code="EXTERNAL_WORK_TARGET_NOT_FOUND",
        )
    if (
        manifest.origin_project_uuid != origin_context.project_uuid
        or manifest.origin_task_uuid != _origin_task_uuid(task)
        or manifest.implementation_run != run.run_id
        or manifest.cancellation_reason is not None
    ):
        raise LaunchError(
            "External work manifest does not match an active origin implementation.",
            code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
        )
    matches = [
        item
        for item in manifest.targets
        if item.target_project_uuid == target_project_uuid
    ]
    if len(matches) != 1:
        raise LaunchError(
            "Target UUID is not an exact target in the origin run manifest.",
            details={"target_project_uuid": target_project_uuid},
            code="EXTERNAL_WORK_TARGET_NOT_FOUND",
        )
    baseline = matches[0]
    if baseline.source != "discovered":
        raise LaunchError(
            "Explicitly touched targets cannot be excluded; finalize their evidence.",
            details={
                "target_project_uuid": target_project_uuid,
                "source": baseline.source,
                "allowed_action": "normal external work finalization",
            },
            code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
        )

    candidate = _verify_exact_target_identity(
        baseline, target_project_uuid, origin_root
    )

    identity = (
        manifest.origin_project_uuid,
        manifest.origin_task_uuid,
        run.run_id,
        target_project_uuid,
    )

    def require_no_record() -> None:
        if baseline.external_work_id is not None:
            raise LaunchError(
                "External target already has attributed work evidence; "
                "exclusion is unsafe.",
                details={"target_project_uuid": target_project_uuid},
                code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
            )
        record = find_external_work(candidate.root, identity)
        if record is not None:
            raise LaunchError(
                "External target already has a linked work record; "
                "exclusion is unsafe.",
                details={
                    "target_project_uuid": target_project_uuid,
                    "external_work_id": record.external_work_id,
                },
                code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
            )

    require_no_record()
    baseline_snapshot = WorkspaceContentSnapshot.from_dict(baseline.snapshot)
    baseline_fingerprint = workspace_snapshot_fingerprint(baseline_snapshot)
    current_snapshot = capture_workspace_content_snapshot(candidate.root)
    current_fingerprint = workspace_snapshot_fingerprint(current_snapshot)
    if current_fingerprint == baseline_fingerprint:
        raise LaunchError(
            "Target is unchanged from its baseline; normal reconciliation "
            "will acknowledge it.",
            details={"target_project_uuid": target_project_uuid},
            code="EXTERNAL_WORK_RESOLUTION_UNSAFE",
        )

    actor, _harness = resolve_effective_identity(workspace_root, cwd=workspace_root)
    existing = baseline.resolution
    if existing is not None:
        same_decision = (
            existing.target_project_uuid == target_project_uuid
            and existing.origin_project_uuid == manifest.origin_project_uuid
            and existing.origin_task_uuid == manifest.origin_task_uuid
            and existing.origin_task_id == task.id
            and existing.implementation_run == run.run_id
            and existing.baseline_fingerprint == baseline_fingerprint
            and existing.current_fingerprint == current_fingerprint
            and existing.reason == reason
            and existing.actor.identity_equals(actor)
        )
        if same_decision:
            return {
                "kind": "external_work_resolution",
                "task_id": task.id,
                "run_id": run.run_id,
                "target_project_uuid": target_project_uuid,
                "finalization_state": "not-in-scope",
                "resolution": existing.to_dict(),
                "changed": False,
            }
        if not replace_stale or existing.current_fingerprint == current_fingerprint:
            raise LaunchError(
                "Existing target resolution differs or is stale; preserve it and use "
                "--replace-stale only after reviewing a new target snapshot.",
                details={
                    "target_project_uuid": target_project_uuid,
                    "existing_resolution": existing.to_dict(),
                    "current_fingerprint": current_fingerprint,
                },
                code="EXTERNAL_WORK_RESOLUTION_STALE",
            )

    verified_candidate = resolve_external_project(
        Path(baseline.target_locator), origin_root=origin_root
    )
    verified_snapshot = capture_workspace_content_snapshot(candidate.root)
    if (
        not verified_candidate.eligible
        or verified_candidate.project_uuid != target_project_uuid
        or workspace_snapshot_fingerprint(verified_snapshot) != current_fingerprint
    ):
        raise LaunchError(
            "Target identity or content changed while resolution was being captured.",
            details={"target_project_uuid": target_project_uuid},
            code="EXTERNAL_WORK_RESOLUTION_STALE",
        )
    require_no_record()
    resolved = ExternalWorkTargetResolution(
        target_project_uuid=target_project_uuid,
        project_name=baseline.project_name,
        origin_project_uuid=manifest.origin_project_uuid,
        origin_task_uuid=manifest.origin_task_uuid,
        origin_task_id=task.id,
        implementation_run=run.run_id,
        baseline_fingerprint=baseline_fingerprint,
        current_fingerprint=current_fingerprint,
        actor=actor,
        resolved_at=utc_now_iso(),
        reason=reason,
    )
    updated_target = replace(
        baseline,
        finalization_state="not-in-scope",
        finalization_error=None,
        resolution=resolved,
        resolution_history=(
            (*baseline.resolution_history, existing)
            if existing is not None
            else baseline.resolution_history
        ),
    )
    updated_manifest = replace(
        manifest,
        updated_at=utc_now_iso(),
        targets=tuple(
            updated_target if item.target_project_uuid == target_project_uuid else item
            for item in manifest.targets
        ),
    )
    save_external_work_run(
        origin_root,
        updated_manifest,
        expected_manifest=manifest,
        compare_expected=True,
    )
    return {
        "kind": "external_work_resolution",
        "task_id": task.id,
        "run_id": run.run_id,
        "target_project_uuid": target_project_uuid,
        "finalization_state": "not-in-scope",
        "resolution": resolved.to_dict(),
        "changed": True,
    }


def prepare_external_validation_record(
    workspace_root: Path,
    task: TaskRecord,
    implementation_run: TaskRunRecord,
    command_cwd: Path,
) -> tuple[ExternalProjectCandidate, ExternalWorkRecord] | None:
    """Resolve an external validation cwd and ensure its local record exists.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    candidate = resolve_external_command_target(workspace_root, command_cwd)
    if candidate is None:
        return None
    if candidate.project_uuid is None:
        raise LaunchError("External validation target has no project UUID.")
    origin_context = load_project_context(workspace_root)
    ensure_external_target_not_excluded(
        workspace_root, implementation_run.run_id, candidate.project_uuid
    )
    record, _created = _record_for_target(
        candidate.root,
        origin_context,
        task,
        implementation_run,
        candidate.project_uuid,
    )
    if record.status != "open":
        raise LaunchError("External work record is not open for validation evidence.")
    manifest = find_external_work_run(
        origin_context.project_root, implementation_run.run_id
    )
    if manifest is not None:
        baseline = next(
            (
                item
                for item in manifest.targets
                if item.target_project_uuid == candidate.project_uuid
            ),
            None,
        )
        if (
            baseline is not None
            and baseline.external_work_id != record.external_work_id
        ):
            _save_manifest_target(
                origin_context.project_root,
                manifest,
                replace(baseline, external_work_id=record.external_work_id),
            )
    return candidate, record


def recover_pending_external_work_commands(
    workspace_root: Path, run: TaskRunRecord
) -> list[str]:
    """Mark target command intents with lost results as unknown, without replaying.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    """
    origin_root = load_project_context(workspace_root).project_root
    manifest = find_external_work_run(origin_root, run.run_id)
    if manifest is None:
        return []
    warnings: list[str] = []
    for baseline in manifest.targets:
        if baseline.external_work_id is None:
            continue
        try:
            candidate = resolve_external_command_target(
                workspace_root, origin_root / Path(baseline.target_locator)
            )
            if (
                candidate is None
                or candidate.project_uuid != baseline.target_project_uuid
            ):
                raise LaunchError("Target identity changed or is unavailable.")
            record = load_external_work(candidate.root, baseline.external_work_id)
            for command in record.commands:
                if command.status == "pending":
                    append_external_work_command(
                        candidate.root,
                        record.external_work_id,
                        replace(command, status="unknown"),
                    )
                    warnings.append(
                        f"External command {command.evidence_id} has unknown result; "
                        "rerun validation, not the command."
                    )
        except LaunchError as exc:
            warnings.append(
                f"External target {baseline.target_project_uuid} recovery failed: {exc}"
            )
    return warnings


def redact_external_work_output(
    origin_root: Path, target_root: Path, output: str
) -> str:
    """Apply both origin and target output redaction patterns.

    Effects:
    filesystem-read
    """
    from taskledger.services.agent_logging import (
        _apply_redactions,
        _load_agent_logging_config,
    )

    patterns = tuple(
        dict.fromkeys(
            (
                *_load_agent_logging_config(origin_root).redact_patterns,
                *_load_agent_logging_config(target_root).redact_patterns,
            )
        )
    )
    return _apply_redactions(output, patterns)[0]


def external_work_validation_issues(
    workspace_root: Path,
    task: TaskRecord,
    implementation_run: TaskRunRecord,
    validation_run: TaskRunRecord,
) -> list[dict[str, object]]:
    """Find changed external targets lacking current passing validation evidence.

    Effects:
    filesystem-read
    process-execution
    """
    origin_context = load_project_context(workspace_root)
    origin_root = origin_context.project_root
    manifest = find_external_work_run(origin_root, implementation_run.run_id)
    if manifest is None:
        return []
    issues: list[dict[str, object]] = []
    for baseline in manifest.targets:
        try:
            candidate = resolve_external_command_target(
                workspace_root, origin_root / Path(baseline.target_locator)
            )
            if (
                candidate is None
                or candidate.project_uuid != baseline.target_project_uuid
            ):
                issues.append(
                    {
                        "target_project_uuid": baseline.target_project_uuid,
                        "reason": "target_unavailable_or_identity_changed",
                    }
                )
                continue
            current = capture_workspace_content_snapshot(candidate.root)
            changes = _observed_changes(
                candidate.root, baseline, current, implementation_run.run_id
            )
            if baseline.resolution is not None:
                resolution_error = _resolution_finalization_error(
                    manifest,
                    baseline,
                    candidate,
                    current,
                    task,
                    implementation_run,
                    origin_context,
                )
                if resolution_error is not None:
                    issues.append(
                        {
                            "target_project_uuid": baseline.target_project_uuid,
                            "reason": "not_in_scope_resolution_stale",
                            "message": resolution_error,
                        }
                    )
                continue
            if baseline.source != "explicit" or baseline.external_work_id is None:
                if changes:
                    issues.append(
                        {
                            "target_project_uuid": baseline.target_project_uuid,
                            "reason": "changed_target_has_no_explicit_record",
                        }
                    )
                continue
            record = load_external_work(candidate.root, baseline.external_work_id)
            unknown_commands = any(
                command.status in {"pending", "unknown"} for command in record.commands
            )
            if not changes and not unknown_commands:
                continue
            attempts = [
                item
                for item in record.validations
                if item.origin_validation_run == validation_run.run_id
            ]
            if not attempts:
                issues.append(
                    {
                        "target_project_uuid": baseline.target_project_uuid,
                        "external_work_id": record.external_work_id,
                        "reason": "missing_validation_attempt",
                    }
                )
                continue
            latest = max(attempts, key=lambda item: (item.timestamp, item.evidence_id))
            if latest.result != "passed":
                issues.append(
                    {
                        "target_project_uuid": baseline.target_project_uuid,
                        "external_work_id": record.external_work_id,
                        "reason": "latest_validation_attempt_not_passed",
                        "result": latest.result,
                        "evidence_id": latest.evidence_id,
                    }
                )
                continue
            if latest.snapshot_fingerprint != workspace_snapshot_fingerprint(current):
                issues.append(
                    {
                        "target_project_uuid": baseline.target_project_uuid,
                        "external_work_id": record.external_work_id,
                        "reason": "target_snapshot_stale",
                        "evidence_id": latest.evidence_id,
                    }
                )
        except LaunchError as exc:
            issues.append(
                {
                    "target_project_uuid": baseline.target_project_uuid,
                    "reason": "target_validation_check_failed",
                    "message": str(exc),
                }
            )
    return issues


def finish_external_work_records(
    workspace_root: Path,
    implementation_run: TaskRunRecord,
    *,
    status: ExternalWorkStatus,
    summary: str,
) -> list[str]:
    """Finalize target-local records without changing the origin lifecycle.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    if status == "open":
        raise LaunchError(
            "External work finalization requires a terminal record status."
        )
    origin_root = load_project_context(workspace_root).project_root
    manifest = find_external_work_run(origin_root, implementation_run.run_id)
    if manifest is None:
        return []
    warnings: list[str] = []
    for baseline in manifest.targets:
        if baseline.external_work_id is None:
            continue
        try:
            if status == "completed" and not external_work_target_is_finalized(
                baseline
            ):
                raise LaunchError(
                    "Target implementation finalization is not acknowledged."
                )
            candidate = resolve_external_command_target(
                workspace_root, origin_root / Path(baseline.target_locator)
            )
            if (
                candidate is None
                or candidate.project_uuid != baseline.target_project_uuid
            ):
                raise LaunchError("Target identity changed or target is unavailable.")
            record = load_external_work(candidate.root, baseline.external_work_id)
            if record.status == status:
                continue
            if record.status != "open":
                raise LaunchError(
                    f"External work record is already finalized as {record.status}."
                )
            save_external_work(
                candidate.root,
                replace(
                    record,
                    status=status,
                    updated_at=utc_now_iso(),
                    finished_at=utc_now_iso(),
                    summary=summary.strip(),
                ),
            )
        except LaunchError as exc:
            if status == "completed":
                raise LaunchError(
                    f"External target {baseline.target_project_uuid} "
                    f"could not be finalized: {exc}",
                    code="EXTERNAL_WORK_FINALIZATION_PENDING",
                    details={"target_project_uuid": baseline.target_project_uuid},
                ) from exc
            warnings.append(
                f"External target {baseline.target_project_uuid} "
                f"could not be marked incomplete: {exc}"
            )
    return warnings


def cancel_external_work_run(
    workspace_root: Path,
    task: TaskRecord,
    active_run: TaskRunRecord,
    reason: str,
) -> list[str]:
    """Journal cancellation and preserve reachable target evidence as incomplete.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    if active_run.run_type == "implementation":
        implementation_run = active_run
    elif task.latest_implementation_run is not None:
        from taskledger.storage.task_store import resolve_run

        implementation_run = resolve_run(
            workspace_root, task.id, task.latest_implementation_run
        )
    else:
        return []
    origin_root = load_project_context(workspace_root).project_root
    manifest = find_external_work_run(origin_root, implementation_run.run_id)
    if manifest is None:
        return []
    manifest = save_external_work_run(
        origin_root,
        replace(
            manifest,
            updated_at=utc_now_iso(),
            cancellation_reason=reason.strip() or "cancelled",
            cancelled_at=utc_now_iso(),
        ),
    )
    warnings = reconcile_external_work_run(workspace_root, task, implementation_run)
    warnings.extend(
        finish_external_work_records(
            workspace_root,
            implementation_run,
            status="incomplete",
            summary=f"Cancelled: {reason.strip() or 'cancelled'}",
        )
    )
    return warnings


def _finalize_target(
    target_root: Path,
    target: ExternalWorkTargetBaseline,
    task: TaskRecord,
    run: TaskRunRecord,
    origin_context: TaskledgerProjectContext,
) -> tuple[ExternalWorkTargetBaseline, bool]:
    current = capture_workspace_content_snapshot(target_root)
    if origin_context.project_uuid is None:
        raise LaunchError("External work origin project has no stable UUID.")
    origin_uuid = origin_context.project_uuid
    task_uuid = _origin_task_uuid(task)
    changes = _observed_changes(target_root, target, current, run.run_id)
    identity = (
        origin_uuid,
        task_uuid,
        run.run_id,
        target.target_project_uuid,
    )
    record = find_external_work(target_root, identity)
    if record is not None and any(
        command.status == "pending" for command in record.commands
    ):
        raise LaunchError(
            "External command intent remains pending; recover before finish."
        )
    if not changes:
        if (
            record is not None
            and not record.changes
            and not record.commands
            and not record.validations
        ):
            return replace(target, external_work_id=None), False
        return target, False
    if target.source != "explicit":
        return target, True
    if record is None:
        record, _created = _record_for_target(
            target_root,
            origin_context,
            task,
            run,
            target.target_project_uuid,
        )
    baseline_summary = _snapshot_summary(
        WorkspaceContentSnapshot.from_dict(target.snapshot)
    )
    if record.baseline_ref is None:
        baseline_artifact = write_external_work_artifact(
            target_root,
            record.external_work_id,
            f"baseline-{run.run_id}",
            baseline_summary,
        )
        baseline_ref = baseline_artifact.ref
    else:
        baseline_ref = record.baseline_ref
    final_summary = _snapshot_summary(current)
    fingerprint = hashlib.sha256(final_summary.encode()).hexdigest()[:16]
    final_artifact = write_external_work_artifact(
        target_root,
        record.external_work_id,
        f"final-{fingerprint}",
        final_summary,
    )
    merged = {item.evidence_id: item for item in record.changes}
    merged.update({item.evidence_id: item for item in changes})
    updated = replace(
        record,
        updated_at=utc_now_iso(),
        summary=f"Observed {len(merged)} changed target paths.",
        changes=tuple(sorted(merged.values(), key=lambda item: item.evidence_id)),
        baseline_ref=baseline_ref,
        final_snapshot_ref=final_artifact.ref,
    )
    save_external_work(target_root, updated)
    return replace(target, external_work_id=record.external_work_id), False


def _save_target_finalization_state(
    origin_root: Path,
    manifest: ExternalWorkRunManifest,
    project_uuid: str,
    *,
    state: ExternalWorkFinalizationState,
    error: str | None,
    expected_manifest: ExternalWorkRunManifest | None = None,
) -> ExternalWorkRunManifest:
    targets = tuple(
        replace(
            target,
            finalization_state=state,
            finalization_error=error,
        )
        if target.target_project_uuid == project_uuid
        else target
        for target in manifest.targets
    )
    return save_external_work_run(
        origin_root,
        replace(manifest, updated_at=utc_now_iso(), targets=targets),
        expected_manifest=expected_manifest or manifest,
        compare_expected=True,
    )


def _resolution_finalization_error(
    manifest: ExternalWorkRunManifest,
    baseline: ExternalWorkTargetBaseline,
    candidate: ExternalProjectCandidate,
    current: WorkspaceContentSnapshot,
    task: TaskRecord,
    run: TaskRunRecord,
    origin_context: TaskledgerProjectContext,
) -> str | None:
    resolution = baseline.resolution
    if resolution is None:
        return "resolution evidence is missing"
    if baseline.source != "discovered" or baseline.external_work_id is not None:
        return "target has explicit attribution or linked ExternalWork evidence"
    if (
        origin_context.project_uuid != resolution.origin_project_uuid
        or _origin_task_uuid(task) != resolution.origin_task_uuid
        or task.id != resolution.origin_task_id
        or run.run_id != resolution.implementation_run
        or manifest.implementation_run != resolution.implementation_run
        or candidate.project_uuid != resolution.target_project_uuid
    ):
        return "resolution identity no longer matches this run and target"
    baseline_snapshot = WorkspaceContentSnapshot.from_dict(baseline.snapshot)
    if (
        workspace_snapshot_fingerprint(baseline_snapshot)
        != resolution.baseline_fingerprint
    ):
        return "resolution baseline fingerprint does not match the manifest"
    if workspace_snapshot_fingerprint(current) != resolution.current_fingerprint:
        return "target changed after resolution; inspect and use --replace-stale"
    identity = (
        resolution.origin_project_uuid,
        resolution.origin_task_uuid,
        resolution.implementation_run,
        resolution.target_project_uuid,
    )
    if find_external_work(candidate.root, identity) is not None:
        return "target gained local ExternalWork evidence after resolution"
    return None


def _reconcile_manifest_target(
    origin_root: Path,
    manifest: ExternalWorkRunManifest,
    baseline: ExternalWorkTargetBaseline,
    task: TaskRecord,
    run: TaskRunRecord,
    origin_context: TaskledgerProjectContext,
    discovery: ExternalProjectDiscovery,
) -> tuple[ExternalWorkRunManifest, str | None]:
    project_uuid = baseline.target_project_uuid
    candidate: ExternalProjectCandidate | None = None
    journal_manifest = manifest
    try:
        candidate = resolve_external_project(
            Path(baseline.target_locator), origin_root=origin_root
        )
        candidate = _validate_exact_external_candidate(
            candidate, origin_context.project_uuid or "", discovery
        )
        if candidate.project_uuid != project_uuid:
            raise LaunchError(
                "target identity changed or target is unavailable",
                code="EXTERNAL_WORK_TARGET_NOT_ELIGIBLE",
            )
        if baseline.resolution is not None:
            current = capture_workspace_content_snapshot(candidate.root)
            error = _resolution_finalization_error(
                manifest,
                baseline,
                candidate,
                current,
                task,
                run,
                origin_context,
            )
            manifest = _save_target_finalization_state(
                origin_root,
                manifest,
                project_uuid,
                state="not-in-scope",
                error=error,
            )
            warning = (
                f"External target {candidate.root} resolution is stale: {error}."
                if error is not None
                else None
            )
            return manifest, warning
        original_manifest = manifest
        updated, unresolved = _finalize_target(
            candidate.root, baseline, task, run, origin_context
        )
        manifest = replace(
            manifest,
            targets=tuple(
                updated if item.target_project_uuid == project_uuid else item
                for item in manifest.targets
            ),
        )
        error = "changes lack explicit touch attribution" if unresolved else None
        manifest = _save_target_finalization_state(
            origin_root,
            manifest,
            project_uuid,
            state="pending" if unresolved else "acknowledged",
            error=error,
            expected_manifest=original_manifest,
        )
        journal_manifest = manifest
        if origin_context.project_uuid is None:
            raise LaunchError("External work origin project has no stable UUID.")
        if not unresolved and updated.external_work_id is None:
            identity = (
                origin_context.project_uuid,
                _origin_task_uuid(task),
                run.run_id,
                project_uuid,
            )
            empty_record = find_external_work(candidate.root, identity)
            if empty_record is not None:
                delete_empty_external_work(
                    candidate.root, empty_record.external_work_id
                )
        warning = (
            f"External target {candidate.root} changed without explicit "
            "touch attribution; changes were not recorded."
            if unresolved
            else None
        )
        return manifest, warning
    except LaunchError as exc:
        try:
            manifest = _save_target_finalization_state(
                origin_root,
                manifest,
                project_uuid,
                state="not-in-scope" if baseline.resolution is not None else "pending",
                error=str(exc),
                expected_manifest=journal_manifest,
            )
        except LaunchError as journal_error:
            raise LaunchError(
                f"External target {project_uuid} reconciliation failed and its "
                f"origin journal could not be updated: {journal_error}",
                code="EXTERNAL_WORK_FINALIZATION_PENDING",
                details={"target_project_uuid": project_uuid},
            ) from exc
        target_label = (
            candidate.root if candidate is not None else baseline.target_locator
        )
        return (
            manifest,
            f"External target {target_label} reconciliation failed: {exc}",
        )


def reconcile_external_work_run(
    workspace_root: Path, task: TaskRecord, run: TaskRunRecord
) -> list[str]:
    """Reconcile attributed target Git changes at implementation finish.

    Effects:
    filesystem-read
    filesystem-write
    process-execution
    system-time
    """
    origin_context = load_project_context(workspace_root)
    origin_root = origin_context.project_root
    manifest = find_external_work_run(origin_root, run.run_id)
    if git_root(origin_root) is None:
        return (
            []
            if manifest is None
            else ["External work finish scan requires the origin Git repository."]
        )
    warnings: list[str] = []
    if manifest is not None:
        warnings.extend(recover_pending_external_work_commands(workspace_root, run))
    encountered = tuple(
        Path(target.target_locator) for target in (manifest.targets if manifest else ())
    )
    try:
        discovery = discover_external_projects(
            origin_root,
            encountered_paths=encountered,
        )
    except (LaunchError, OSError, RuntimeError) as exc:
        warnings.append(
            "External finish discovery failed; reconciling known targets directly: "
            f"{exc}"
        )
        discovery = ExternalProjectDiscovery(
            candidates=(), truncated=True, scanned_entries=0, warnings=(str(exc),)
        )
    if discovery.truncated:
        warnings.append(
            "External finish discovery was truncated; "
            "known targets were checked directly."
        )
    baselines = {
        target.target_project_uuid: target
        for target in (manifest.targets if manifest else ())
    }
    if manifest is not None:
        for baseline in manifest.targets:
            manifest, target_warning = _reconcile_manifest_target(
                origin_root,
                manifest,
                baseline,
                task,
                run,
                origin_context,
                discovery,
            )
            if target_warning is not None:
                warnings.append(target_warning)
    for candidate in discovery.candidates:
        if candidate.root == origin_root:
            continue
        if candidate.project_uuid is not None and candidate.project_uuid in baselines:
            continue
        status = run_git(
            candidate.root,
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            check=False,
        )
        if status.returncode == 0 and status.stdout.strip():
            warnings.append(
                f"External target {candidate.root} has changes but no "
                "implementation baseline; "
                f"attribution is unresolved ({candidate.status})."
            )
    return warnings
