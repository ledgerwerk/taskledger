from __future__ import annotations

import base64
import hashlib
import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from filelock import FileLock

from taskledger.errors import LaunchError
from taskledger.ids import uuid7
from taskledger.storage.atomic import atomic_create_text, atomic_write_text
from taskledger.storage.frontmatter import (
    read_markdown_front_matter,
    write_markdown_front_matter,
)
from taskledger.storage.mixed_layout_recovery import (
    MixedLayoutRecoveryPlan,
    _path_fingerprint,
    _storage_fingerprints,
    plan_mixed_layout_recovery,
)
from taskledger.timeutils import utc_now_iso

if TYPE_CHECKING:
    from taskledger.storage.paths import TaskledgerStoragePaths


def _inventory_snapshot(
    paths: TaskledgerStoragePaths,
) -> tuple[tuple[str, str, str, str | None], ...]:
    from taskledger.storage.task_identity import scan_task_identity_inventory

    inventory = scan_task_identity_inventory(paths)
    return tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in inventory.entries
    )


def _journal_inventory(
    journal: dict[str, object],
    key: str = "inventory_before",
) -> tuple[tuple[str, str, str, str | None], ...]:
    inventory = journal.get(key)
    if not isinstance(inventory, list):
        raise LaunchError("Mixed-recovery journal identity inventory is invalid.")
    rows: list[tuple[str, str, str, str | None]] = []
    for row in inventory:
        if (
            not isinstance(row, list)
            or len(row) != 4
            or not isinstance(row[0], str)
            or not isinstance(row[1], str)
            or not isinstance(row[2], str)
            or (row[3] is not None and not isinstance(row[3], str))
        ):
            raise LaunchError("Mixed-recovery journal identity inventory is invalid.")
        rows.append((row[0], row[1], row[2], row[3]))
    return tuple(rows)


@contextmanager
def _recovery_locks(paths: TaskledgerStoragePaths) -> Iterator[None]:
    from taskledger.storage.task_directory_migration import _LOCK_NAME
    from taskledger.storage.task_identity import identity_mutation_lock

    lock_path = paths.ledger_dir / _LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(lock_path)), identity_mutation_lock(paths):
        yield


def _journal_path(paths: TaskledgerStoragePaths) -> Path:
    from taskledger.storage.task_directory_migration import _JOURNAL_NAME

    return paths.ledger_dir / _JOURNAL_NAME


def _plan_changed(expected: str, actual: str | None) -> LaunchError:
    return LaunchError(
        "Mixed-layout recovery plan changed; inspect a fresh plan before applying.",
        code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        details={"reviewed_plan_id": expected, "current_plan_id": actual},
    )


def _source_hash_matches(path: Path, expected: object) -> bool:
    return (
        path.is_file()
        and isinstance(expected, str)
        and hashlib.sha256(path.read_bytes()).hexdigest() == expected
    )


def _expected_relation_hash(original_bytes: bytes, values: dict[str, object]) -> str:
    with tempfile.TemporaryDirectory(prefix="taskledger-mixed-recovery-") as directory:
        path = Path(directory) / "record.md"
        path.write_bytes(original_bytes)
        metadata, body = read_markdown_front_matter(path)
        for field, value in values.items():
            metadata[field] = value
        write_markdown_front_matter(path, metadata, body)
        return hashlib.sha256(path.read_bytes()).hexdigest()


def _relation_relative_paths(
    relative_path: str,
    task_renames: tuple[dict[str, object], ...],
    preexisting_uuid_sources: tuple[dict[str, object], ...],
) -> tuple[str, str]:
    legacy_matches: list[tuple[str, str]] = []
    for item in task_renames:
        old = item.get("old")
        new = item.get("new")
        if (
            isinstance(old, str)
            and isinstance(new, str)
            and relative_path.startswith(f"{old}/")
        ):
            legacy_matches.append((old, new))

    native_matches = [
        str(item["path"])
        for item in preexisting_uuid_sources
        if isinstance(item.get("path"), str)
        and relative_path.startswith(f"{item['path']}/")
    ]
    if len(legacy_matches) + len(native_matches) != 1:
        raise LaunchError(
            f"Mixed-layout relation source has no unique task owner: {relative_path}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            details={"source": relative_path},
        )
    if legacy_matches:
        old, new = legacy_matches[0]
        return f"{new}{relative_path[len(old) :]}", relative_path
    return relative_path, relative_path


def _relation_paths_under_root(
    relation_backfills: list[dict[str, object]], root: str, path_field: str
) -> frozenset[str]:
    prefix = f"{root}/"
    paths: set[str] = set()
    for item in relation_backfills:
        relative = item.get(path_field)
        if isinstance(relative, str) and relative.startswith(prefix):
            paths.add(relative[len(prefix) :])
    return frozenset(paths)


def _tombstone_document(action: dict[str, object]) -> dict[str, object]:
    document: dict[str, object] = {
        "schema_version": 2,
        "object_type": "task_identity_tombstone",
        "task_uuid": action["task_uuid"],
        "legacy_task_id": action["legacy_task_id"],
        "reason": action["reason"],
        "created_at": action["created_at"],
    }
    for field in ("quarantined_path", "transaction_id"):
        value = action.get(field)
        if value is not None:
            document[field] = value
    return document


def _plan_reallocated_metadata_edits(
    source: Path,
    *,
    alias: str,
    task_uuid: str,
    task_id: str,
    relationship_references: tuple[dict[str, object], ...],
) -> list[dict[str, object]]:
    owner_types = {
        "plan",
        "run",
        "question",
        "change",
        "implementation_check",
        "code_review",
        "handoff",
        "todo",
        "link",
    }
    prefix = f"tasks/{alias}/"
    relations_by_path: dict[str, list[dict[str, object]]] = {}
    for relation in relationship_references:
        relation_path = relation.get("path")
        if (
            isinstance(relation_path, str)
            and relation_path.startswith(prefix)
            and relation.get("decision") == "backfill"
        ):
            relative = relation_path[len(prefix) :]
            relations_by_path.setdefault(relative, []).append(relation)

    edits: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="taskledger-identity-edit-") as directory:
        temporary_root = Path(directory)
        for path in sorted(source.rglob("*.md")):
            if path.is_symlink() or not path.is_file():
                raise LaunchError(f"Unsafe metadata file in task bundle: {path}.")
            original = path.read_bytes()
            relative = path.relative_to(source).as_posix()
            if relative != "task.md" and not original.startswith(b"---"):
                continue
            temporary = temporary_root / relative
            temporary.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(original)
            try:
                metadata, body = read_markdown_front_matter(temporary)
            except LaunchError as exc:
                raise LaunchError(f"Invalid task-bundle metadata: {path}.") from exc
            object_type = metadata.get("object_type")
            original_metadata = dict(metadata)
            if relative == "task.md":
                if object_type != "task" or metadata.get("id") != alias:
                    raise LaunchError(
                        f"Candidate task identity changed after review: {path}."
                    )
                if metadata.get("task_uuid") is not None:
                    raise LaunchError(f"Candidate task already has a UUID: {path}.")
                if metadata.get("legacy_task_id") not in {None, alias}:
                    raise LaunchError(
                        f"Candidate task has a conflicting legacy ID: {path}."
                    )
                metadata["id"] = task_id
                metadata["task_uuid"] = task_uuid
                metadata.pop("legacy_task_id", None)
            elif (
                isinstance(object_type, str)
                and object_type in owner_types
                and metadata.get("task_id") == alias
            ):
                metadata["task_id"] = task_id
                if "task_uuid" in metadata:
                    metadata["task_uuid"] = task_uuid

            for relation in relations_by_path.get(relative, []):
                resolved_id = relation.get("resolved_task_id")
                resolved_uuid = relation.get("resolved_task_uuid")
                if not isinstance(resolved_id, str) or not isinstance(
                    resolved_uuid, str
                ):
                    raise LaunchError("Reviewed relationship backfill is invalid.")
                if relation.get("field") == "parent_task_uuid":
                    metadata["parent_task_id"] = resolved_id
                    metadata["parent_task_uuid"] = resolved_uuid
                elif relation.get("field") == "required_task_uuid":
                    metadata["task_id"] = resolved_id
                    metadata["required_task_id"] = resolved_id
                    metadata["required_task_uuid"] = resolved_uuid
                else:
                    raise LaunchError("Reviewed relationship field is invalid.")

            if metadata == original_metadata and relative != "task.md":
                continue
            write_markdown_front_matter(temporary, metadata, body)
            expected = temporary.read_bytes()
            edits.append(
                {
                    "path": relative,
                    "mode": path.stat().st_mode & 0o777,
                    "original_contents_base64": base64.b64encode(original).decode(
                        "ascii"
                    ),
                    "expected_contents_base64": base64.b64encode(expected).decode(
                        "ascii"
                    ),
                    "source_sha256": hashlib.sha256(original).hexdigest(),
                    "expected_sha256": hashlib.sha256(expected).hexdigest(),
                    "status": "pending",
                }
            )
    if not any(item["path"] == "task.md" for item in edits):
        raise LaunchError("Candidate task bundle lacks a canonical task.md edit.")
    return edits


