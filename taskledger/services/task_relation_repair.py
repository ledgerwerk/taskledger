"""Repair task relation UUIDs using reviewed, content-bound plans."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.errors import LaunchError

if TYPE_CHECKING:
    from taskledger.domain.models import TaskRecord
    from taskledger.storage.task_identity import TaskIdentity
    from taskledger.storage.task_store import TaskledgerStoragePaths


def _load_relation_repair_source(
    paths: TaskledgerStoragePaths,
    *,
    task_uuid: str,
    field: str,
    requirement_id: str | None,
) -> tuple[
    TaskRecord, Path, dict[str, object], str, bytes, str | None, str, str | None
]:
    from taskledger.domain.models import DependencyRequirement
    from taskledger.storage.frontmatter import read_markdown_front_matter
    from taskledger.storage.task_store import load_task_bundle_by_uuid

    source_task = load_task_bundle_by_uuid(paths, task_uuid)
    if requirement_id is None:
        source_path = paths.tasks_dir / task_uuid / "task.md"
    else:
        source_path = (
            paths.tasks_dir / task_uuid / "requirements" / f"{requirement_id}.md"
        )
    bundle_dir = paths.tasks_dir / task_uuid
    if (
        bundle_dir.is_symlink()
        or source_path.parent.is_symlink()
        or source_path.is_symlink()
    ):
        raise LaunchError(f"Relation repair refuses symlink source: {source_path}")
    if not source_path.is_file():
        raise LaunchError(f"Relation source record not found: {source_path}")
    source_bytes = source_path.read_bytes()
    metadata, body = read_markdown_front_matter(source_path)
    if source_path.read_bytes() != source_bytes:
        raise LaunchError(
            f"Relation source changed while reading: {source_path}.",
            code="TASKLEDGER_RELATION_SOURCE_CHANGED",
            details={"source": str(source_path), "field": field},
        )
    current_uuid = metadata.get(field)
    if current_uuid is not None and not isinstance(current_uuid, str):
        raise LaunchError(
            f"Relation field {field} in {source_path} must be a UUID string."
        )
    target_uuid = current_uuid
    if requirement_id is None:
        if field != "parent_task_uuid":
            raise LaunchError("Task records support only parent_task_uuid repair.")
        target_id = metadata.get("parent_task_id", "")
        if not isinstance(target_id, str) or (not target_id and current_uuid is None):
            raise LaunchError(
                f"No parent task alias is available in {source_path} to repair."
            )
    else:
        requirement = DependencyRequirement.from_dict(metadata)
        if requirement.id is not None and requirement.id != requirement_id:
            raise LaunchError(
                f"Requirement ID in {source_path} does not match {requirement_id!r}."
            )
        if field == "required_task_uuid":
            target_id = requirement.required_task_id or requirement.task_id
        else:
            target_id = requirement.parent_task_id or source_task.id
            if requirement.parent_task_id is None and target_uuid is None:
                target_uuid = task_uuid
    return (
        source_task,
        source_path,
        metadata,
        body,
        source_bytes,
        current_uuid,
        target_id,
        target_uuid,
    )


def _resolve_relation_repair_target(
    paths: TaskledgerStoragePaths,
    *,
    source_path: Path,
    field: str,
    target_id: str,
    target_uuid: str | None,
) -> TaskIdentity:
    from taskledger.storage.task_identity import (
        invalidate_task_identity_inventory,
        task_identity_for_stored_ref,
    )

    invalidate_task_identity_inventory()

    try:
        identity = task_identity_for_stored_ref(
            paths, task_id=target_id, task_uuid=target_uuid
        )
    except LaunchError as exc:
        raise LaunchError(
            f"Cannot safely resolve {field} in {source_path}: {exc}",
            code="TASKLEDGER_RELATION_RESOLUTION_FAILED",
            details={
                "source": str(source_path),
                "field": field,
                "task_id": target_id,
                "task_uuid": target_uuid,
                "cause_code": exc.code,
                "cause": str(exc),
            },
        ) from exc
    if identity.state != "live" or not (identity.path / "task.md").is_file():
        raise LaunchError(
            f"Relation {field} in {source_path} targets non-live task {target_id!r}.",
            code="TASKLEDGER_RELATION_RESOLUTION_FAILED",
            details={
                "source": str(source_path),
                "field": field,
                "task_id": target_id,
                "task_uuid": str(identity.task_uuid),
                "target_state": identity.state,
            },
        )
    return identity


def _task_relation_repair_plan(
    paths: TaskledgerStoragePaths,
    *,
    source_task: TaskRecord,
    source_path: Path,
    source_bytes: bytes,
    field: str,
    requirement_id: str | None,
    current_uuid: str | None,
    target_id: str,
    identity: TaskIdentity,
) -> dict[str, object]:
    plan: dict[str, object] = {
        "task_id": source_task.id,
        "task_uuid": source_task.task_uuid,
        "source_path": str(source_path),
        "source_relative_path": source_path.relative_to(paths.ledger_dir).as_posix(),
        "source_fingerprint": hashlib.sha256(source_bytes).hexdigest(),
        "field": field,
        "current_relation_uuid": current_uuid,
        "requirement_id": requirement_id,
        "target_reference": target_id,
        "target_task_id": identity.task_id,
        "target_task_uuid": str(identity.task_uuid),
        "target_source_fingerprint": hashlib.sha256(
            (identity.path / "task.md").read_bytes()
        ).hexdigest(),
        "target_source_kind": identity.source_kind,
        "target_identity_path": str(identity.path),
        "target_legacy_task_id": identity.legacy_task_id,
    }
    plan["plan_id"] = hashlib.sha256(
        json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return plan


def _apply_task_relation_repair(
    workspace_root: Path,
    paths: TaskledgerStoragePaths,
    *,
    source_task: TaskRecord,
    source_path: Path,
    metadata: dict[str, object],
    body: str,
    source_bytes: bytes,
    field: str,
    identity: TaskIdentity,
    plan: dict[str, object],
    reason: str,
) -> dict[str, object]:
    from taskledger.domain.models import TaskEvent
    from taskledger.services.task_events import default_actor, default_harness
    from taskledger.storage.atomic import atomic_write_text
    from taskledger.storage.events import append_event, next_event_id
    from taskledger.storage.frontmatter import (
        read_markdown_front_matter,
        write_markdown_front_matter,
    )
    from taskledger.timeutils import utc_now_iso

    updated_metadata = dict(metadata)
    if field == "required_task_uuid":
        updated_metadata["task_id"] = identity.task_id
        updated_metadata["required_task_id"] = identity.task_id
    else:
        updated_metadata["parent_task_id"] = identity.task_id
    updated_metadata[field] = str(identity.task_uuid)
    expected_fields = [field]
    if field == "required_task_uuid":
        expected_fields.extend(("task_id", "required_task_id"))
    else:
        expected_fields.append("parent_task_id")

    wrote_source = False
    written_bytes: bytes | None = None
    audit_event_id: str | None = None
    try:
        target_fingerprint = plan.get("target_source_fingerprint")
        target_path = identity.path / "task.md"
        if (
            not isinstance(target_fingerprint, str)
            or hashlib.sha256(target_path.read_bytes()).hexdigest()
            != target_fingerprint
        ):
            raise LaunchError(
                f"Relation target changed after planning: {target_path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={"source": str(source_path), "field": field},
            )
        if source_path.read_bytes() != source_bytes:
            raise LaunchError(
                f"Relation source changed after planning: {source_path}.",
                code="TASKLEDGER_RELATION_SOURCE_CHANGED",
                details={"source": str(source_path), "field": field},
            )
        write_markdown_front_matter(source_path, updated_metadata, body)
        wrote_source = True
        written_bytes = source_path.read_bytes()
        verified_metadata, _ = read_markdown_front_matter(source_path)
        if any(
            verified_metadata.get(key) != updated_metadata.get(key)
            for key in expected_fields
        ):
            raise LaunchError(
                f"Relation repair postcondition failed for {source_path}.",
                code="TASKLEDGER_RELATION_BACKFILL_FAILED",
                details={"source": str(source_path), "field": field},
            )
        timestamp = utc_now_iso()
        audit_event_id = next_event_id(paths.events_dir, timestamp)
        append_event(
            paths.events_dir,
            TaskEvent(
                ts=timestamp,
                event="repair.task_relation_uuid_backfilled",
                task_id=source_task.id,
                task_uuid=str(source_task.task_uuid),
                actor=default_actor(),
                harness=default_harness(),
                event_id=audit_event_id,
                data={
                    **plan,
                    "reason": reason.strip(),
                    "actor_action": "explicit_apply",
                },
            ),
        )
    except Exception as exc:
        rollback_error: str | None = None
        try:
            if wrote_source:
                current_bytes = (
                    source_path.read_bytes() if source_path.exists() else None
                )
                if current_bytes == written_bytes:
                    atomic_write_text(source_path, source_bytes.decode("utf-8"))
                elif current_bytes != source_bytes:
                    rollback_error = (
                        "source changed after relation write; "
                        "preserving the newer content"
                    )
        except (OSError, UnicodeDecodeError, LaunchError) as rollback_exc:
            rollback_error = str(rollback_exc)
        message = str(exc)
        if rollback_error is not None:
            message += f"; rollback failed: {rollback_error}"
        raise LaunchError(
            f"Relation repair failed: {message}",
            code="TASKLEDGER_RELATION_REPAIR_FAILED",
            details={"source": str(source_path), "field": field},
        ) from exc

    return {
        "kind": "task_relation_repair",
        "status": "applied",
        "dry_run": False,
        "changed": True,
        **plan,
        "reason": reason.strip(),
        "audit_event_id": audit_event_id,
    }


def repair_task_relation(
    workspace_root: Path,
    *,
    task_uuid: str,
    field: str,
    requirement_id: str | None = None,
    apply: bool = False,
    plan_id: str | None = None,
    reason: str = "",
) -> dict[str, object]:
    """Backfill one task-relation UUID using a reviewed, content-bound plan."""
    from taskledger.ids import parse_uuid7
    from taskledger.storage.task_store import resolve_taskledger_paths

    if apply and not reason.strip():
        raise LaunchError("Relation repair requires --reason when using --apply.")
    if apply and not plan_id:
        raise LaunchError("Relation repair requires the reviewed dry-run --plan-id.")
    if not apply and plan_id is not None:
        raise LaunchError("--plan-id is only valid when applying a relation repair.")
    try:
        canonical_uuid = str(parse_uuid7(task_uuid.strip().lower()))
    except ValueError as exc:
        raise LaunchError(f"Invalid source task UUIDv7: {task_uuid!r}.") from exc
    if field not in {"parent_task_uuid", "required_task_uuid"}:
        raise LaunchError(
            "Relation field must be parent_task_uuid or required_task_uuid.",
            code="USAGE_ERROR",
            exit_code=2,
        )
    if requirement_id is None and field != "parent_task_uuid":
        raise LaunchError("required_task_uuid repair requires --requirement-id.")
    if requirement_id is not None and (
        Path(requirement_id).name != requirement_id
        or not requirement_id.startswith("req-")
    ):
        raise LaunchError("Invalid requirement ID for relation repair.")

    paths = resolve_taskledger_paths(workspace_root)
    (
        source_task,
        source_path,
        metadata,
        body,
        source_bytes,
        current_uuid,
        target_id,
        target_uuid,
    ) = _load_relation_repair_source(
        paths,
        task_uuid=canonical_uuid,
        field=field,
        requirement_id=requirement_id,
    )
    if not target_id and target_uuid is None:
        raise LaunchError(
            f"No task reference is available for {field} in {source_path}.",
            code="TASKLEDGER_RELATION_RESOLUTION_FAILED",
            details={"source": str(source_path), "field": field},
        )
    identity = _resolve_relation_repair_target(
        paths,
        source_path=source_path,
        field=field,
        target_id=target_id,
        target_uuid=target_uuid,
    )
    plan = _task_relation_repair_plan(
        paths,
        source_task=source_task,
        source_path=source_path,
        source_bytes=source_bytes,
        field=field,
        requirement_id=requirement_id,
        current_uuid=current_uuid,
        target_id=target_id,
        identity=identity,
    )
    if current_uuid is not None:
        return {
            "kind": "task_relation_repair",
            "status": "already_present",
            "dry_run": not apply,
            "changed": False,
            **plan,
        }
    if not apply:
        return {
            "kind": "task_relation_repair",
            "status": "dry_run",
            "dry_run": True,
            "changed": False,
            **plan,
            "next_command": (
                "taskledger repair relation --task-uuid "
                f"{canonical_uuid} --field {field}"
                + (f" --requirement-id {requirement_id}" if requirement_id else "")
                + f' --apply --plan-id {plan["plan_id"]} --reason "..."'
            ),
        }
    if plan_id != plan["plan_id"]:
        raise LaunchError(
            "Relation repair source or mapping changed since dry-run; "
            "inspect a fresh plan.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            details={"expected_plan_id": plan_id, "current_plan_id": plan["plan_id"]},
        )
    return _apply_task_relation_repair(
        workspace_root,
        paths,
        source_task=source_task,
        source_path=source_path,
        metadata=metadata,
        body=body,
        source_bytes=source_bytes,
        field=field,
        identity=identity,
        plan=plan,
        reason=reason,
    )
