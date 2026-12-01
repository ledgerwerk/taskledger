"""Recoverable layout-5 to layout-6 UUIDv7 task-directory migration."""

from __future__ import annotations

import base64
import importlib
import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from filelock import FileLock

from taskledger.domain.models import DependencyRequirement, TaskRecord
from taskledger.errors import LaunchError
from taskledger.ids import parse_uuid7
from taskledger.storage.atomic import atomic_write_text
from taskledger.storage.frontmatter import (
    read_markdown_front_matter,
    write_markdown_front_matter,
)
from taskledger.storage.paths import TaskledgerStoragePaths
from taskledger.storage.task_directory_journal import (
    _JOURNAL_NAME,
    _RELATION_BACKFILL_FIELD_ORDER,
    _is_uuid_directory_name,
    _journal_list,
    _parse_legacy_id,
    _read_journal,
    _write_journal,
)
from taskledger.storage.task_identity import (
    LEGACY_GAP_CREATED_AT,
    LEGACY_GAP_REASON,
    TaskIdentity,
    deterministic_legacy_task_uuid,
    invalidate_task_identity_inventory,
    missing_legacy_task_ids,
    scan_task_identity_inventory,
    task_identity_for_stored_ref,
)

_LOCK_NAME = ".task-directory-uuidv7-migration.lock"


def migrate_v5_task_directories_to_uuidv7(workspace_root: Path) -> None:
    """Migrate every canonical ledger before the global layout can advance."""
    from taskledger.storage.meta import read_storage_meta
    from taskledger.storage.paths import probe_taskledger_project
    from taskledger.storage.project_context import load_project_context
    from taskledger.storage.task_layout import (
        discover_canonical_ledger_refs,
        inspect_ledger_task_directory_layout,
    )
    from taskledger.storage.task_store import taskledger_paths_for_ledger_ref

    probe = probe_taskledger_project(workspace_root)
    if probe.source == "legacy":
        from taskledger.migrations.legacy_project_context import (
            legacy_taskledger_paths,
            load_legacy_project_context,
        )

        legacy_context = load_legacy_project_context(workspace_root)
        _migrate_v5_task_directories_for_paths(legacy_taskledger_paths(legacy_context))
        return
    context = load_project_context(workspace_root, require_initialized=False)

    ledger_refs = discover_canonical_ledger_refs(context)
    project_lock = (
        context.paths.data_root / "migrations" / ".task-directory-uuidv7-project.lock"
    )
    project_lock.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(project_lock)):
        meta = read_storage_meta(context.project_root)
        declared_version = meta.storage_layout_version if meta is not None else None
        ledger_paths = {
            ledger_ref: taskledger_paths_for_ledger_ref(context, ledger_ref)
            for ledger_ref in ledger_refs
        }
        inspections = {
            ledger_ref: inspect_ledger_task_directory_layout(
                paths, declared_version=declared_version
            )
            for ledger_ref, paths in ledger_paths.items()
        }
        blocked = {
            ledger_ref: inspection.to_dict()
            for ledger_ref, inspection in inspections.items()
            if not inspection.repairable
        }
        if blocked:
            reasons = []
            for ledger_ref, inspection in inspections.items():
                if inspection.repairable:
                    continue
                if inspection.kind == "mixed":
                    reasons.append(
                        f"{ledger_ref}: Mixed numeric and UUID task directories "
                        "without a recoverable migration journal."
                    )
                else:
                    reasons.append(
                        f"{ledger_ref}: " + "; ".join(inspection.invalid_entries)
                    )
            raise LaunchError(
                "Canonical task-directory migration found unsafe ledger layouts. "
                + " ".join(reasons),
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                details={"ledgers": blocked},
            )

        _assert_no_unmerged_git_paths(context.project_root)
        for ledger_ref, paths in ledger_paths.items():
            inspection = inspections[ledger_ref]
            _assert_no_active_locks(paths)
            journal = _read_journal(paths.ledger_dir / _JOURNAL_NAME)
            if (
                journal is not None
                and journal.get("mode") == "mixed_reconciliation"
                and journal.get("status") != "rolled_back"
            ):
                raise LaunchError(
                    f"Ledger {ledger_ref} has an active mixed-recovery journal; "
                    "use `taskledger migrate recover` to resume or roll it back.",
                    code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                    details={
                        "ledger_ref": ledger_ref,
                        "plan_id": journal.get("plan_id"),
                        "journal_status": journal.get("status"),
                        "available_actions": (
                            ["resume", "rollback"]
                            if journal.get("status") == "prepared"
                            else ["rollback"]
                        ),
                    },
                )
            if journal is None or journal.get("status") == "rolled_back":
                if inspection.kind != "mixed":
                    _build_rename_plan(paths)
            elif journal.get("status") == "complete":
                _validate_completed_migration(paths, journal)

        for ledger_ref, paths in ledger_paths.items():
            inspection = inspections[ledger_ref]
            if inspection.kind == "mixed" and inspection.recovery_plan is not None:
                plan = inspection.recovery_plan
                if not isinstance(plan, dict):
                    raise LaunchError(
                        f"Ledger {ledger_ref} has no proven mixed-recovery plan.",
                        code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                        details={"ledger": inspection.to_dict()},
                    )
                plan_id = plan.get("plan_id")
                if plan.get("recovery_mode") == "completed_receipt_reallocation":
                    raise LaunchError(
                        "Completed-receipt identity reallocation requires explicit "
                        "reviewed recovery; migrate apply will not approve "
                        "it automatically.",
                        code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                        details={
                            "ledger_ref": ledger_ref,
                            "plan_id": plan.get("plan_id"),
                            "recovery_mode": plan.get("recovery_mode"),
                        },
                        remediation=[
                            (
                                "Run `taskledger migrate plan` and review "
                                "the reallocation action."
                            ),
                            (
                                "Run `taskledger migrate recover --action apply` with "
                                "the exact plan ID and a reason."
                            ),
                        ],
                    )
                if not isinstance(plan_id, str):
                    raise LaunchError(
                        f"Ledger {ledger_ref} has no proven mixed-recovery plan.",
                        code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                        details={"ledger": inspection.to_dict()},
                    )
                from taskledger.storage.mixed_layout_journal import (
                    apply_mixed_layout_recovery,
                )

                apply_mixed_layout_recovery(
                    paths,
                    plan_id=plan_id,
                    reason="Automatic Taskledger storage layout reconciliation.",
                )
            else:
                _migrate_v5_task_directories_for_paths(paths)

        final = [
            inspect_ledger_task_directory_layout(
                paths, declared_version=declared_version
            )
            for paths in ledger_paths.values()
        ]
        if any(not inspection.is_current for inspection in final):
            raise LaunchError(
                "All-ledger task-directory migration did not reach layout 6.",
                code="TASKLEDGER_STORAGE_MIGRATION_INCOMPLETE",
                details={
                    "ledgers": [inspection.to_dict() for inspection in final],
                },
            )