def _prepare_reallocation_journal(
    paths: TaskledgerStoragePaths,
    plan: MixedLayoutRecoveryPlan,
    reason: str,
) -> dict[str, object]:
    if plan.source_fingerprint is None or plan.inventory_fingerprint is None:
        raise LaunchError("Reallocation plan is missing proof fingerprints.")
    current_fingerprint, _ = _storage_fingerprints(paths)
    if current_fingerprint != plan.source_fingerprint:
        raise _plan_changed(plan.plan_id, None)
    receipt_path = _journal_path(paths)
    receipt_bytes = receipt_path.read_bytes()
    receipt_hash = hashlib.sha256(receipt_bytes).hexdigest()
    prior_receipt = plan.prior_receipt
    if (
        not isinstance(prior_receipt, dict)
        or prior_receipt.get("sha256") != receipt_hash
    ):
        raise _plan_changed(plan.plan_id, None)

    transaction_id = str(uuid7())
    archive_path = f"_recovery/predecessor-receipts/{transaction_id}.json"
    reallocations: list[dict[str, object]] = []
    for action in plan.task_reallocations:
        old = action.get("old")
        alias = action.get("old_alias")
        source_fingerprint = action.get("source_fingerprint")
        candidate = action.get("candidate")
        proposed = action.get("proposed")
        if (
            not isinstance(old, str)
            or not isinstance(alias, str)
            or not isinstance(source_fingerprint, str)
            or not isinstance(candidate, dict)
            or not isinstance(proposed, dict)
        ):
            raise LaunchError("Reviewed reallocation action is invalid.")
        source = paths.ledger_dir / old
        destination_relative = proposed.get("path")
        task_uuid = proposed.get("task_uuid")
        task_id = proposed.get("task_id")
        if (
            not isinstance(destination_relative, str)
            or not isinstance(task_uuid, str)
            or not isinstance(task_id, str)
        ):
            raise LaunchError("Reviewed reallocation destination is invalid.")
        destination = paths.ledger_dir / destination_relative
        if destination.exists() or destination.is_symlink():
            raise LaunchError(
                f"Recovery destination already exists: {destination}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        if _path_fingerprint(source) != source_fingerprint:
            raise _plan_changed(plan.plan_id, None)
        edits = _plan_reallocated_metadata_edits(
            source,
            alias=alias,
            task_uuid=task_uuid,
            task_id=task_id,
            relationship_references=plan.relationship_references,
        )
        expected_hashes = {
            str(item["path"]): str(item["expected_sha256"]) for item in edits
        }
        edited_fingerprint = _path_fingerprint(
            source, relation_content_hashes=expected_hashes
        )
        candidate_task = next(item for item in edits if item["path"] == "task.md")
        if candidate_task.get("source_sha256") != candidate.get("task_record_sha256"):
            raise _plan_changed(plan.plan_id, None)
        edits_base64 = base64.b64encode(
            json.dumps(edits, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        reallocations.append(
            {
                "old": old,
                "new": destination_relative,
                "legacy_task_id": alias,
                "task_uuid": task_uuid,
                "task_id": task_id,
                "source_fingerprint": source_fingerprint,
                "edited_fingerprint": edited_fingerprint,
                "edited_files_base64": edits_base64,
                "status": "pending",
                "applied_fingerprint": None,
            }
        )
    if _storage_fingerprints(paths)[0] != plan.source_fingerprint:
        raise _plan_changed(plan.plan_id, None)
    for item in plan.source_fingerprints:
        relative = item.get("path")
        expected = item.get("sha256")
        if (
            not isinstance(relative, str)
            or not isinstance(expected, str)
            or _path_fingerprint(_path_for_fingerprint(paths, relative)) != expected
        ):
            raise _plan_changed(plan.plan_id, None)
    return {
        "schema_version": 3,
        "object_type": "task_directory_migration",
        "from_layout": 5,
        "to_layout": 6,
        "mode": "mixed_reconciliation",
        "recovery_mode": "completed_receipt_reallocation",
        "status": "prepared",
        "relation_guard_version": 1,
        "transaction_id": transaction_id,
        "plan_id": plan.plan_id,
        "reason": reason.strip(),
        "prepared_at": utc_now_iso(),
        "source_fingerprint": plan.source_fingerprint,
        "source_fingerprints": list(plan.source_fingerprints),
        "inventory_fingerprint": plan.inventory_fingerprint,
        "inventory_before": [list(row) for row in plan.inventory_before],
        "inventory_after": [list(row) for row in plan.inventory_after],
        "prior_receipt": {
            **prior_receipt,
            "contents_base64": base64.b64encode(receipt_bytes).decode("ascii"),
            "archive_path": archive_path,
        },
        "task_renames": [],
        "task_reallocations": reallocations,
        "preexisting_uuid_sources": list(plan.preexisting_uuid_sources),
        "tombstone_conversions": [],
        "reservation_creates": [],
        "relation_backfills": [],
        "event_attributions": list(plan.event_attributions),
        "relationship_references": list(plan.relationship_references),
        "active_references": list(plan.active_references),
        "rollback_errors": [],
    }


def _archive_predecessor_receipt(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    prior = journal.get("prior_receipt")
    if not isinstance(prior, dict):
        raise LaunchError("Mixed-recovery predecessor receipt is invalid.")
    encoded = prior.get("contents_base64")
    relative = prior.get("archive_path")
    if not isinstance(encoded, str) or not isinstance(relative, str):
        raise LaunchError("Mixed-recovery predecessor receipt archive is invalid.")
    original = base64.b64decode(encoded, validate=True)
    active_path = _journal_path(paths)
    if active_path.read_bytes() != original:
        raise _plan_changed(str(journal["plan_id"]), None)
    archive = paths.ledger_dir / relative
    recovery_root = paths.ledger_dir / "_recovery"
    for directory in (recovery_root, archive.parent):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise LaunchError(
                f"Unsafe predecessor receipt archive directory: {directory}."
            )
    if archive.exists() or archive.is_symlink():
        raise LaunchError(f"Predecessor receipt archive already exists: {archive}.")
    archive.parent.mkdir(parents=True, exist_ok=True)
    atomic_create_text(archive, original.decode("utf-8"))
    if archive.read_bytes() != original:
        raise LaunchError(
            f"Predecessor receipt archive verification failed: {archive}."
        )


def _prepare_journal(
    paths: TaskledgerStoragePaths,
    plan: MixedLayoutRecoveryPlan,
    reason: str,
) -> dict[str, object]:
    from taskledger.storage.task_directory_migration import (
        _prepare_task_relation_backfills,
    )

    if plan.recovery_mode == "completed_receipt_reallocation":
        return _prepare_reallocation_journal(paths, plan, reason)
    if plan.source_fingerprint is None or plan.inventory_fingerprint is None:
        raise LaunchError("Mixed-layout recovery plan is missing proof fingerprints.")
    current_fingerprint, _ = _storage_fingerprints(paths)
    if current_fingerprint != plan.source_fingerprint:
        raise _plan_changed(plan.plan_id, None)
    if _inventory_snapshot(paths) != plan.inventory_before:
        raise LaunchError(
            "Mixed-layout identity inventory changed after review.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            details={"reviewed_plan_id": plan.plan_id},
        )

    tombstone_conversions: list[dict[str, object]] = []
    for action in plan.tombstone_conversions:
        source = paths.ledger_dir / str(action["old"])
        original_bytes = source.read_bytes()
        source_hash = hashlib.sha256(original_bytes).hexdigest()
        if source_hash != action["source_sha256"]:
            raise LaunchError(
                f"Legacy tombstone changed after review: {source}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        tombstone_conversions.append(
            {
                **action,
                "document": _tombstone_document(action),
                "original_contents_base64": base64.b64encode(original_bytes).decode(
                    "ascii"
                ),
                "status": "pending",
            }
        )

    updates = _prepare_task_relation_backfills(paths)
    updates_by_path: dict[str, dict[str, object]] = {}
    for update in updates:
        path = update.get("path")
        if isinstance(path, Path):
            updates_by_path[path.relative_to(paths.ledger_dir).as_posix()] = update

    relation_backfills: list[dict[str, object]] = []
    for action in plan.relation_backfills:
        original_path = action.get("path")
        if not isinstance(original_path, str):
            raise LaunchError(
                "Mixed-layout relation plan changed after review.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        relation_update = updates_by_path.get(original_path)
        if relation_update is None:
            raise LaunchError(
                f"Mixed-layout relation plan changed after review: {original_path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        relation_path = relation_update.get("path")
        relation_original_bytes = relation_update.get("original_bytes")
        metadata = relation_update.get("metadata")
        body = relation_update.get("body")
        action_fields = action.get("fields")
        action_values = action.get("values")
        recomputed_fields = relation_update.get("fields")
        if (
            not isinstance(relation_path, Path)
            or relation_path.relative_to(paths.ledger_dir).as_posix() != original_path
            or not isinstance(relation_original_bytes, bytes)
            or not isinstance(metadata, dict)
            or not isinstance(body, str)
            or not isinstance(action_fields, list)
            or not isinstance(action_values, dict)
            or not isinstance(recomputed_fields, list)
        ):
            raise LaunchError(
                f"Mixed-layout relation plan changed after review: {original_path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        expected_values = {field: metadata[field] for field in recomputed_fields}
        source_hash = hashlib.sha256(relation_original_bytes).hexdigest()
        if (
            action_fields != recomputed_fields
            or action_values != expected_values
            or action.get("source_sha256") != source_hash
        ):
            raise LaunchError(
                f"Mixed-layout relation plan changed after review: {original_path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        final_path, rollback_path = _relation_relative_paths(
            original_path, plan.task_renames, plan.preexisting_uuid_sources
        )
        relation_backfills.append(
            {
                "path": final_path,
                "rollback_path": rollback_path,
                "fields": list(action_fields),
                "values": dict(action_values),
                "source_sha256": source_hash,
                "expected_sha256": _expected_relation_hash(
                    relation_original_bytes, action_values
                ),
                "original_contents_base64": base64.b64encode(
                    relation_original_bytes
                ).decode("ascii"),
                "status": "pending",
            }
        )
    task_renames = [
        {**action, "status": "pending", "applied_fingerprint": None}
        for action in plan.task_renames
    ]
    preexisting_uuid_sources = [
        dict(action) for action in plan.preexisting_uuid_sources
    ]
    for owner in task_renames:
        source_root = str(owner["old"])
        relation_paths = _relation_paths_under_root(
            relation_backfills, source_root, "rollback_path"
        )
        if relation_paths:
            owner["protected_fingerprint"] = _path_fingerprint(
                paths.ledger_dir / source_root,
                mutable_relation_paths=relation_paths,
            )
    for owner in preexisting_uuid_sources:
        source_root = str(owner["path"])
        relation_paths = _relation_paths_under_root(
            relation_backfills, source_root, "path"
        )
        if relation_paths:
            owner["protected_fingerprint"] = _path_fingerprint(
                paths.ledger_dir / source_root,
                mutable_relation_paths=relation_paths,
            )
    reservations = [
        {**action, "status": "pending"} for action in plan.reservation_creates
    ]
    return {
        "schema_version": 2,
        "object_type": "task_directory_migration",
        "from_layout": 5,
        "to_layout": 6,
        "mode": "mixed_reconciliation",
        "status": "prepared",
        "relation_guard_version": 1,
        "transaction_id": str(uuid7()),
        "plan_id": plan.plan_id,
        "reason": reason.strip(),
        "prepared_at": utc_now_iso(),
        "source_fingerprint": plan.source_fingerprint,
        "source_fingerprints": list(plan.source_fingerprints),
        "inventory_fingerprint": plan.inventory_fingerprint,
        "inventory_before": [list(row) for row in plan.inventory_before],
        "task_renames": task_renames,
        "preexisting_uuid_sources": preexisting_uuid_sources,
        "tombstone_conversions": tombstone_conversions,
        "reservation_creates": reservations,
        "relation_backfills": relation_backfills,
        "rollback_errors": [],
    }


def _path_for_fingerprint(paths: TaskledgerStoragePaths, relative: str) -> Path:
    if relative == "ledger_manifest":
        return paths.workspace_root / ".ledger" / "ledger.toml"
    if relative == "event_logs":
        return paths.events_dir
    if relative == "active_task":
        return paths.active_task_path
    if relative == "storage_meta":
        return paths.taskledger_root / "storage.yaml"
    return paths.ledger_dir / relative


def _mutated_source_paths(journal: dict[str, object]) -> set[str]:
    from taskledger.storage.task_directory_journal import _journal_list

    paths = {"tasks", "tombstones"}
    for item in _journal_list(journal, "task_renames"):
        paths.update((str(item["old"]), str(item["new"])))
    for item in _journal_list(journal, "tombstone_conversions"):
        paths.update((str(item["old"]), str(item["new"])))
    for item in _journal_list(journal, "reservation_creates"):
        paths.add(str(item["new"]))
    for item in _journal_list(journal, "relation_backfills"):
        for key in ("path", "rollback_path"):
            relative = Path(str(item[key]))
            if len(relative.parts) >= 2:
                paths.add(Path(*relative.parts[:2]).as_posix())
    if journal.get("schema_version") == 3:
        for item in _journal_list(journal, "task_reallocations"):
            paths.update((str(item["old"]), str(item["new"])))
    return paths


def _verify_relation_owner(
    paths: TaskledgerStoragePaths,
    journal: dict[str, object],
    owner: dict[str, object],
    apply_root: str,
    rollback_root: str,
    relations: list[dict[str, object]],
    *,
    native: bool,
) -> None:
    apply_path = paths.ledger_dir / apply_root
    rollback_path = paths.ledger_dir / rollback_root
    if apply_root == rollback_root:
        current_root = apply_path
    elif apply_path.exists() == rollback_path.exists():
        raise LaunchError(
            "Task source paths are ambiguous during recovery: "
            f"{apply_path}, {rollback_path}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    else:
        current_root = apply_path if apply_path.exists() else rollback_path
    if not current_root.is_dir():
        raise LaunchError(
            f"Task source is missing during recovery: {current_root}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )

    relation_paths: set[str] = set()
    source_hashes: dict[str, str] = {}
    for relation in relations:
        relative = relation.get("path")
        rollback_relative = relation.get("rollback_path")
        source_hash = relation.get("source_sha256")
        expected_hash = relation.get("expected_sha256")
        if (
            not isinstance(relative, str)
            or not isinstance(rollback_relative, str)
            or not isinstance(source_hash, str)
            or not isinstance(expected_hash, str)
            or not relative.startswith(f"{apply_root}/")
        ):
            raise LaunchError("Mixed-recovery relation ownership evidence is invalid.")
        suffix = relative[len(apply_root) + 1 :]
        relation_paths.add(suffix)
        source_hashes[suffix] = source_hash
        final_path = paths.ledger_dir / relative
        old_path = paths.ledger_dir / rollback_relative
        if relative != rollback_relative and final_path.exists() and old_path.exists():
            raise LaunchError(
                f"Both mixed-recovery relation paths exist: {final_path}, {old_path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        relation_path = final_path if final_path.exists() else old_path
        if not relation_path.is_file():
            raise LaunchError(
                f"Mixed-recovery relation source is missing: {relation_path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={"source": relative},
            )
        current_hash = hashlib.sha256(relation_path.read_bytes()).hexdigest()
        if current_hash not in {source_hash, expected_hash}:
            raise LaunchError(
                f"Mixed-recovery relation source changed: {relation_path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={"source": relative},
            )

    if len(relation_paths) != len(relations):
        raise LaunchError("Mixed-recovery journal contains duplicate relation paths.")
    if relations and journal.get("relation_guard_version") == 1:
        expected_fingerprint = owner.get("protected_fingerprint")
        actual_fingerprint = _path_fingerprint(
            current_root, mutable_relation_paths=frozenset(relation_paths)
        )
    elif relations:
        if native:
            raise LaunchError(
                "Native relation source lacks guarded recovery evidence.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={"source": apply_root},
            )
        expected_fingerprint = owner.get("source_fingerprint")
        actual_fingerprint = _path_fingerprint(
            current_root, relation_content_hashes=source_hashes
        )
    else:
        expected_fingerprint = owner.get("source_fingerprint")
        actual_fingerprint = _path_fingerprint(current_root)

    label = "Preexisting UUID task" if native else "Task"
    if (
        not isinstance(expected_fingerprint, str)
        or actual_fingerprint != expected_fingerprint
    ):
        raise LaunchError(
            f"{label} source changed during recovery: {current_root}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            details={"source": apply_root},
        )


def _verify_untouched_sources(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    from taskledger.storage.task_directory_journal import _journal_list

    fingerprints = journal.get("source_fingerprints")
    if not isinstance(fingerprints, list):
        raise LaunchError("Mixed-recovery journal source fingerprints are invalid.")
    mutated = _mutated_source_paths(journal)
    for item in fingerprints:
        if not isinstance(item, dict):
            raise LaunchError("Mixed-recovery journal source fingerprint is invalid.")
        relative = item.get("path")
        expected = item.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected, str):
            raise LaunchError("Mixed-recovery journal source fingerprint is invalid.")
        if relative in mutated:
            continue
        if journal.get("status") == "complete" and relative in {
            "ledger_manifest",
            "storage_meta",
        }:
            continue
        path = _path_for_fingerprint(paths, relative)
        if _path_fingerprint(path) != expected:
            raise LaunchError(
                f"Unchanged mixed-recovery source changed: {path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={"source": relative},
            )

    relations = _journal_list(journal, "relation_backfills")
    for owner in _journal_list(journal, "task_renames"):
        apply_root = str(owner["new"])
        owner_relations = [
            item for item in relations if str(item["path"]).startswith(f"{apply_root}/")
        ]
        _verify_relation_owner(
            paths,
            journal,
            owner,
            apply_root,
            str(owner["old"]),
            owner_relations,
            native=False,
        )
    for owner in _journal_list(journal, "preexisting_uuid_sources"):
        root = str(owner["path"])
        owner_relations = [
            item for item in relations if str(item["path"]).startswith(f"{root}/")
        ]
        _verify_relation_owner(
            paths,
            journal,
            owner,
            root,
            root,
            owner_relations,
            native=True,
        )


def _document_matches(path: Path, expected: dict[str, object]) -> bool:
    from taskledger.storage.task_identity import _read_toml

    if not path.is_file():
        return False
    return _read_toml(path) == expected


def _write_identity_tombstone(
    paths: TaskledgerStoragePaths, document: dict[str, object]
) -> Path:
    from taskledger.storage.task_identity import write_task_identity_tombstone

    legacy_id = document.get("legacy_task_id")
    quarantined_path = document.get("quarantined_path")
    transaction_id = document.get("transaction_id")
    written = write_task_identity_tombstone(
        paths,
        str(document["task_uuid"]),
        reason=str(document["reason"]),
        created_at=str(document["created_at"]),
        legacy_task_id=legacy_id if isinstance(legacy_id, str) else None,
        quarantined_path=(
            quarantined_path if isinstance(quarantined_path, str) else None
        ),
        transaction_id=transaction_id if isinstance(transaction_id, str) else None,
    )
    return written


def _apply_tombstone_conversion(
    paths: TaskledgerStoragePaths, item: dict[str, object]
) -> None:
    source = paths.ledger_dir / str(item["old"])
    destination = paths.ledger_dir / str(item["new"])
    encoded = item["original_contents_base64"]
    document = item["document"]
    if not isinstance(encoded, str) or not isinstance(document, dict):
        raise LaunchError("Mixed-recovery tombstone journal entry is invalid.")
    original = base64.b64decode(encoded, validate=True)
    if source.exists() and source.read_bytes() != original:
        raise LaunchError(
            f"Legacy tombstone changed during recovery: {source}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    if destination.exists():
        if not _document_matches(destination, document):
            raise LaunchError(
                f"Foreign tombstone occupies recovery destination {destination}."
            )
    else:
        if not source.exists():
            raise LaunchError(
                f"Both legacy and canonical tombstones are missing: {source}."
            )
        written = _write_identity_tombstone(paths, document)
        if written != destination or not _document_matches(destination, document):
            raise LaunchError(
                f"Canonical tombstone verification failed: {destination}."
            )
        item["status"] = "destination_written"
    if source.exists():
        source.unlink()
    item["status"] = "complete"


def _apply_reservation(paths: TaskledgerStoragePaths, item: dict[str, object]) -> None:
    destination = paths.ledger_dir / str(item["new"])
    document = item.get("document")
    if not isinstance(document, dict):
        raise LaunchError("Mixed-recovery gap reservation is invalid.")
    if destination.exists():
        if not _document_matches(destination, document):
            raise LaunchError(
                f"Foreign tombstone occupies recovery destination {destination}."
            )
    else:
        written = _write_identity_tombstone(paths, document)
        if written != destination or not _document_matches(destination, document):
            raise LaunchError(f"Gap reservation verification failed: {destination}.")
    item["status"] = "complete"


def _relation_fingerprint_is_allowed(
    paths: TaskledgerStoragePaths,
    journal: dict[str, object],
    rename: dict[str, object],
) -> bool:
    from taskledger.storage.task_directory_journal import _journal_list

    root = str(rename["new"])
    relations = [
        item
        for item in _journal_list(journal, "relation_backfills")
        if str(item["path"]).startswith(f"{root}/")
    ]
    if not relations:
        return False
    _verify_relation_owner(
        paths,
        journal,
        rename,
        root,
        str(rename["old"]),
        relations,
        native=False,
    )
    return True


def _apply_task_rename(
    paths: TaskledgerStoragePaths,
    journal: dict[str, object],
    item: dict[str, object],
) -> None:
    source = paths.ledger_dir / str(item["old"])
    destination = paths.ledger_dir / str(item["new"])
    if source.exists() and destination.exists():
        raise LaunchError(f"Both task rename paths exist: {source} and {destination}.")
    if source.exists():
        if _path_fingerprint(source) != item["source_fingerprint"]:
            raise LaunchError(
                f"Task source changed after review: {source}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)
    elif not destination.is_dir():
        raise LaunchError(
            f"Both task rename paths are missing: {source} and {destination}."
        )
    current_fingerprint = _path_fingerprint(destination)
    if current_fingerprint != item[
        "source_fingerprint"
    ] and not _relation_fingerprint_is_allowed(paths, journal, item):
        raise LaunchError(
            f"Task destination changed during recovery: {destination}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    item["status"] = "complete"
    item["applied_fingerprint"] = current_fingerprint


def _apply_relation_backfill(
    paths: TaskledgerStoragePaths,
    journal: dict[str, object],
    item: dict[str, object],
) -> None:
    path = paths.ledger_dir / str(item["path"])
    values = item.get("values")
    if not isinstance(values, dict):
        raise LaunchError("Mixed-recovery relation values are invalid.")
    if not path.is_file():
        raise LaunchError(f"Mixed-recovery relation source is missing: {path}.")
    current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    if current_hash == item["expected_sha256"]:
        item["status"] = "complete"
        return
    if current_hash != item["source_sha256"]:
        raise LaunchError(
            f"Mixed-recovery relation source changed: {path}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    metadata, body = read_markdown_front_matter(path)
    for field, value in values.items():
        metadata[str(field)] = value
    write_markdown_front_matter(path, metadata, body)
    if hashlib.sha256(path.read_bytes()).hexdigest() != item["expected_sha256"]:
        raise LaunchError(f"Mixed-recovery relation verification failed: {path}.")
    item["status"] = "complete"


def _update_task_fingerprints(
    paths: TaskledgerStoragePaths,
    journal: dict[str, object],
    relation: dict[str, object],
) -> None:
    from taskledger.storage.task_directory_journal import _journal_list

    relative = str(relation["path"])
    for rename in _journal_list(journal, "task_renames"):
        root = str(rename["new"])
        if relative == root or relative.startswith(f"{root}/"):
            rename["applied_fingerprint"] = _path_fingerprint(paths.ledger_dir / root)
            return


def _reallocation_edits(item: dict[str, object]) -> list[dict[str, object]]:
    encoded = item.get("edited_files_base64")
    if not isinstance(encoded, str):
        raise LaunchError("Mixed-recovery edited-file evidence is invalid.")
    try:
        value = json.loads(base64.b64decode(encoded, validate=True))
    except (ValueError, TypeError) as exc:
        raise LaunchError("Mixed-recovery edited-file evidence is invalid.") from exc
    if not isinstance(value, list) or not all(isinstance(edit, dict) for edit in value):
        raise LaunchError("Mixed-recovery edited-file evidence is invalid.")
    return value


def _reallocation_edit_mode(edit: dict[str, object]) -> int:
    mode = edit.get("mode")
    if isinstance(mode, bool) or not isinstance(mode, int):
        raise LaunchError("Mixed-recovery edited-file mode is invalid.")
    return mode


def _apply_reallocation_metadata(
    paths: TaskledgerStoragePaths, item: dict[str, object]
) -> Path:
    source = paths.ledger_dir / str(item["old"])
    destination = paths.ledger_dir / str(item["new"])
    if source.exists() and destination.exists():
        raise LaunchError(f"Both reallocation paths exist: {source}, {destination}.")
    root = source if source.exists() else destination
    if not root.is_dir():
        raise LaunchError(f"Reallocation task bundle is missing: {root}.")
    edits = _reallocation_edits(item)
    expected_hashes: dict[str, str] = {}
    for edit in edits:
        relative = str(edit["path"])
        path = root / relative
        expected_hash = str(edit["expected_sha256"])
        expected_hashes[relative] = expected_hash
        expected_bytes = base64.b64decode(
            str(edit["expected_contents_base64"]), validate=True
        )
        if not path.is_file() or path.is_symlink():
            raise LaunchError(f"Reallocation metadata file is missing: {path}.")
        current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if current_hash == edit["source_sha256"]:
            atomic_write_text(path, expected_bytes.decode("utf-8"))
        elif current_hash != expected_hash:
            raise LaunchError(
                f"Reallocation metadata changed after review: {path}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        path.chmod(_reallocation_edit_mode(edit))
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
            raise LaunchError(f"Reallocation metadata verification failed: {path}.")
        edit["status"] = "complete"
    item["edited_files_base64"] = base64.b64encode(
        json.dumps(edits, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    expected_fingerprint = item.get("edited_fingerprint")
    actual_fingerprint = _path_fingerprint(
        root, relation_content_hashes=expected_hashes
    )
    if actual_fingerprint != expected_fingerprint:
        raise LaunchError(
            f"Reallocated task bundle changed while applying metadata: {root}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    return root


def _move_reallocated_bundle(
    paths: TaskledgerStoragePaths, item: dict[str, object]
) -> Path:
    source = paths.ledger_dir / str(item["old"])
    destination = paths.ledger_dir / str(item["new"])
    if source.exists() and destination.exists():
        raise LaunchError(f"Both reallocation paths exist: {source}, {destination}.")
    if source.is_dir():
        if _path_fingerprint(source) != item.get("edited_fingerprint"):
            raise LaunchError(
                f"Reallocation source changed before move: {source}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        if destination.exists() or destination.is_symlink():
            raise LaunchError(f"Recovery destination already exists: {destination}.")
        source.rename(destination)
    elif not destination.is_dir():
        raise LaunchError(f"Reallocation source and destination are missing: {source}.")
    if _path_fingerprint(destination) != item.get("edited_fingerprint"):
        raise LaunchError(
            f"Reallocation destination changed during move: {destination}.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    item["applied_fingerprint"] = item["edited_fingerprint"]
    return destination


def _apply_journal(
    paths: TaskledgerStoragePaths,
    journal_path: Path,
    journal: dict[str, object],
) -> None:
    from taskledger.storage.task_directory_journal import _journal_list, _write_journal
    from taskledger.storage.task_directory_migration import (
        _mark_and_rebuild_indexes,
        _validate_migrated_storage,
    )

    _verify_untouched_sources(paths, journal)
    if journal.get("schema_version") == 3:
        for item in _journal_list(journal, "task_reallocations"):
            _apply_reallocation_metadata(paths, item)
            item["status"] = "identity_metadata_written"
            _write_journal(journal_path, journal)
            _move_reallocated_bundle(paths, item)
            item["status"] = "bundle_moved"
            _write_journal(journal_path, journal)
            item["status"] = "complete"
            _write_journal(journal_path, journal)
    for item in _journal_list(journal, "tombstone_conversions"):
        _apply_tombstone_conversion(paths, item)
        _write_journal(journal_path, journal)
    for item in _journal_list(journal, "reservation_creates"):
        _apply_reservation(paths, item)
        _write_journal(journal_path, journal)
    for item in _journal_list(journal, "task_renames"):
        _apply_task_rename(paths, journal, item)
        _write_journal(journal_path, journal)
    for item in _journal_list(journal, "relation_backfills"):
        _apply_relation_backfill(paths, journal, item)
        _update_task_fingerprints(paths, journal, item)
        _write_journal(journal_path, journal)

    _mark_and_rebuild_indexes(paths)
    _validate_migrated_storage(paths, require_relation_uuids=True)
    after = _inventory_snapshot(paths)
    expected = (
        _journal_inventory(journal, "inventory_after")
        if journal.get("schema_version") == 3
        else _journal_inventory(journal)
    )
    if after != expected:
        raise LaunchError(
            "Mixed-layout recovery changed the ordered task identity inventory.",
            code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
            details={
                "before": [list(row) for row in expected],
                "after": [list(row) for row in after],
            },
        )
    if journal.get("schema_version") == 3:
        from taskledger.storage.event_identity_history import (
            persist_event_attribution_history,
        )
        from taskledger.timeutils import utc_now_iso

        _verify_untouched_sources(paths, journal)
        if not isinstance(journal.get("completed_at"), str):
            journal["completed_at"] = utc_now_iso()
            _write_journal(journal_path, journal)
        persist_event_attribution_history(paths, journal)
    else:
        from taskledger.timeutils import utc_now_iso

        journal["completed_at"] = utc_now_iso()
    journal["status"] = "complete"
    _write_journal(journal_path, journal)


def _restore_relations(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    from taskledger.storage.task_directory_journal import _journal_list

    for item in reversed(_journal_list(journal, "relation_backfills")):
        encoded = item["original_contents_base64"]
        original = base64.b64decode(str(encoded), validate=True)
        final_path = paths.ledger_dir / str(item["path"])
        rollback_path = paths.ledger_dir / str(item["rollback_path"])
        path = final_path if final_path.exists() else rollback_path
        if not path.is_file():
            raise LaunchError(f"Cannot restore missing relation source {path}.")
        current = path.read_bytes()
        digest = hashlib.sha256(current).hexdigest()
        if digest == item["source_sha256"]:
            continue
        if digest != item["expected_sha256"]:
            raise LaunchError(f"Cannot restore changed relation source {path}.")
        atomic_write_text(path, original.decode("utf-8"))
        if path.read_bytes() != original:
            raise LaunchError(f"Relation rollback did not restore exact bytes: {path}.")


def _rollback_reallocation(
    paths: TaskledgerStoragePaths, item: dict[str, object]
) -> None:
    source = paths.ledger_dir / str(item["old"])
    destination = paths.ledger_dir / str(item["new"])
    if source.is_symlink() or destination.is_symlink():
        raise LaunchError("Reallocation rollback refuses symlink task paths.")
    if source.exists() and destination.exists():
        raise LaunchError(f"Both reallocation paths exist: {source}, {destination}.")
    root = source if source.exists() else destination
    if not root.is_dir():
        raise LaunchError(f"Reallocation bundle is missing during rollback: {root}.")
    for edit in reversed(_reallocation_edits(item)):
        path = root / str(edit["path"])
        original = base64.b64decode(
            str(edit["original_contents_base64"]), validate=True
        )
        current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if current_hash == edit["expected_sha256"]:
            atomic_write_text(path, original.decode("utf-8"))
        elif current_hash != edit["source_sha256"]:
            raise LaunchError(f"Cannot restore changed reallocation metadata: {path}.")
        path.chmod(_reallocation_edit_mode(edit))
        if path.read_bytes() != original:
            raise LaunchError(
                f"Reallocation rollback did not restore exact bytes: {path}."
            )
    if _path_fingerprint(root) != item.get("source_fingerprint"):
        raise LaunchError(f"Reallocation rollback did not restore bundle: {root}.")
    if root == destination:
        if source.exists() or source.is_symlink():
            raise LaunchError(f"Cannot restore occupied reallocation source: {source}.")
        destination.rename(source)
    if _path_fingerprint(source) != item.get("source_fingerprint"):
        raise LaunchError(f"Reallocation rollback did not restore bundle: {source}.")


def _restore_predecessor_receipt(
    paths: TaskledgerStoragePaths,
    journal_path: Path,
    journal: dict[str, object],
) -> None:
    prior = journal.get("prior_receipt")
    if not isinstance(prior, dict):
        raise LaunchError("Mixed-recovery predecessor receipt is invalid.")
    encoded = prior.get("contents_base64")
    archive_relative = prior.get("archive_path")
    if not isinstance(encoded, str) or not isinstance(archive_relative, str):
        raise LaunchError("Mixed-recovery predecessor receipt archive is invalid.")
    predecessor = base64.b64decode(encoded, validate=True)
    predecessor_archive = paths.ledger_dir / archive_relative
    predecessor_recovery_root = paths.ledger_dir / "_recovery"
    for directory in (predecessor_recovery_root, predecessor_archive.parent):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise LaunchError(
                f"Unsafe predecessor receipt archive directory: {directory}."
            )
    if (
        predecessor_archive.is_symlink()
        or not predecessor_archive.is_file()
        or predecessor_archive.read_bytes() != predecessor
    ):
        raise LaunchError("Archived predecessor receipt does not match the journal.")
    transaction_archive = (
        paths.ledger_dir
        / "_recovery"
        / "mixed-layout-journals"
        / f"{journal['transaction_id']}.json"
    )
    recovery_root = paths.ledger_dir / "_recovery"
    for directory in (recovery_root, transaction_archive.parent):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise LaunchError(
                f"Unsafe recovery journal archive directory: {directory}."
            )
    transaction_archive.parent.mkdir(parents=True, exist_ok=True)
    archived_journal = dict(journal)
    archived_journal["status"] = "rolled_back"
    archived_journal["rollback_errors"] = []
    archive_contents = (
        json.dumps(archived_journal, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    if transaction_archive.is_symlink():
        raise LaunchError(
            f"Recovery journal archive is a symlink: {transaction_archive}."
        )
    if transaction_archive.exists():
        if not transaction_archive.is_file():
            raise LaunchError(
                f"Recovery journal archive is not a file: {transaction_archive}."
            )
        from taskledger.storage.task_directory_journal import _read_journal

        existing_archive = _read_journal(transaction_archive)
        comparable_archive = dict(archived_journal)
        comparable_archive.pop("last_rollback_reason", None)
        if existing_archive is not None:
            existing_archive.pop("last_rollback_reason", None)
        if existing_archive != comparable_archive:
            raise LaunchError(
                f"Recovery journal archive conflicts: {transaction_archive}."
            )
    else:
        atomic_create_text(transaction_archive, archive_contents.decode("utf-8"))
    atomic_write_text(journal_path, predecessor.decode("utf-8"))
    if journal_path.read_bytes() != predecessor:
        raise LaunchError("Predecessor migration receipt restoration failed.")


def _rollback_completed_receipt_reallocation(
    paths: TaskledgerStoragePaths,
    journal_path: Path,
    journal: dict[str, object],
) -> None:
    from taskledger.storage.event_identity_history import (
        remove_event_attribution_history,
    )
    from taskledger.storage.task_directory_journal import _journal_list, _write_journal
    from taskledger.storage.task_directory_migration import _mark_indexes_dirty
    from taskledger.storage.task_identity import simulate_task_identity_inventory

    _verify_untouched_sources(paths, journal)
    actions = _journal_list(journal, "task_reallocations")
    for item in reversed(actions):
        _rollback_reallocation(paths, item)
    candidates = tuple(paths.ledger_dir / str(item["old"]) for item in actions)
    stable_inventory = simulate_task_identity_inventory(
        paths, excluded_paths=candidates, reallocated=()
    )
    stable_snapshot = tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in stable_inventory.entries
    )
    if stable_snapshot != _journal_inventory(journal):
        raise LaunchError(
            "Reallocation rollback did not restore the stable identity inventory.",
            code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
        )
    source_fingerprint, _ = _storage_fingerprints(paths)
    if source_fingerprint != journal.get("source_fingerprint"):
        raise LaunchError(
            "Reallocation rollback did not restore the exact source fingerprint.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    _mark_indexes_dirty(paths)
    journal["status"] = "rollback_in_progress"
    journal["rollback_errors"] = []
    _write_journal(journal_path, journal)
    remove_event_attribution_history(paths, journal)
    _restore_predecessor_receipt(paths, journal_path, journal)
    journal["status"] = "rolled_back"


def _rollback_journal(
    paths: TaskledgerStoragePaths,
    journal_path: Path,
    journal: dict[str, object],
) -> None:
    from taskledger.storage.task_directory_journal import _journal_list, _write_journal
    from taskledger.storage.task_directory_migration import _mark_and_rebuild_indexes

    journal["status"] = "rollback_in_progress"
    _write_journal(journal_path, journal)
    if journal.get("schema_version") == 3:
        _rollback_completed_receipt_reallocation(paths, journal_path, journal)
        return
    _verify_untouched_sources(paths, journal)
    _restore_relations(paths, journal)
    for item in reversed(_journal_list(journal, "task_renames")):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if destination.exists() and not source.exists():
            if _path_fingerprint(destination) != item["source_fingerprint"]:
                raise LaunchError(
                    f"Cannot roll back changed task directory {destination}."
                )
            destination.rename(source)
        elif source.is_dir() and not destination.exists():
            if _path_fingerprint(source) != item["source_fingerprint"]:
                raise LaunchError(f"Cannot verify restored task directory {source}.")
        else:
            raise LaunchError(
                f"Cannot safely roll back task paths {source} and {destination}."
            )

    for item in reversed(_journal_list(journal, "tombstone_conversions")):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        document = item["document"]
        original = base64.b64decode(
            str(item["original_contents_base64"]), validate=True
        )
        if destination.exists():
            if not isinstance(document, dict) or not _document_matches(
                destination, document
            ):
                raise LaunchError(f"Cannot remove foreign tombstone {destination}.")
            destination.unlink()
        if source.exists():
            if source.read_bytes() != original:
                raise LaunchError(f"Cannot restore changed legacy tombstone {source}.")
        else:
            atomic_create_text(source, original.decode("utf-8"))

    for item in reversed(_journal_list(journal, "reservation_creates")):
        destination = paths.ledger_dir / str(item["new"])
        document = item["document"]
        if destination.exists():
            if not isinstance(document, dict) or not _document_matches(
                destination, document
            ):
                raise LaunchError(f"Cannot remove foreign gap tombstone {destination}.")
            destination.unlink()

    if _inventory_snapshot(paths) != _journal_inventory(journal):
        raise LaunchError(
            "Mixed-layout rollback did not restore the original task identity "
            "inventory.",
            code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
        )
    _mark_and_rebuild_indexes(paths)
    _verify_untouched_sources(paths, journal)
    journal["status"] = "rolled_back"
    journal["rollback_errors"] = []
    _write_journal(journal_path, journal)


def _load_journal(paths: TaskledgerStoragePaths) -> tuple[Path, dict[str, object]]:
    from taskledger.storage.task_directory_journal import _read_journal

    path = _journal_path(paths)
    if path.is_symlink():
        raise LaunchError(f"Mixed-recovery journal is a symlink: {path}.")
    journal = _read_journal(path)
    if journal is None or journal.get("mode") != "mixed_reconciliation":
        raise LaunchError(f"No mixed-layout recovery journal exists at {path}.")
    return path, journal


def _archive_rolled_back_journal(
    paths: TaskledgerStoragePaths, journal_path: Path, journal: dict[str, object]
) -> None:
    transaction_id = str(journal["transaction_id"])
    archive = (
        paths.ledger_dir
        / "_recovery"
        / "mixed-layout-journals"
        / f"{transaction_id}.json"
    )
    if archive.exists() or archive.is_symlink():
        raise LaunchError(f"Mixed-recovery journal archive already exists: {archive}.")
    archive.parent.mkdir(parents=True, exist_ok=True)
    journal_path.rename(archive)


def apply_mixed_layout_recovery(
    paths: TaskledgerStoragePaths, *, plan_id: str, reason: str
) -> dict[str, object]:
    from taskledger.storage.task_directory_journal import _read_journal, _write_journal

    if not reason.strip():
        raise LaunchError("Mixed-layout recovery requires a non-empty reason.")
    with _recovery_locks(paths):
        journal_path = _journal_path(paths)
        if journal_path.is_symlink():
            raise LaunchError(f"Mixed-recovery journal is a symlink: {journal_path}.")
        existing = _read_journal(journal_path)
        plan = plan_mixed_layout_recovery(paths)
        if existing is not None and existing.get("status") != "rolled_back":
            completed_receipt_reallocation = (
                existing.get("schema_version") == 1
                and existing.get("status") == "complete"
                and plan.recovery_mode == "completed_receipt_reallocation"
            )
            if not completed_receipt_reallocation:
                raise LaunchError(
                    "A migration journal already exists; "
                    "resume or roll it back explicitly."
                )
        if not plan.apply_safe:
            raise LaunchError(
                "Mixed-layout recovery proof is blocked.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                details={"blockers": list(plan.blockers)},
            )
        if plan.plan_id != plan_id:
            raise _plan_changed(plan_id, plan.plan_id)
        journal = _prepare_journal(paths, plan, reason)
        if journal.get("schema_version") == 3:
            _archive_predecessor_receipt(paths, journal)
        elif existing is not None:
            _archive_rolled_back_journal(paths, journal_path, existing)
        _write_journal(journal_path, journal)
        try:
            _apply_journal(paths, journal_path, journal)
        except Exception as exc:
            try:
                _rollback_journal(paths, journal_path, journal)
            except Exception as rollback_exc:  # noqa: BLE001
                journal["status"] = "rollback_incomplete"
                journal["rollback_errors"] = [str(rollback_exc)]
                _write_journal(journal_path, journal)
                raise LaunchError(
                    "Mixed-layout recovery failed and automatic "
                    "rollback is incomplete; "
                    f"inspect {journal_path}: {rollback_exc}.",
                    code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                ) from exc
            if isinstance(exc, LaunchError):
                raise
            raise LaunchError(f"Mixed-layout recovery failed: {exc}") from exc
        return {
            "status": journal["status"],
            "plan_id": journal["plan_id"],
            "transaction_id": journal["transaction_id"],
            "journal_path": str(journal_path),
            "inventory_before": journal["inventory_before"],
        }


def resume_mixed_layout_recovery(
    paths: TaskledgerStoragePaths, *, plan_id: str, reason: str
) -> dict[str, object]:
    from taskledger.storage.task_directory_journal import _write_journal

    if not reason.strip():
        raise LaunchError("Mixed-layout recovery resume requires a reason.")
    with _recovery_locks(paths):
        journal_path, journal = _load_journal(paths)
        if journal.get("plan_id") != plan_id:
            raise _plan_changed(plan_id, str(journal.get("plan_id")))
        if journal.get("status") != "prepared":
            raise LaunchError("Only a prepared mixed-layout journal can be resumed.")
        journal["last_resume_reason"] = reason.strip()
        journal["last_resumed_at"] = utc_now_iso()
        _write_journal(journal_path, journal)
        try:
            _apply_journal(paths, journal_path, journal)
        except Exception as exc:
            try:
                _rollback_journal(paths, journal_path, journal)
            except Exception as rollback_exc:  # noqa: BLE001
                journal["status"] = "rollback_incomplete"
                journal["rollback_errors"] = [str(rollback_exc)]
                _write_journal(journal_path, journal)
                raise LaunchError(
                    "Mixed-layout recovery resume failed and rollback "
                    "is incomplete; "
                    f"inspect {journal_path}: {rollback_exc}.",
                    code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                ) from exc
            if isinstance(exc, LaunchError):
                raise
            raise LaunchError(f"Mixed-layout recovery resume failed: {exc}") from exc
        return {
            "status": journal["status"],
            "plan_id": journal["plan_id"],
            "transaction_id": journal["transaction_id"],
            "journal_path": str(journal_path),
        }


def rollback_mixed_layout_recovery(
    paths: TaskledgerStoragePaths, *, plan_id: str, reason: str
) -> dict[str, object]:
    from taskledger.storage.task_directory_journal import _write_journal

    if not reason.strip():
        raise LaunchError("Mixed-layout recovery rollback requires a reason.")
    with _recovery_locks(paths):
        journal_path, journal = _load_journal(paths)
        if journal.get("plan_id") != plan_id:
            raise _plan_changed(plan_id, str(journal.get("plan_id")))
        if journal.get("status") not in {
            "prepared",
            "rollback_incomplete",
            "rollback_in_progress",
        }:
            raise LaunchError(
                "Only an incomplete mixed-layout journal can be rolled back."
            )
        journal["last_rollback_reason"] = reason.strip()
        try:
            _rollback_journal(paths, journal_path, journal)
        except Exception as exc:
            journal["status"] = "rollback_incomplete"
            journal["rollback_errors"] = [str(exc)]
            _write_journal(journal_path, journal)
            raise LaunchError(
                f"Mixed-layout rollback is incomplete; inspect {journal_path}: {exc}.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            ) from exc
        return {
            "status": journal["status"],
            "plan_id": journal["plan_id"],
            "transaction_id": journal["transaction_id"],
            "journal_path": str(journal_path),
        }


def _verify_completed_reallocations(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    prior = journal.get("prior_receipt")
    if not isinstance(prior, dict):
        raise LaunchError("Completed reallocation lacks its predecessor receipt.")
    encoded = prior.get("contents_base64")
    archive_path = prior.get("archive_path")
    if not isinstance(encoded, str) or not isinstance(archive_path, str):
        raise LaunchError("Completed reallocation predecessor evidence is invalid.")
    predecessor = base64.b64decode(encoded, validate=True)
    archived_path = paths.ledger_dir / archive_path
    if not archived_path.is_file() or archived_path.read_bytes() != predecessor:
        raise LaunchError(
            "Completed reallocation predecessor archive is missing or changed."
        )
    from taskledger.storage.task_directory_journal import _journal_list

    for item in _journal_list(journal, "task_reallocations"):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if source.exists() or source.is_symlink() or not destination.is_dir():
            raise LaunchError(
                f"Completed reallocation paths disagree: {source}, {destination}."
            )
        if _path_fingerprint(destination) != item.get("edited_fingerprint"):
            raise LaunchError(f"Completed reallocation bundle differs: {destination}.")
        for edit in _reallocation_edits(item):
            path = destination / str(edit["path"])
            if not _source_hash_matches(path, edit.get("expected_sha256")):
                raise LaunchError(f"Completed reallocation metadata differs: {path}.")
        task_path = destination / "task.md"
        metadata, _ = read_markdown_front_matter(task_path)
        if (
            metadata.get("object_type") != "task"
            or metadata.get("task_uuid") != item.get("task_uuid")
            or metadata.get("id") != item.get("task_id")
            or metadata.get("legacy_task_id") is not None
        ):
            raise LaunchError(f"Completed reallocation identity differs: {task_path}.")
    from taskledger.storage.event_identity_history import (
        validate_completed_event_attribution_history,
    )

    validate_completed_event_attribution_history(paths, journal)


def validate_completed_mixed_recovery(
    paths: TaskledgerStoragePaths, journal: dict[str, object]
) -> None:
    from taskledger.storage.task_directory_journal import _journal_list
    from taskledger.storage.task_directory_migration import _validate_migrated_storage

    if journal.get("status") != "complete":
        raise LaunchError("Mixed-layout migration journal is not complete.")
    _verify_untouched_sources(paths, journal)
    if journal.get("schema_version") == 3:
        _verify_completed_reallocations(paths, journal)
    for item in _journal_list(journal, "task_renames"):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        if source.exists() or not destination.is_dir():
            raise LaunchError(f"Completed mixed recovery disagrees with {source}.")
    for item in _journal_list(journal, "tombstone_conversions"):
        source = paths.ledger_dir / str(item["old"])
        destination = paths.ledger_dir / str(item["new"])
        document = item.get("document")
        if (
            source.exists()
            or not isinstance(document, dict)
            or not _document_matches(destination, document)
        ):
            raise LaunchError(f"Completed mixed recovery disagrees with {source}.")
    for item in _journal_list(journal, "reservation_creates"):
        destination = paths.ledger_dir / str(item["new"])
        document = item.get("document")
        if not isinstance(document, dict) or not _document_matches(
            destination, document
        ):
            raise LaunchError(f"Completed mixed recovery disagrees with {destination}.")
    for item in _journal_list(journal, "relation_backfills"):
        path = paths.ledger_dir / str(item["path"])
        if not _source_hash_matches(path, item.get("expected_sha256")):
            raise LaunchError(f"Completed mixed recovery relation differs: {path}.")
    _validate_migrated_storage(paths, require_relation_uuids=True)
    current_snapshot = _inventory_snapshot(paths)
    if journal.get("schema_version") == 3:
        if current_snapshot != _journal_inventory(journal, "inventory_after"):
            raise LaunchError(
                "Completed reallocation differs from its final identity inventory.",
                code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
            )
        return
    current_identities = {
        (task_id, task_uuid, legacy_task_id)
        for task_id, task_uuid, _state, legacy_task_id in current_snapshot
    }
    original_identities = {
        (task_id, task_uuid, legacy_task_id)
        for task_id, task_uuid, _state, legacy_task_id in _journal_inventory(journal)
    }
    if not original_identities.issubset(current_identities):
        raise LaunchError(
            "Completed mixed recovery lost a task identity from its inventory.",
            code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
        )