def _migrate_v5_task_directories_for_paths(paths: TaskledgerStoragePaths) -> None:
    """Migrate one ledger using its recoverable v5-to-v6 journal."""
    journal_path = paths.ledger_dir / _JOURNAL_NAME
    lock_path = paths.ledger_dir / _LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(lock_path)):
        existing_journal = _read_journal(journal_path)
        if (
            existing_journal is not None
            and existing_journal.get("status") == "complete"
        ):
            _validate_completed_migration(paths, existing_journal)
            from taskledger.storage.task_identity import canonicalize_legacy_tombstones

            canonicalize_legacy_tombstones(paths, apply=True)
            return
        if existing_journal is not None:
            if existing_journal.get("mode") == "mixed_reconciliation":
                raise LaunchError(
                    "Mixed-layout recovery journals require explicit "
                    "resume or rollback."
                )
            _rollback_migration(paths, journal_path, existing_journal)

        _assert_no_unmerged_git_paths(paths.workspace_root)
        _assert_no_active_locks(paths)
        plan = _build_rename_plan(paths)
        journal: dict[str, object] = {
            "schema_version": 1,
            "object_type": "task_directory_migration",
            "from_layout": 5,
            "to_layout": 6,
            "status": "prepared",
            "task_renames": plan["task_renames"],
            "tombstone_renames": plan["tombstone_renames"],
            "reservation_creates": plan["reservation_creates"],
            "relation_backfills": [],
            "relation_backfill_version": 1,
        }
        _write_journal(journal_path, journal)
        try:
            _apply_renames(paths, journal)
            _backfill_task_relationship_uuids(paths, journal_path, journal)
            _mark_and_rebuild_indexes(paths)
            _validate_migrated_storage(paths, require_relation_uuids=True)
            journal["status"] = "complete"
            from taskledger.timeutils import utc_now_iso

            journal["completed_at"] = utc_now_iso()
            _write_journal(journal_path, journal)
        except Exception as exc:
            try:
                _rollback_migration(paths, journal_path, journal)
            except Exception as rollback_exc:  # noqa: BLE001
                raise LaunchError(
                    "UUIDv7 task-directory migration failed; automatic "
                    "rollback also "
                    f"failed: {rollback_exc}. Inspect {journal_path} before retrying."
                ) from exc
            if isinstance(exc, LaunchError):
                raise
            raise LaunchError(f"UUIDv7 task-directory migration failed: {exc}") from exc


def _build_rename_plan(
    paths: TaskledgerStoragePaths,
) -> dict[str, list[dict[str, object]]]:
    tasks_dir = paths.tasks_dir
    entries = (
        sorted(tasks_dir.iterdir(), key=lambda item: item.name)
        if tasks_dir.exists()
        else []
    )
    numeric_dirs: list[Path] = []
    uuid_dirs: list[Path] = []
    for entry in entries:
        if entry.is_symlink():
            raise LaunchError(f"Task directory migration refuses symlink: {entry}")
        if not entry.is_dir():
            raise LaunchError(
                f"Task directory migration found an unexpected entry: {entry}"
            )
        for nested in entry.rglob("*"):
            if nested.is_symlink():
                raise LaunchError(f"Task directory migration refuses symlink: {nested}")
        if entry.name.startswith("task-"):
            numeric_dirs.append(entry)
        elif _is_uuid_directory_name(entry.name):
            uuid_dirs.append(entry)
        else:
            raise LaunchError(
                f"Task directory migration found an unknown task directory {entry}; "
                "move or repair it explicitly before migrating."
            )
    if numeric_dirs and uuid_dirs:
        raise LaunchError(
            "Mixed numeric and UUID task directories without an active "
            "migration journal; "
            "inspect the store and recover the interrupted migration explicitly."
        )
    if uuid_dirs and not numeric_dirs:
        raise LaunchError(
            "UUID task directories already exist while storage metadata is "
            "still layout 5; "
            "a valid migration journal is required to prove their provenance."
        )

    project_uuid = _project_uuid_for_paths(paths) if numeric_dirs else None
    task_renames: list[dict[str, object]] = []
    used_uuids: set[str] = set()
    used_legacy_ids: set[str] = set()
    for source in numeric_dirs:
        legacy_id, _ = _parse_legacy_id(source.name, source)
        if legacy_id in used_legacy_ids:
            raise LaunchError(f"Duplicate legacy task allocation {legacy_id}.")
        used_legacy_ids.add(legacy_id)
        task_md = source / "task.md"
        if task_md.exists() and not task_md.is_file():
            raise LaunchError(f"Task record path is not a file: {task_md}")
        if task_md.is_file():
            metadata, _ = _read_task_metadata(task_md)
            if metadata.get("object_type") != "task":
                raise LaunchError(f"Task record {task_md} has invalid object_type.")
            if metadata.get("id") != legacy_id:
                raise LaunchError(
                    f"Task record {task_md} id does not match directory {legacy_id}."
                )
            created_at = metadata.get("created_at")
            if isinstance(created_at, datetime):
                created_at = created_at.isoformat()
            if not isinstance(created_at, str) or not created_at.strip():
                raise LaunchError(f"Task record {task_md} has no valid created_at.")
        else:
            created_at = "legacy-reservation"
        assert project_uuid is not None
        task_uuid = deterministic_legacy_task_uuid(
            project_uuid=project_uuid,
            ledger_ref=paths.ledger_ref,
            legacy_task_id=legacy_id,
            created_at=created_at,
        )
        uuid_text = str(task_uuid)
        if uuid_text in used_uuids:
            raise LaunchError(
                f"Multiple legacy allocations map to UUID {uuid_text}; "
                "refusing to merge."
            )
        used_uuids.add(uuid_text)
        destination = tasks_dir / uuid_text
        if destination.exists():
            raise LaunchError(
                f"UUID task destination already exists: {destination}; "
                "refusing to overwrite."
            )
        task_renames.append(
            {
                "old": (Path("tasks") / source.name).as_posix(),
                "new": (Path("tasks") / uuid_text).as_posix(),
                "legacy_task_id": legacy_id,
                "task_uuid": uuid_text,
            }
        )

    tombstone_renames = _plan_tombstones(paths, used_uuids, used_legacy_ids)
    reservation_creates = _plan_legacy_gap_reservations(
        paths, used_legacy_ids, used_uuids
    )
    return {
        "task_renames": task_renames,
        "tombstone_renames": tombstone_renames,
        "reservation_creates": reservation_creates,
    }


def _plan_tombstones(
    paths: TaskledgerStoragePaths, used_uuids: set[str], used_legacy_ids: set[str]
) -> list[dict[str, object]]:
    tombstones_dir = paths.ledger_dir / "tombstones"
    if not tombstones_dir.exists():
        return []
    entries = sorted(tombstones_dir.iterdir(), key=lambda item: item.name)
    legacy_entries = [entry for entry in entries if entry.stem.startswith("task-")]
    project_uuid = _project_uuid_for_paths(paths) if legacy_entries else None
    result: list[dict[str, object]] = []
    for source in entries:
        if source.is_symlink() or not source.is_file() or source.suffix != ".toml":
            raise LaunchError(f"Malformed task tombstone during migration: {source}")
        if not source.stem.startswith("task-"):
            raise LaunchError(
                f"Unexpected non-legacy tombstone during layout-5 migration: "
                f"{source.name}"
            )
        legacy_id, _ = _parse_legacy_id(source.stem, source)
        if legacy_id in used_legacy_ids:
            raise LaunchError(f"Duplicate legacy task allocation {legacy_id}.")
        used_legacy_ids.add(legacy_id)
        document = _read_toml(source)
        if (
            document.get("schema_version") != 1
            or document.get("object_type") != "task_id_tombstone"
            or document.get("id") != legacy_id
            or not isinstance(document.get("reason"), str)
            or not isinstance(document.get("created_at"), str)
        ):
            raise LaunchError(f"Legacy task tombstone {source} has invalid schema.")
        assert project_uuid is not None
        task_uuid = deterministic_legacy_task_uuid(
            project_uuid=project_uuid,
            ledger_ref=paths.ledger_ref,
            legacy_task_id=legacy_id,
            created_at=str(document["created_at"]),
        )
        uuid_text = str(task_uuid)
        if uuid_text in used_uuids:
            raise LaunchError(
                f"Duplicate task allocation identity {uuid_text} at {source}; "
                "refusing migration."
            )
        used_uuids.add(uuid_text)
        destination = tombstones_dir / f"{uuid_text}.toml"
        if destination.exists():
            raise LaunchError(
                f"UUID tombstone destination already exists: {destination}; "
                "refusing overwrite."
            )
        result.append(
            {
                "old": (Path("tombstones") / source.name).as_posix(),
                "new": (Path("tombstones") / destination.name).as_posix(),
                "legacy_task_id": legacy_id,
                "task_uuid": uuid_text,
                "original_contents_base64": base64.b64encode(
                    source.read_bytes()
                ).decode("ascii"),
                "document": document,
            }
        )
    return result


def _plan_legacy_gap_reservations(
    paths: TaskledgerStoragePaths, existing_ids: set[str], used_uuids: set[str]
) -> list[dict[str, object]]:
    missing_ids = missing_legacy_task_ids(existing_ids)
    if not missing_ids:
        return []
    project_uuid = _project_uuid_for_paths(paths)
    tombstones_dir = paths.ledger_dir / "tombstones"
    reservations: list[dict[str, object]] = []
    for legacy_id in missing_ids:
        task_uuid = deterministic_legacy_task_uuid(
            project_uuid=project_uuid,
            ledger_ref=paths.ledger_ref,
            legacy_task_id=legacy_id,
            created_at=LEGACY_GAP_CREATED_AT,
        )
        uuid_text = str(task_uuid)
        if uuid_text in used_uuids:
            raise LaunchError(
                f"Legacy gap reservation collides with task UUID {uuid_text}."
            )
        used_uuids.add(uuid_text)
        destination = tombstones_dir / f"{uuid_text}.toml"
        if destination.exists():
            raise LaunchError(
                f"Legacy gap reservation destination already exists: {destination}."
            )
        document: dict[str, object] = {
            "schema_version": 2,
            "object_type": "task_identity_tombstone",
            "task_uuid": uuid_text,
            "legacy_task_id": legacy_id,
            "reason": LEGACY_GAP_REASON,
            "created_at": LEGACY_GAP_CREATED_AT,
        }
        reservations.append(
            {
                "new": (Path("tombstones") / destination.name).as_posix(),
                "legacy_task_id": legacy_id,
                "task_uuid": uuid_text,
                "document": document,
            }
        )
    return reservations


def _apply_renames(paths: TaskledgerStoragePaths, journal: dict[str, object]) -> None:
    task_renames = _journal_list(journal, "task_renames")
    for item in task_renames:
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if destination.exists():
            raise LaunchError(
                f"UUID task destination appeared during migration: {destination}"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)

    for item in _journal_list(journal, "tombstone_renames"):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        document = item.get("document")
        if not isinstance(document, dict):
            raise LaunchError(
                "Migration journal contains an invalid tombstone document."
            )
        if destination.exists():
            raise LaunchError(f"UUID tombstone destination appeared: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(destination, _uuid_tombstone_text(item, document))
        source.unlink()
    for item in _journal_list(journal, "reservation_creates"):
        destination = paths.ledger_dir / str(item["new"])
        document = item.get("document")
        if not isinstance(document, dict):
            raise LaunchError("Migration journal contains an invalid gap reservation.")
        if destination.exists():
            raise LaunchError(
                f"Legacy gap tombstone destination appeared: {destination}"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(destination, _uuid_tombstone_text(item, document))
    invalidate_task_identity_inventory()


def _rollback_migration(
    paths: TaskledgerStoragePaths, journal_path: Path, journal: dict[str, object]
) -> None:
    relation_backfills = journal.get("relation_backfills", [])
    if not isinstance(relation_backfills, list):
        raise LaunchError("Migration journal relation backfills are invalid.")
    for item in reversed(relation_backfills):
        if not isinstance(item, dict):
            raise LaunchError("Migration journal relation backfill is invalid.")
        relative_path = item.get("path")
        encoded = item.get("original_contents_base64")
        if not isinstance(relative_path, str) or not isinstance(encoded, str):
            raise LaunchError("Migration journal relation backup is invalid.")
        path = paths.ledger_dir / relative_path
        if not path.is_file():
            raise LaunchError(f"Cannot restore missing relation source {path}.")
        try:
            relation_original = base64.b64decode(encoded, validate=True).decode("utf-8")
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            raise LaunchError("Migration journal relation backup is corrupt.") from exc
        atomic_write_text(path, relation_original)
    journal["relation_backfills"] = []
    for item in reversed(_journal_list(journal, "task_renames")):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if destination.exists() and not source.exists():
            destination.rename(source)
        elif source.exists() and not destination.exists():
            continue
        elif source.exists() and destination.exists():
            raise LaunchError(
                f"Cannot roll back conflicting task paths {source} and {destination}."
            )
        else:
            raise LaunchError(
                f"Cannot recover missing task paths {source} and {destination}."
            )

    for item in reversed(_journal_list(journal, "tombstone_renames")):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        encoded = item.get("original_contents_base64")
        if not isinstance(encoded, str):
            raise LaunchError("Migration journal cannot restore tombstone contents.")
        tombstone_original = base64.b64decode(encoded)
        if destination.exists():
            current = _read_toml(destination)
            if current.get("task_uuid") != item.get("task_uuid"):
                raise LaunchError(
                    f"Cannot roll back foreign UUID tombstone {destination}."
                )
            destination.unlink()
        if source.exists() and source.read_bytes() != tombstone_original:
            raise LaunchError(f"Cannot restore changed legacy tombstone {source}.")
        if not source.exists():
            atomic_write_text(source, tombstone_original.decode("utf-8"))
    for item in reversed(_journal_list(journal, "reservation_creates")):
        destination = paths.ledger_dir / str(item["new"])
        if not destination.exists():
            continue
        current = _read_toml(destination)
        if current.get("task_uuid") != item.get("task_uuid") or current.get(
            "legacy_task_id"
        ) != item.get("legacy_task_id"):
            raise LaunchError(f"Cannot roll back foreign gap tombstone {destination}.")
        destination.unlink()
    journal["status"] = "rolled_back"
    _write_journal(journal_path, journal)
    invalidate_task_identity_inventory()
    _mark_indexes_dirty(paths)


def _resolve_live_relation(
    paths: TaskledgerStoragePaths,
    *,
    source_path: Path,
    field: str,
    task_id: str,
    task_uuid: str | None,
) -> TaskIdentity:
    try:
        identity = task_identity_for_stored_ref(
            paths, task_id=task_id, task_uuid=task_uuid
        )
    except LaunchError as exc:
        raise LaunchError(
            f"Cannot safely resolve relation {field} in {source_path}: {exc}",
            code="TASKLEDGER_RELATION_RESOLUTION_FAILED",
            details={
                "source": source_path.as_posix(),
                "field": field,
                "task_id": task_id,
                "task_uuid": task_uuid,
                "cause_code": exc.code,
                "cause": str(exc),
            },
        ) from exc
    if identity.state != "live" or not (identity.path / "task.md").is_file():
        raise LaunchError(
            f"Relation {field} in {source_path} targets non-live task "
            f"{task_id!r} ({identity.state}).",
            code="TASKLEDGER_RELATION_RESOLUTION_FAILED",
            details={
                "source": source_path.as_posix(),
                "field": field,
                "task_id": task_id,
                "task_uuid": str(identity.task_uuid),
                "target_state": identity.state,
            },
        )
    return identity


def _changed_relation_fields(
    original: dict[str, object], updated: dict[str, object]
) -> list[str]:
    missing = object()
    return [
        field
        for field in _RELATION_BACKFILL_FIELD_ORDER
        if original.get(field, missing) != updated.get(field, missing)
    ]


def _prepare_task_relation_backfills(
    paths: TaskledgerStoragePaths,
) -> list[dict[str, object]]:
    inventory = scan_task_identity_inventory(paths)
    updates: list[dict[str, object]] = []
    for identity in inventory.entries:
        if identity.state != "live" or not (identity.path / "task.md").is_file():
            continue
        task_path = identity.path / "task.md"
        metadata, body = read_markdown_front_matter(task_path)
        task = TaskRecord.from_dict(metadata)
        if task.parent_task_id or task.parent_task_uuid:
            parent = _resolve_live_relation(
                paths,
                source_path=task_path,
                field="parent_task_uuid",
                task_id=task.parent_task_id or "",
                task_uuid=task.parent_task_uuid,
            )
            updated = dict(metadata)
            updated["parent_task_id"] = parent.task_id
            updated["parent_task_uuid"] = str(parent.task_uuid)
            if updated != metadata:
                updates.append(
                    {
                        "path": task_path,
                        "metadata": updated,
                        "body": body,
                        "original_bytes": task_path.read_bytes(),
                        "fields": _changed_relation_fields(metadata, updated),
                    }
                )

        requirements_dir = identity.path / "requirements"
        for requirement_path in sorted(requirements_dir.glob("req-*.md")):
            requirement_metadata, requirement_body = read_markdown_front_matter(
                requirement_path
            )
            requirement = DependencyRequirement.from_dict(requirement_metadata)
            owner_task_id = requirement.parent_task_id or task.id
            owner_task_uuid = requirement.parent_task_uuid
            if requirement.parent_task_id is None and owner_task_uuid is None:
                owner_task_uuid = str(identity.task_uuid)
            owner = _resolve_live_relation(
                paths,
                source_path=requirement_path,
                field="parent_task_uuid",
                task_id=owner_task_id,
                task_uuid=owner_task_uuid,
            )
            required = _resolve_live_relation(
                paths,
                source_path=requirement_path,
                field="required_task_uuid",
                task_id=requirement.required_task_id or requirement.task_id,
                task_uuid=requirement.required_task_uuid,
            )
            updated_requirement = dict(requirement_metadata)
            updated_requirement["task_id"] = required.task_id
            updated_requirement["required_task_id"] = required.task_id
            updated_requirement["required_task_uuid"] = str(required.task_uuid)
            updated_requirement["parent_task_id"] = owner.task_id
            updated_requirement["parent_task_uuid"] = str(owner.task_uuid)
            if updated_requirement != requirement_metadata:
                updates.append(
                    {
                        "path": requirement_path,
                        "metadata": updated_requirement,
                        "body": requirement_body,
                        "original_bytes": requirement_path.read_bytes(),
                        "fields": _changed_relation_fields(
                            requirement_metadata, updated_requirement
                        ),
                    }
                )
    return updates


def _backfill_task_relationship_uuids(
    paths: TaskledgerStoragePaths, journal_path: Path, journal: dict[str, object]
) -> None:
    updates = _prepare_task_relation_backfills(paths)
    entries = journal.get("relation_backfills", [])
    if not isinstance(entries, list):
        raise LaunchError("Migration journal relation backfills are invalid.")
    snapshots: list[dict[str, object]] = []
    for update in updates:
        path = update["path"]
        original_bytes = update["original_bytes"]
        if not isinstance(path, Path) or not isinstance(original_bytes, bytes):
            raise LaunchError("Migration relation backfill plan is invalid.")
        snapshots.append(
            {
                "path": path.relative_to(paths.ledger_dir).as_posix(),
                "original_contents_base64": base64.b64encode(original_bytes).decode(
                    "ascii"
                ),
                "fields": update["fields"],
            }
        )
    journal["relation_backfills"] = snapshots
    _write_journal(journal_path, journal)
    for update in updates:
        path = update["path"]
        original_bytes = update["original_bytes"]
        metadata = update["metadata"]
        body = update["body"]
        if not isinstance(path, Path) or not isinstance(original_bytes, bytes):
            raise LaunchError("Migration relation backfill plan is invalid.")
        if not isinstance(metadata, dict) or not isinstance(body, str):
            raise LaunchError("Migration relation backfill content is invalid.")
        fields = update["fields"]
        if not isinstance(fields, list) or not all(
            isinstance(field, str) for field in fields
        ):
            raise LaunchError("Migration relation backfill fields are invalid.")
        if path.read_bytes() != original_bytes:
            raise LaunchError(
                f"Relation source changed during migration: {path}.",
                code="TASKLEDGER_RELATION_SOURCE_CHANGED",
                details={"source": str(path), "fields": update["fields"]},
            )
        write_markdown_front_matter(path, metadata, body)
        verified_metadata, _ = read_markdown_front_matter(path)
        if any(verified_metadata.get(field) != metadata.get(field) for field in fields):
            raise LaunchError(
                f"Relation backfill postcondition failed for {path}.",
                code="TASKLEDGER_RELATION_BACKFILL_FAILED",
                details={"source": str(path), "fields": update["fields"]},
            )


def _validate_migrated_storage(
    paths: TaskledgerStoragePaths,
    *,
    require_relation_uuids: bool = False,
    allow_legacy_tombstones: bool = False,
) -> None:
    if paths.tasks_dir.exists() and any(
        path.name.startswith("task-") for path in paths.tasks_dir.iterdir()
    ):
        raise LaunchError("Migration left numeric task directories in layout 6.")
    tombstones_dir = paths.ledger_dir / "tombstones"
    if (
        not allow_legacy_tombstones
        and tombstones_dir.exists()
        and any(path.stem.startswith("task-") for path in tombstones_dir.glob("*.toml"))
    ):
        raise LaunchError("Migration left numeric task tombstones in layout 6.")
    scan_task_identity_inventory(paths)
    if require_relation_uuids:
        pending_backfills = _prepare_task_relation_backfills(paths)
        if pending_backfills:
            pending = pending_backfills[0]
            path = pending["path"]
            fields = pending["fields"]
            raise LaunchError(
                f"Migration left an unbackfilled task relation in {path}.",
                code="TASKLEDGER_RELATION_BACKFILL_FAILED",
                details={"source": str(path), "fields": fields},
            )
    from taskledger.storage.task_store import list_tasks_from_paths

    list_tasks_from_paths(paths)


def _validate_completed_migration(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    if journal.get("mode") == "mixed_reconciliation":
        from taskledger.storage.mixed_layout_journal import (
            validate_completed_mixed_recovery,
        )

        validate_completed_mixed_recovery(paths, journal)
        return
    for item in _journal_list(journal, "task_renames"):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if source.exists() or not destination.is_dir():
            raise LaunchError(
                f"Completed migration receipt disagrees with task paths: "
                f"{source}, {destination}."
            )
    for item in _journal_list(journal, "tombstone_renames"):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if source.exists() or not destination.is_file():
            raise LaunchError(
                "Completed migration receipt disagrees with tombstone paths: "
                f"{source}, "
                f"{destination}."
            )
    for item in _journal_list(journal, "reservation_creates"):
        destination = paths.ledger_dir / str(item["new"])
        if not destination.is_file():
            raise LaunchError(
                f"Completed migration is missing gap tombstone {destination}."
            )
        document = _read_toml(destination)
        if document.get("task_uuid") != item.get("task_uuid") or document.get(
            "legacy_task_id"
        ) != item.get("legacy_task_id"):
            raise LaunchError(
                f"Completed migration receipt disagrees with {destination}."
            )
    _validate_migrated_storage(
        paths,
        require_relation_uuids=journal.get("relation_backfill_version") == 1,
        allow_legacy_tombstones=True,
    )


def _validate_completed_receipt_header(journal: dict[str, object]) -> None:
    if (
        journal.get("schema_version") != 1
        or journal.get("object_type") != "task_directory_migration"
        or journal.get("from_layout") != 5
        or journal.get("to_layout") != 6
        or journal.get("status") != "complete"
    ):
        raise LaunchError(
            "Completed-receipt provenance requires a complete schema-1 "
            "v5-to-v6 receipt."
        )


def _validate_receipt_task_row(
    paths: TaskledgerStoragePaths,
    item: dict[str, object],
    receipt_aliases: set[str],
    expected_uuid_by_alias: dict[str, str],
) -> dict[str, object] | None:
    legacy_id = item.get("legacy_task_id")
    task_uuid = item.get("task_uuid")
    if (
        not isinstance(legacy_id, str)
        or not isinstance(task_uuid, str)
        or item.get("old") != f"tasks/{legacy_id}"
        or item.get("new") != f"tasks/{task_uuid}"
        or not _is_uuid_directory_name(task_uuid)
    ):
        raise LaunchError(
            "Completed migration receipt has invalid task provenance.",
            code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        )
    _parse_legacy_id(legacy_id, Path(legacy_id))
    if legacy_id in receipt_aliases or task_uuid in expected_uuid_by_alias.values():
        raise LaunchError(
            "Completed migration receipt has conflicting task provenance.",
            code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        )
    receipt_aliases.add(legacy_id)
    expected_uuid_by_alias[legacy_id] = task_uuid

    source = paths.ledger_dir / str(item["old"])
    destination = paths.ledger_dir / str(item["new"])
    if destination.is_symlink() or not destination.is_dir():
        raise LaunchError(
            f"Completed migration receipt owner is missing or unsafe: {destination}.",
            code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        )
    task_path = destination / "task.md"
    if task_path.is_symlink() or not task_path.is_file():
        raise LaunchError(
            f"Completed migration receipt owner has no regular task.md: {task_path}.",
            code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        )
    try:
        metadata, _ = _read_task_metadata(task_path)
        TaskRecord.from_dict(metadata)
    except (LaunchError, KeyError, TypeError, ValueError) as exc:
        raise LaunchError(
            f"Completed migration receipt owner record is invalid: {task_path}.",
            code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        ) from exc
    if (
        metadata.get("object_type") != "task"
        or metadata.get("id") != legacy_id
        or (
            metadata.get("task_uuid") is not None
            and metadata.get("task_uuid") != task_uuid
        )
        or (
            metadata.get("legacy_task_id") is not None
            and metadata.get("legacy_task_id") != legacy_id
        )
    ):
        raise LaunchError(
            f"Completed migration receipt disagrees with historical owner {task_path}.",
            code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        )
    if source.is_symlink() or (source.exists() and not source.is_dir()):
        raise LaunchError(
            f"Reappeared task source is unsafe: {source}.",
            code="TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID",
        )
    if not source.exists():
        return None
    return {
        "old": str(item["old"]),
        "new": str(item["new"]),
        "legacy_task_id": legacy_id,
        "task_uuid": task_uuid,
        "historical_path": destination,
        "candidate_path": source,
        "historical_metadata": metadata,
        "historical_task_path": task_path,
    }


def _validate_receipt_tombstones(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    from taskledger.storage.task_identity import _scan_identity_tombstones

    tombstones_dir = paths.ledger_dir / "tombstones"
    if tombstones_dir.exists():
        for entry in tombstones_dir.iterdir():
            if entry.name.startswith("task-"):
                raise LaunchError(
                    "Completed-receipt reuse does not accept reappeared legacy "
                    f"tombstones: {entry}.",
                    code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                )

    for item in _journal_list(journal, "tombstone_renames"):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if (
            source.exists()
            or source.is_symlink()
            or destination.is_symlink()
            or not destination.is_file()
        ):
            raise LaunchError(
                "Completed migration receipt disagrees with tombstone paths: "
                f"{source}, {destination}.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
            )
        document = _read_toml(destination)
        if document.get("task_uuid") != item.get("task_uuid") or document.get(
            "legacy_task_id"
        ) != item.get("legacy_task_id"):
            raise LaunchError(
                f"Completed migration receipt disagrees with {destination}.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
            )

    for item in _journal_list(journal, "reservation_creates"):
        destination = paths.ledger_dir / str(item["new"])
        if destination.is_symlink() or not destination.is_file():
            raise LaunchError(
                f"Completed migration is missing gap tombstone {destination}.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
            )
        document = _read_toml(destination)
        if document.get("task_uuid") != item.get("task_uuid") or document.get(
            "legacy_task_id"
        ) != item.get("legacy_task_id"):
            raise LaunchError(
                f"Completed migration receipt disagrees with {destination}.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
            )

    _scan_identity_tombstones(paths)


def _validate_receipt_alias_owners(
    paths: TaskledgerStoragePaths, expected_uuid_by_alias: dict[str, str]
) -> None:
    from taskledger.storage.task_identity import (
        _persisted_legacy_task_id,
        _scan_identity_tombstones,
    )

    uuid_claims: dict[str, list[Path]] = {}
    for entry in sorted(
        paths.tasks_dir.iterdir(), key=lambda candidate: candidate.name
    ):
        if not _is_uuid_directory_name(entry.name):
            continue
        if entry.is_symlink() or not entry.is_dir():
            raise LaunchError(
                f"Unsafe UUID task source in completed-receipt recovery: {entry}."
            )
        task_path = entry / "task.md"
        if task_path.is_symlink():
            raise LaunchError(f"UUID task record is a symlink: {task_path}.")
        if not task_path.exists():
            continue
        if not task_path.is_file():
            raise LaunchError(f"UUID task record is not a regular file: {task_path}.")
        metadata, _ = _read_task_metadata(task_path)
        if metadata.get("object_type") != "task":
            raise LaunchError(f"UUID task record has invalid object_type: {task_path}.")
        task_uuid = parse_uuid7(entry.name)
        assert task_uuid
        legacy_id = _persisted_legacy_task_id(
            metadata, task_uuid=task_uuid, task_path=task_path
        )
        if legacy_id is not None:
            uuid_claims.setdefault(legacy_id, []).append(entry)

    tombstone_sources = _scan_identity_tombstones(paths)
    for alias, historical_uuid in expected_uuid_by_alias.items():
        claims = uuid_claims.get(alias, [])
        expected_owner = paths.tasks_dir / historical_uuid
        if claims != [expected_owner]:
            raise LaunchError(
                f"Completed migration receipt does not prove a unique UUID owner "
                f"for {alias}.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                details={
                    "legacy_task_id": alias,
                    "uuid_claims": [str(path) for path in claims],
                },
            )
        if any(source.legacy_task_id == alias for source in tombstone_sources):
            raise LaunchError(
                f"A tombstone also claims completed migration alias {alias}.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
            )


def inspect_completed_migration_provenance(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> tuple[dict[str, object], ...]:
    """Validate historical receipt owners while identifying reappeared sources."""
    _validate_completed_receipt_header(journal)
    candidates = []
    receipt_aliases: set[str] = set()
    expected_uuid_by_alias: dict[str, str] = {}
    for item in _journal_list(journal, "task_renames"):
        candidate = _validate_receipt_task_row(
            paths, item, receipt_aliases, expected_uuid_by_alias
        )
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        raise LaunchError(
            "Completed receipt has no reappeared task sources to classify.",
            code="TASKLEDGER_REUSED_TASK_ID_PROVENANCE_INCOMPLETE",
        )
    for entry in sorted(
        paths.tasks_dir.iterdir(), key=lambda candidate: candidate.name
    ):
        if entry.name.startswith("task-"):
            _parse_legacy_id(entry.name, entry)
            if entry.name not in receipt_aliases:
                raise LaunchError(
                    f"Reappeared numeric task source is not in the completed receipt: "
                    f"{entry}.",
                    code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                )
    _validate_receipt_tombstones(paths, journal)
    _validate_receipt_alias_owners(paths, expected_uuid_by_alias)
    return tuple(candidates)


def _mark_indexes_dirty(paths: TaskledgerStoragePaths) -> None:
    from taskledger.storage.indexes import mark_index_dirty

    for name in ("task_index", "sidecar_index", "dependencies", "active_locks"):
        mark_index_dirty(paths, name)


def _mark_and_rebuild_indexes(paths: TaskledgerStoragePaths) -> None:
    from taskledger.storage.indexes import rebuild_taskledger_indexes

    _mark_indexes_dirty(paths)
    rebuild_taskledger_indexes(paths)


def _assert_no_active_locks(paths: TaskledgerStoragePaths) -> None:
    from taskledger.storage.lock_records import require_migration_safe_locks

    require_migration_safe_locks(paths, project_root=paths.workspace_root)


def _assert_no_unmerged_git_paths(workspace_root: Path) -> None:
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return
    result = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=U"],
        cwd=workspace_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise LaunchError(
            "Unable to inspect Git merge state before UUIDv7 migration: "
            f"{result.stderr.strip()}"
        )
    conflicts = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if conflicts:
        rendered = ", ".join(conflicts)
        raise LaunchError(
            "UUIDv7 task-directory migration is blocked by unresolved "
            "Git merge conflicts: "
            f"{rendered}. Resolve the conflicts before the first mutating command."
        )


def _project_uuid_for_paths(paths: TaskledgerStoragePaths) -> str:
    if paths.project_uuid is None:
        raise LaunchError(
            "Deterministic UUIDv7 task-directory migration requires a project UUID."
        )
    return paths.project_uuid


def _read_task_metadata(path: Path) -> tuple[dict[str, object], str]:
    from taskledger.storage.frontmatter import read_markdown_front_matter

    return read_markdown_front_matter(path)


def _read_toml(path: Path) -> dict[str, object]:
    try:
        tomllib = importlib.import_module("tomllib")
    except ModuleNotFoundError:  # pragma: no cover
        tomllib = importlib.import_module("tomli")
    try:
        result = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaunchError(f"Invalid task tombstone {path}: {exc}") from exc
    if not isinstance(result, dict):
        raise LaunchError(f"Invalid task tombstone {path}: expected a TOML table.")
    return result


def _uuid_tombstone_text(item: dict[str, object], document: dict[str, Any]) -> str:
    task_uuid = json.dumps(str(item["task_uuid"]))
    legacy_task_id = json.dumps(str(item["legacy_task_id"]))
    reason = json.dumps(str(document["reason"]))
    created_at = json.dumps(str(document["created_at"]))
    lines = [
        "schema_version = 2",
        'object_type = "task_identity_tombstone"',
        f"task_uuid = {task_uuid}",
        f"legacy_task_id = {legacy_task_id}",
        f"reason = {reason}",
        f"created_at = {created_at}",
    ]
    quarantined_path = document.get("quarantined_path")
    if isinstance(quarantined_path, str):
        lines.append(f"quarantined_path = {json.dumps(quarantined_path)}")
    return "\n".join(lines) + "\n"
