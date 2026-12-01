"""Read-only proof planning for safe recovery of mixed task-directory layouts."""

from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from taskledger.domain.models import TaskRecord
from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError
from taskledger.ids import TASK_ID_FORMAT
from taskledger.storage.frontmatter import read_markdown_front_matter
from taskledger.storage.task_identity import (
    LEGACY_UUID7_EPOCH_MS,
    TASK_IDENTITY_CONFLICT,
    TaskIdentity,
    TaskIdentityInventory,
    deterministic_reallocated_task_uuid,
    inspect_legacy_tombstone_drift,
    inspect_task_identity_conflicts,
    scan_task_identity_inventory,
    simulate_task_identity_inventory,
)

if TYPE_CHECKING:
    from taskledger.storage.task_store import TaskledgerStoragePaths


@dataclass(frozen=True, slots=True)
class MixedLayoutRecoveryPlan:
    ledger_ref: str
    apply_safe: bool
    blockers: tuple[dict[str, object], ...]
    task_renames: tuple[dict[str, object], ...]
    preexisting_uuid_sources: tuple[dict[str, object], ...]
    tombstone_conversions: tuple[dict[str, object], ...]
    reservation_creates: tuple[dict[str, object], ...]
    relation_backfills: tuple[dict[str, object], ...]
    inventory_before: tuple[tuple[str, str, str, str | None], ...]
    inventory_fingerprint: str | None
    source_fingerprint: str | None
    source_fingerprints: tuple[dict[str, str], ...]

    task_reallocations: tuple[dict[str, object], ...] = ()
    event_attributions: tuple[dict[str, object], ...] = ()
    active_references: tuple[dict[str, object], ...] = ()
    relationship_references: tuple[dict[str, object], ...] = ()
    inventory_after: tuple[tuple[str, str, str, str | None], ...] = ()
    prior_receipt: dict[str, object] | None = None
    recovery_mode: str | None = None

    @property
    def proof_status(self) -> str:
        return "proven" if self.apply_safe else "blocked"

    def _plan_payload(self) -> dict[str, object]:
        actions: list[dict[str, object]] = []
        actions.extend(
            {"action": "rename_task_directory", **item} for item in self.task_renames
        )
        actions.extend(
            {"action": "canonicalize_tombstone", **item}
            for item in self.tombstone_conversions
        )
        actions.extend(
            {"action": "create_gap_reservation", **item}
            for item in self.reservation_creates
        )
        actions.extend(
            {"action": "backfill_relation_uuid", **item}
            for item in self.relation_backfills
        )
        actions.extend(
            {"action": "reallocate_task_identity", **item}
            for item in self.task_reallocations
        )
        return {
            "ledger_ref": self.ledger_ref,
            "recovery_kind": "mixed_journal_synthesis",
            "proof_status": self.proof_status,
            "apply_safe": self.apply_safe,
            "blockers": list(self.blockers),
            "actions": actions,
            "task_renames": list(self.task_renames),
            "preexisting_uuid_sources": list(self.preexisting_uuid_sources),
            "tombstone_conversions": list(self.tombstone_conversions),
            "reservation_creates": list(self.reservation_creates),
            "relation_backfills": list(self.relation_backfills),
            "task_reallocations": list(self.task_reallocations),
            "event_attributions": list(self.event_attributions),
            "active_references": list(self.active_references),
            "relationship_references": list(self.relationship_references),
            "inventory_before": [list(row) for row in self.inventory_before],
            "inventory_stable_before": [list(row) for row in self.inventory_before],
            "inventory_after": [list(row) for row in self.inventory_after],
            "inventory_fingerprint": self.inventory_fingerprint,
            "source_fingerprint": self.source_fingerprint,
            "source_fingerprints": list(self.source_fingerprints),
            "prior_receipt": self.prior_receipt,
            "recovery_mode": self.recovery_mode,
        }

    @property
    def plan_id(self) -> str:
        encoded = json.dumps(
            self._plan_payload(), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, object]:
        return {**self._plan_payload(), "plan_id": self.plan_id}


def _path_fingerprint(
    path: Path,
    *,
    mutable_relation_paths: frozenset[str] = frozenset(),
    relation_content_hashes: dict[str, str] | None = None,
) -> str:
    if path.is_symlink():
        raise LaunchError(f"Mixed-layout recovery refuses symlink: {path}.")
    if not path.exists():
        return hashlib.sha256(b"missing").hexdigest()

    digest = hashlib.sha256()
    pending = [path]
    while pending:
        current = pending.pop()
        before = current.lstat()
        if stat.S_ISLNK(before.st_mode):
            raise LaunchError(f"Mixed-layout recovery refuses symlink: {current}.")
        relative = "." if current == path else current.relative_to(path).as_posix()
        if stat.S_ISDIR(before.st_mode):
            digest.update(f"dir\0{relative}\0{before.st_mode & 0o777}\n".encode())
            pending.extend(
                sorted(current.iterdir(), key=lambda entry: entry.name, reverse=True)
            )
        elif stat.S_ISREG(before.st_mode):
            contents = current.read_bytes()
            after = current.lstat()
            if (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_mode,
            ) != (
                after.st_dev,
                after.st_ino,
                after.st_size,
                after.st_mtime_ns,
                after.st_mode,
            ):
                raise LaunchError(
                    f"Mixed-layout recovery source changed while fingerprinting: "
                    f"{current}."
                )
            if (
                relation_content_hashes is not None
                and relative in relation_content_hashes
            ):
                file_hash = relation_content_hashes[relative]
            elif relative in mutable_relation_paths:
                file_hash = "planned-relation-mutation"
            else:
                file_hash = hashlib.sha256(contents).hexdigest()
            digest.update(
                f"file\0{relative}\0{before.st_mode & 0o777}\0{file_hash}\n".encode()
            )
        else:
            raise LaunchError(f"Mixed-layout recovery refuses special file: {current}.")
    return digest.hexdigest()


def _storage_fingerprints(
    paths: TaskledgerStoragePaths,
) -> tuple[str, dict[str, str]]:
    fingerprints: dict[str, str] = {}
    for root in (paths.tasks_dir, paths.ledger_dir / "tombstones"):
        if root.exists() and not root.is_dir():
            raise LaunchError(f"Mixed-layout recovery path is not a directory: {root}.")
        relative_root = root.relative_to(paths.ledger_dir).as_posix()
        fingerprints[relative_root] = _path_fingerprint(root)
        if root.is_dir():
            for entry in sorted(root.iterdir(), key=lambda item: item.name):
                relative = entry.relative_to(paths.ledger_dir).as_posix()
                fingerprints[relative] = _path_fingerprint(entry)
    fingerprints["ledger_manifest"] = _path_fingerprint(
        paths.workspace_root / ".ledger" / "ledger.toml"
    )
    fingerprints["storage_meta"] = _path_fingerprint(
        paths.taskledger_root / "storage.yaml"
    )
    encoded = json.dumps(fingerprints, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest(), fingerprints


def _blocker(error: LaunchError) -> dict[str, object]:
    details = json.loads(json.dumps(error.details, default=str))
    return {"code": error.code, "message": str(error), "details": details}


def _relation_backfill_actions(
    paths: TaskledgerStoragePaths,
    updates: list[dict[str, object]],
) -> list[dict[str, object]]:
    actions: list[dict[str, object]] = []
    for update in updates:
        path = update["path"]
        original_bytes = update["original_bytes"]
        fields = update["fields"]
        metadata = update["metadata"]
        if (
            not isinstance(path, Path)
            or not isinstance(original_bytes, bytes)
            or not isinstance(fields, list)
            or not all(isinstance(field, str) for field in fields)
            or not isinstance(metadata, dict)
        ):
            raise LaunchError("Mixed-layout relation proof produced invalid evidence.")
        resolved_values: dict[str, object] = {}
        for field in fields:
            if field not in metadata:
                raise LaunchError(
                    "Mixed-layout relation proof produced invalid evidence."
                )
            resolved_values[field] = metadata[field]
        actions.append(
            {
                "path": path.relative_to(paths.ledger_dir).as_posix(),
                "fields": fields,
                "values": resolved_values,
                "source_sha256": hashlib.sha256(original_bytes).hexdigest(),
            }
        )
    return actions


def _parse_aware_datetime(value: object, *, label: str, blocker_code: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise LaunchError(
                f"{label} is not a valid ISO-8601 timestamp.",
                code=blocker_code,
            ) from exc
    else:
        parsed = None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        raise LaunchError(
            f"{label} must be a timezone-aware ISO-8601 timestamp.",
            code=blocker_code,
        )
    return parsed.astimezone(timezone.utc)


def _inventory_snapshot(
    inventory: TaskIdentityInventory,
) -> tuple[tuple[str, str, str, str | None], ...]:
    return tuple(
        (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
        for entry in inventory.entries
    )


def _collect_completed_reuse_candidate_rows(
    paths: TaskledgerStoragePaths,
    candidates: tuple[dict[str, object], ...],
    receipt_boundary: datetime,
    source_fingerprints: dict[str, str],
) -> list[dict[str, object]]:
    candidate_rows: list[dict[str, object]] = []
    for item in candidates:
        source = item["candidate_path"]
        historical_path = item["historical_path"]
        historical_task_path = item["historical_task_path"]
        if not isinstance(source, Path):
            raise LaunchError("Completed-receipt candidate path is invalid.")
        if not isinstance(historical_path, Path):
            raise LaunchError("Completed-receipt owner path is invalid.")
        if not isinstance(historical_task_path, Path):
            raise LaunchError("Completed-receipt task record path is invalid.")
        task_path = source / "task.md"
        if task_path.is_symlink() or not task_path.is_file():
            raise LaunchError(
                f"Reused task candidate has no regular task.md: {task_path}.",
                code="TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID",
            )
        try:
            metadata, _ = read_markdown_front_matter(task_path)
        except LaunchError as exc:
            raise LaunchError(
                f"Reused task candidate front matter is invalid: {task_path}.",
                code="TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID",
                details={"path": str(task_path)},
            ) from exc
        alias = item["legacy_task_id"]
        if (
            metadata.get("object_type") != "task"
            or metadata.get("id") != alias
            or (
                metadata.get("legacy_task_id") is not None
                and metadata.get("legacy_task_id") != alias
            )
            or metadata.get("task_uuid") is not None
        ):
            raise LaunchError(
                f"Reused task candidate identity metadata is invalid: {task_path}.",
                code="TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID",
                details={"path": str(task_path), "legacy_task_id": alias},
            )
        try:
            task = TaskRecord.from_dict(metadata)
        except (KeyError, TypeError, ValueError, LaunchError) as exc:
            raise LaunchError(
                f"Reused task candidate record is invalid: {task_path}.",
                code="TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID",
                details={"path": str(task_path), "legacy_task_id": alias},
            ) from exc
        candidate_created = _parse_aware_datetime(
            metadata.get("created_at"),
            label=f"Candidate {alias} created_at",
            blocker_code="TASKLEDGER_REUSED_TASK_ID_METADATA_INVALID",
        )
        historical_metadata = item["historical_metadata"]
        if not isinstance(historical_metadata, dict):
            raise LaunchError("Completed receipt historical metadata is invalid.")
        historical_created = _parse_aware_datetime(
            historical_metadata.get("created_at"),
            label=f"Historical owner {alias} created_at",
            blocker_code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        )
        candidate_bytes = task_path.read_bytes()
        historical_bytes = historical_task_path.read_bytes()
        if candidate_bytes == historical_bytes:
            raise LaunchError(
                f"Reused task candidate is byte-identical to historical task {alias}.",
                code="TASKLEDGER_REUSED_TASK_ID_STALE_COPY",
                details={
                    "candidate": str(task_path),
                    "historical_owner": str(historical_task_path),
                },
            )
        if (
            candidate_created <= historical_created
            or candidate_created <= receipt_boundary
        ):
            raise LaunchError(
                f"Reused task candidate {alias} does not postdate its historical owner "
                "and receipt.",
                code="TASKLEDGER_REUSED_TASK_ID_STALE_COPY",
                details={
                    "legacy_task_id": alias,
                    "candidate_created_at": candidate_created.isoformat(),
                    "historical_created_at": historical_created.isoformat(),
                    "receipt_completed_at": receipt_boundary.isoformat(),
                },
            )
        source_relative = source.relative_to(paths.ledger_dir).as_posix()
        candidate_fingerprint = _path_fingerprint(source)
        if source_fingerprints.get(source_relative) != candidate_fingerprint:
            raise LaunchError(
                f"Reused task candidate changed while planning: {source}.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            )
        candidate_rows.append(
            {
                **item,
                "source_relative": source_relative,
                "source_fingerprint": candidate_fingerprint,
                "task_record_sha256": hashlib.sha256(candidate_bytes).hexdigest(),
                "created_at": candidate_created.isoformat(),
                "historical_created_at": historical_created.isoformat(),
                "historical_record_sha256": hashlib.sha256(
                    historical_bytes
                ).hexdigest(),
                "historical_fingerprint": _path_fingerprint(historical_path),
                "historical_slug": historical_metadata.get("slug"),
                "historical_title": historical_metadata.get("title"),
                "slug": task.slug,
                "title": task.title,
                "status_stage": task.status_stage,
            }
        )
    return candidate_rows


def _validate_completed_reuse_conflicts(
    paths: TaskledgerStoragePaths, candidate_rows: list[dict[str, object]]
) -> None:
    conflicts = inspect_task_identity_conflicts(paths)
    expected_conflicts = {str(item["legacy_task_id"]): item for item in candidate_rows}
    seen_expected: set[str] = set()
    for conflict in conflicts:
        identity = conflict.get("identity")
        if conflict.get("identity_kind") != "legacy_task_id" or not isinstance(
            identity, str
        ):
            raise LaunchError(
                "Mixed-layout identity inventory contains collisions outside the "
                "completed-receipt reuse case.",
                code=TASK_IDENTITY_CONFLICT,
                details={"conflicts": list(conflicts)},
            )
        expected = expected_conflicts.get(identity)
        sources = conflict.get("sources")
        if expected is None or not isinstance(sources, list) or len(sources) != 2:
            raise LaunchError(
                "Mixed-layout identity inventory contains an unapproved legacy-ID "
                "collision.",
                code=TASK_IDENTITY_CONFLICT,
                details={"conflict": conflict},
            )
        historical_source = next(
            (
                source
                for source in sources
                if isinstance(source, dict) and source.get("source_kind") == "uuid_task"
            ),
            None,
        )
        candidate_source = next(
            (
                source
                for source in sources
                if isinstance(source, dict)
                and source.get("source_kind") == "legacy_task"
            ),
            None,
        )
        if (
            not isinstance(historical_source, dict)
            or not isinstance(candidate_source, dict)
            or historical_source.get("path") != str(expected["historical_path"])
            or historical_source.get("task_uuid") != expected["task_uuid"]
            or candidate_source.get("path") != str(expected["candidate_path"])
            or candidate_source.get("legacy_task_id") != identity
        ):
            raise LaunchError(
                "Completed-receipt collision lacks one matching historical owner and "
                "one numeric candidate.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                details={"conflict": conflict},
            )
        seen_expected.add(identity)
    if seen_expected != set(expected_conflicts):
        raise LaunchError(
            "Completed-receipt candidates do not produce the expected identity claims.",
            code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
        )


def _allocate_completed_reuse_identities(
    paths: TaskledgerStoragePaths,
    candidate_rows: list[dict[str, object]],
    receipt_sha256: str,
    completed_at: object,
) -> tuple[
    TaskIdentityInventory,
    TaskIdentityInventory,
    tuple[tuple[str, str, str, str | None], ...],
    tuple[tuple[str, str, str, str | None], ...],
    list[dict[str, object]],
]:
    excluded_path_list: list[Path] = []
    for item in candidate_rows:
        candidate_path = item.get("candidate_path")
        if not isinstance(candidate_path, Path):
            raise LaunchError("Completed-receipt candidate path is invalid.")
        excluded_path_list.append(candidate_path)
    excluded_paths = tuple(excluded_path_list)
    base_inventory = simulate_task_identity_inventory(
        paths, excluded_paths=excluded_paths, reallocated=()
    )
    stable_before = _inventory_snapshot(base_inventory)
    max_timestamp_ms = max(
        (entry.task_uuid.int >> 80 for entry in base_inventory.entries), default=0
    )
    ordered_candidates = sorted(
        candidate_rows,
        key=lambda item: (
            TASK_ID_FORMAT.parse_parts(str(item["legacy_task_id"])).number,
            str(item["source_relative"]),
            str(item["source_fingerprint"]),
        ),
    )
    first_timestamp_ms = max(
        max_timestamp_ms + 1,
        LEGACY_UUID7_EPOCH_MS
        + len(base_inventory.entries)
        + len(ordered_candidates)
        + 1,
    )
    allocated: list[tuple[UUID, Path]] = []
    for index, item in enumerate(ordered_candidates, start=1):
        task_uuid = deterministic_reallocated_task_uuid(
            project_uuid=str(paths.project_uuid),
            ledger_ref=paths.ledger_ref,
            source_legacy_task_id=str(item["legacy_task_id"]),
            source_path=str(item["source_relative"]),
            source_fingerprint=str(item["source_fingerprint"]),
            timestamp_ms=first_timestamp_ms + index - 1,
        )
        allocated.append((task_uuid, paths.tasks_dir / str(task_uuid)))

    final_inventory = simulate_task_identity_inventory(
        paths, excluded_paths=excluded_paths, reallocated=allocated
    )
    inventory_after = _inventory_snapshot(final_inventory)
    for entry in base_inventory.entries:
        if final_inventory.by_uuid[entry.task_uuid].task_id != entry.task_id:
            raise LaunchError(
                "Reallocated identity simulation changes a pre-existing "
                "task display ID.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
                details={"task_uuid": str(entry.task_uuid), "before": entry.task_id},
            )
    existing_ids = [
        TASK_ID_FORMAT.parse_parts(entry.task_id).number
        for entry in base_inventory.entries
    ]
    highest_existing_id = max(existing_ids, default=0)
    actions: list[dict[str, object]] = []
    for item, (task_uuid, destination) in zip(
        ordered_candidates, allocated, strict=True
    ):
        identity = final_inventory.by_uuid[task_uuid]
        if identity.number <= highest_existing_id:
            raise LaunchError(
                "New recovery UUID did not sort after every pre-existing identity.",
                code="TASKLEDGER_REUSED_TASK_ID_RECEIPT_MISMATCH",
            )
        actions.append(
            {
                "old": item["old"],
                "old_alias": item["legacy_task_id"],
                "source_fingerprint": item["source_fingerprint"],
                "candidate": {
                    "task_record_sha256": item["task_record_sha256"],
                    "created_at": item["created_at"],
                    "slug": item["slug"],
                    "title": item["title"],
                    "status_stage": item["status_stage"],
                },
                "historical_owner": {
                    "path": str(item["new"]),
                    "task_uuid": item["task_uuid"],
                    "task_id": item["legacy_task_id"],
                    "slug": item["historical_slug"],
                    "title": item["historical_title"],
                    "task_record_sha256": item["historical_record_sha256"],
                    "bundle_fingerprint": item["historical_fingerprint"],
                    "created_at": item["historical_created_at"],
                },
                "proposed": {
                    "path": destination.relative_to(paths.ledger_dir).as_posix(),
                    "task_uuid": str(task_uuid),
                    "task_id": identity.task_id,
                },
                "evidence": {
                    "completed_receipt_sha256": receipt_sha256,
                    "completed_at": completed_at,
                    "distinct_task_record": True,
                    "later_creation_boundary": True,
                },
            }
        )
    return base_inventory, final_inventory, stable_before, inventory_after, actions


def _relationship_reference(
    paths: TaskledgerStoragePaths,
    final_inventory: TaskIdentityInventory,
    reused_aliases: set[str],
    *,
    source_path: Path,
    field: str,
    task_id: str | None,
    task_uuid: str | None,
    bundle_owner: TaskIdentity,
    bundle_alias: str,
    owner_relation: bool = False,
) -> tuple[dict[str, object], dict[str, object] | None]:
    if task_id is None and task_uuid is None:
        raise ValueError("a relationship reference needs an ID or UUID")
    target: TaskIdentity | None = None
    basis: str | None = None
    reason: str | None = None
    if task_uuid is not None:
        try:
            parsed_uuid = UUID(task_uuid)
        except ValueError:
            parsed_uuid = None
        if parsed_uuid is not None and str(parsed_uuid) == task_uuid:
            target = final_inventory.by_uuid.get(parsed_uuid)
        if target is None:
            reason = "explicit task UUID does not identify a proposed live task"
        else:
            basis = "explicit_uuid"
    elif owner_relation and task_id in {bundle_owner.task_id, bundle_alias}:
        target = bundle_owner
        basis = "bundle_owner"
    elif task_id in reused_aliases:
        reason = "ID-only relation names a reused alias with multiple meanings"
    else:
        target = final_inventory.by_task_id.get(task_id or "")
        if target is None:
            reason = "task ID does not identify a proposed task"
        else:
            basis = "unique_legacy_claim"

    decision = "blocked"
    if target is not None and target.state == "live":
        decision = "stable" if task_id == target.task_id else "backfill"
    elif target is not None:
        reason = f"relation target is not live ({target.state})"
        target = None

    row: dict[str, object] = {
        "path": source_path.relative_to(paths.ledger_dir).as_posix(),
        "field": field,
        "stored_task_id": task_id,
        "stored_task_uuid": task_uuid,
        "resolved_task_uuid": str(target.task_uuid) if target is not None else None,
        "resolved_task_id": target.task_id if target is not None else None,
        "decision": decision,
        "basis": basis,
    }
    blocker: dict[str, object] | None = None
    if decision == "blocked":
        row["reason"] = reason or "relationship could not be resolved"
        details: dict[str, object] = {
            "path": row["path"],
            "field": field,
            "task_id": task_id,
            "task_uuid": task_uuid,
            "reason": row["reason"],
        }
        blocker = {
            "code": "TASKLEDGER_REUSED_TASK_ID_RELATION_AMBIGUOUS",
            "message": (
                f"Cannot safely resolve relationship {field} in "
                f"{source_path.relative_to(paths.ledger_dir).as_posix()}."
            ),
            "details": details,
        }
    return row, blocker


def _plan_proposed_relationship_references(
    paths: TaskledgerStoragePaths,
    final_inventory: TaskIdentityInventory,
    reallocations: list[dict[str, object]],
) -> tuple[tuple[dict[str, object], ...], tuple[dict[str, object], ...]]:
    from taskledger.domain.sidecars import DependencyRequirement

    action_by_uuid: dict[str, dict[str, object]] = {}
    candidate_prefixes: set[str] = set()
    aliases: set[str] = set()
    for reallocation in reallocations:
        proposed = reallocation.get("proposed")
        alias = reallocation.get("old_alias")
        if not isinstance(proposed, dict) or not isinstance(alias, str):
            raise LaunchError("Completed-receipt relationship plan is invalid.")
        task_uuid = proposed.get("task_uuid")
        if not isinstance(task_uuid, str):
            raise LaunchError("Completed-receipt relationship plan is invalid.")
        action_by_uuid[task_uuid] = reallocation
        aliases.add(alias)
        old = reallocation.get("old")
        if not isinstance(old, str):
            raise LaunchError("Completed-receipt relationship source is invalid.")
        candidate_prefixes.add(f"{old}/")

    references: list[dict[str, object]] = []
    blockers: list[dict[str, object]] = []
    for owner in sorted(final_inventory.entries, key=lambda item: item.path.as_posix()):
        candidate_action = action_by_uuid.get(str(owner.task_uuid))
        if candidate_action is None:
            bundle_path = owner.path
            bundle_alias = owner.task_id
        else:
            old = candidate_action.get("old")
            alias = candidate_action.get("old_alias")
            if not isinstance(old, str) or not isinstance(alias, str):
                raise LaunchError("Completed-receipt relationship source is invalid.")
            bundle_path = paths.ledger_dir / old
            bundle_alias = alias
        if owner.state != "live" or not (bundle_path / "task.md").is_file():
            continue

        task_path = bundle_path / "task.md"
        task_metadata, _ = read_markdown_front_matter(task_path)
        task = TaskRecord.from_dict(task_metadata)
        if task.parent_task_id is not None or task.parent_task_uuid is not None:
            task_relation, task_blocker = _relationship_reference(
                paths,
                final_inventory,
                aliases,
                source_path=task_path,
                field="parent_task_uuid",
                task_id=task.parent_task_id,
                task_uuid=task.parent_task_uuid,
                bundle_owner=owner,
                bundle_alias=bundle_alias,
            )
            references.append(task_relation)
            if task_blocker is not None:
                blockers.append(task_blocker)

        requirements_dir = bundle_path / "requirements"
        for requirement_path in sorted(requirements_dir.glob("req-*.md")):
            metadata, _ = read_markdown_front_matter(requirement_path)
            requirement = DependencyRequirement.from_dict(metadata)
            if (
                requirement.parent_task_id is not None
                or requirement.parent_task_uuid is not None
            ):
                owner_relation_row, owner_blocker = _relationship_reference(
                    paths,
                    final_inventory,
                    aliases,
                    source_path=requirement_path,
                    field="parent_task_uuid",
                    task_id=requirement.parent_task_id,
                    task_uuid=requirement.parent_task_uuid,
                    bundle_owner=owner,
                    bundle_alias=bundle_alias,
                    owner_relation=True,
                )
                references.append(owner_relation_row)
                if owner_blocker is not None:
                    blockers.append(owner_blocker)
            required_task_id = requirement.required_task_id or requirement.task_id
            required_relation, required_blocker = _relationship_reference(
                paths,
                final_inventory,
                aliases,
                source_path=requirement_path,
                field="required_task_uuid",
                task_id=required_task_id,
                task_uuid=requirement.required_task_uuid,
                bundle_owner=owner,
                bundle_alias=bundle_alias,
            )
            references.append(required_relation)
            if required_blocker is not None:
                blockers.append(required_blocker)

    for row in references:
        if row.get("decision") != "backfill":
            continue
        relative = str(row["path"])
        if any(relative.startswith(prefix) for prefix in candidate_prefixes):
            continue
        row["decision"] = "blocked"
        row["reason"] = (
            "relationship backfill would edit a bundle outside the reallocation"
        )
        blockers.append(
            {
                "code": "TASKLEDGER_REUSED_TASK_ID_RELATION_EDIT_UNSUPPORTED",
                "message": (
                    "Relationship backfill requires an unjournaled "
                    "external bundle edit."
                ),
                "details": {
                    "path": relative,
                    "field": row["field"],
                    "task_id": row.get("stored_task_id"),
                    "task_uuid": row.get("stored_task_uuid"),
                },
            }
        )
    references.sort(key=lambda item: (str(item["path"]), str(item["field"])))

    def blocker_key(item: dict[str, object]) -> tuple[str, str, str]:
        details = item.get("details")
        if not isinstance(details, dict):
            details = {}
        return (
            str(item.get("code")),
            str(details.get("path", "")),
            str(details.get("field", "")),
        )

    blockers.sort(key=blocker_key)
    return tuple(references), tuple(blockers)


def _plan_active_references(
    paths: TaskledgerStoragePaths,
    final_inventory: TaskIdentityInventory,
    reused_aliases: set[str],
) -> tuple[tuple[dict[str, object], ...], tuple[dict[str, object], ...]]:
    from taskledger.storage.task_store import read_active_task_state_raw

    try:
        state = read_active_task_state_raw(paths)
    except LaunchError as exc:
        error_row: dict[str, object] = {
            "path": "active-task",
            "field": "state",
            "decision": "blocked",
            "reason": str(exc),
            "code": exc.code,
        }
        blocker: dict[str, object] = {
            "code": exc.code or "ACTIVE_TASK_STATE_UNREADABLE",
            "message": str(exc),
            "details": {"path": str(paths.active_task_path), "cause_code": exc.code},
        }
        return (error_row,), (blocker,)
    if state is None:
        return (), ()

    source_sha256 = hashlib.sha256(paths.active_task_path.read_bytes()).hexdigest()
    references: list[dict[str, object]] = []
    blockers: list[dict[str, object]] = []
    for field, task_id, task_uuid in (
        ("task_id", state.task_id, state.task_uuid),
        ("previous_task_id", state.previous_task_id, state.previous_task_uuid),
    ):
        if task_id is None and task_uuid is None:
            continue
        target: TaskIdentity | None = None
        basis: str | None = None
        reason: str | None = None
        if task_uuid is not None:
            try:
                parsed_uuid = UUID(task_uuid)
            except ValueError:
                parsed_uuid = None
            if parsed_uuid is not None and str(parsed_uuid) == task_uuid:
                target = final_inventory.by_uuid.get(parsed_uuid)
            if target is None or target.state != "live":
                target = None
                reason = "explicit task UUID does not identify a proposed live task"
            else:
                basis = "explicit_uuid"
        elif task_id in reused_aliases:
            reason = (
                "ID-only active-task reference is ambiguous across reused identities"
            )
        else:
            target = final_inventory.by_task_id.get(task_id or "")
            if target is None or target.state != "live":
                target = None
                reason = "task ID does not identify a proposed live task"
            else:
                basis = "unique_legacy_claim"
        decision = "stable" if target is not None else "blocked"
        reference_row: dict[str, object] = {
            "path": "active-task",
            "field": field,
            "stored_task_id": task_id,
            "stored_task_uuid": task_uuid,
            "resolved_task_id": target.task_id if target is not None else None,
            "resolved_task_uuid": str(target.task_uuid) if target is not None else None,
            "decision": decision,
            "basis": basis,
            "source_sha256": source_sha256,
        }
        if reason is not None:
            reference_row["reason"] = reason
        references.append(reference_row)
        if decision == "blocked":
            ambiguous = task_uuid is None and task_id in reused_aliases
            code = (
                "TASKLEDGER_REUSED_TASK_ID_ACTIVE_REFERENCE_AMBIGUOUS"
                if ambiguous
                else "TASKLEDGER_ACTIVE_TASK_REFERENCE_INVALID"
            )
            active_details: dict[str, object] = {
                "path": str(paths.active_task_path),
                "field": field,
                "task_id": task_id,
                "task_uuid": task_uuid,
                "reason": reason,
                "remediation": (
                    "Review an explicit rebind with taskledger repair active-task."
                ),
            }
            blockers.append(
                {
                    "code": code,
                    "message": f"Cannot safely resolve active-task reference {field}.",
                    "details": active_details,
                }
            )
    return tuple(references), tuple(blockers)


def _plan_event_attributions(
    paths: TaskledgerStoragePaths,
    base_inventory: TaskIdentityInventory,
    reallocations: list[dict[str, object]],
) -> tuple[dict[str, object], ...]:
    from taskledger.storage.event_identity_history import (
        load_event_identity_attributions,
    )
    from taskledger.storage.events import load_events

    by_alias: dict[str, dict[str, object]] = {}
    proposed_by_uuid: dict[str, tuple[str, str]] = {}
    for action_row in reallocations:
        alias = action_row.get("old_alias")
        candidate_action = action_row.get("candidate")
        historical_action = action_row.get("historical_owner")
        proposed_action = action_row.get("proposed")
        if (
            not isinstance(alias, str)
            or not isinstance(candidate_action, dict)
            or not isinstance(historical_action, dict)
            or not isinstance(proposed_action, dict)
            or not isinstance(proposed_action.get("task_uuid"), str)
            or not isinstance(proposed_action.get("task_id"), str)
        ):
            raise LaunchError("Completed-receipt event identity plan is invalid.")
        by_alias[alias] = action_row
        proposed_by_uuid[str(proposed_action["task_uuid"])] = (
            str(proposed_action["task_uuid"]),
            str(proposed_action["task_id"]),
        )

    existing_history = load_event_identity_attributions(paths)
    attributions: list[dict[str, object]] = []
    ambiguous: list[dict[str, str]] = []
    for event in load_events(paths.events_dir):
        event_action = by_alias.get(event.task_id)
        if event_action is None:
            continue
        event_candidate = event_action.get("candidate")
        event_historical = event_action.get("historical_owner")
        event_proposed = event_action.get("proposed")
        if (
            not isinstance(event_candidate, dict)
            or not isinstance(event_historical, dict)
            or not isinstance(event_proposed, dict)
        ):
            raise LaunchError("Completed-receipt event identity plan is invalid.")
        alias = str(event_action["old_alias"])
        target: tuple[str, str] | None = None
        basis: str | None = None

        if event.task_uuid is not None:
            try:
                explicit_uuid = UUID(event.task_uuid)
            except ValueError:
                explicit_uuid = None
            identity = (
                base_inventory.by_uuid.get(explicit_uuid)
                if explicit_uuid is not None and str(explicit_uuid) == event.task_uuid
                else None
            )
            if identity is not None:
                target = (str(identity.task_uuid), identity.task_id)
            else:
                target = proposed_by_uuid.get(event.task_uuid)
            basis = "explicit_uuid"
            if target is None or target[0] != event.task_uuid:
                ambiguous.append(
                    {
                        "event_id": event.event_id,
                        "reason": "explicit task UUID is missing",
                    }
                )
                continue
        else:
            old_mapping = existing_history.get(event.event_id)
            if old_mapping is not None:
                target_uuid = old_mapping["task_uuid"]
                target = (target_uuid, old_mapping["task_id_at_recovery"])
                basis = "existing_durable_history"
            else:
                try:
                    event_time = _parse_aware_datetime(
                        event.ts,
                        label=f"Event {event.event_id} timestamp",
                        blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                    )
                    candidate_time = _parse_aware_datetime(
                        event_candidate.get("created_at"),
                        label=f"Candidate {alias} created_at",
                        blocker_code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
                    )
                except LaunchError as exc:
                    ambiguous.append({"event_id": event.event_id, "reason": str(exc)})
                    continue
                if event_time < candidate_time:
                    target = (
                        str(event_historical["task_uuid"]),
                        str(event_historical["task_id"]),
                    )
                    basis = "before_candidate_creation"
                else:
                    candidate_identity = (
                        event_candidate.get("slug"),
                        event_candidate.get("title"),
                    )
                    historical_identity = (
                        event_historical.get("slug"),
                        event_historical.get("title"),
                    )
                    event_identity = (
                        event.data.get("slug"),
                        event.data.get("title"),
                    )
                    if (
                        event.event == "task.created"
                        and candidate_identity != historical_identity
                        and event_identity == candidate_identity
                    ):
                        target = (
                            str(event_proposed["task_uuid"]),
                            str(event_proposed["task_id"]),
                        )
                        basis = "reviewed_candidate_boundary"
                    else:
                        ambiguous.append(
                            {
                                "event_id": event.event_id,
                                "reason": (
                                    "event has no unique owner after candidate creation"
                                ),
                            }
                        )
                        continue

        if event.event_id in existing_history:
            if existing_history[event.event_id]["task_uuid"] != target[0]:
                ambiguous.append(
                    {
                        "event_id": event.event_id,
                        "reason": (
                            "event conflicts with existing durable identity history"
                        ),
                    }
                )
            continue
        attributions.append(
            {
                "event_id": event.event_id,
                "event_ts": event.ts,
                "stored_task_id": event.task_id,
                "stored_task_uuid": event.task_uuid,
                "resolved_task_uuid": target[0],
                "resolved_task_id": target[1],
                "source_legacy_task_id": alias,
                "basis": basis,
            }
        )

    if ambiguous:
        ambiguous.sort(key=lambda item: item["event_id"])
        raise LaunchError(
            "Completed-receipt recovery cannot uniquely attribute "
            "all reused-ID events.",
            code="TASKLEDGER_REUSED_TASK_ID_EVENT_AMBIGUOUS",
            details={
                "events": ambiguous,
                "event_ids": [item["event_id"] for item in ambiguous],
            },
        )
    return tuple(attributions)


def _plan_completed_receipt_reallocations(
    paths: TaskledgerStoragePaths,
    journal: dict[str, object],
    *,
    source_fingerprint: str,
    source_fingerprints: dict[str, str],
) -> MixedLayoutRecoveryPlan:
    from taskledger.storage.task_directory_migration import (
        _JOURNAL_NAME,
        _assert_no_active_locks,
        _assert_no_unmerged_git_paths,
        _journal_list,
        inspect_completed_migration_provenance,
    )

    candidates = list(inspect_completed_migration_provenance(paths, journal))
    receipt_path = paths.ledger_dir / _JOURNAL_NAME
    receipt_bytes = receipt_path.read_bytes()
    receipt_sha256 = hashlib.sha256(receipt_bytes).hexdigest()
    completed_at = journal.get("completed_at")
    if completed_at is None:
        raise LaunchError(
            "Completed migration receipt has no completed_at boundary "
            "for reused-ID proof.",
            code="TASKLEDGER_REUSED_TASK_ID_PROVENANCE_INCOMPLETE",
        )
    receipt_boundary = _parse_aware_datetime(
        completed_at,
        label="Completed migration receipt completed_at",
        blocker_code="TASKLEDGER_REUSED_TASK_ID_PROVENANCE_INCOMPLETE",
    )

    candidate_rows = _collect_completed_reuse_candidate_rows(
        paths, tuple(candidates), receipt_boundary, source_fingerprints
    )
    _validate_completed_reuse_conflicts(paths, candidate_rows)

    (
        base_inventory,
        final_inventory,
        stable_before,
        inventory_after,
        reallocation_actions,
    ) = _allocate_completed_reuse_identities(
        paths, candidate_rows, receipt_sha256, completed_at
    )

    event_logs_fingerprint = _path_fingerprint(paths.events_dir)
    active_state_fingerprint = _path_fingerprint(paths.active_task_path)
    event_attributions = _plan_event_attributions(
        paths, base_inventory, reallocation_actions
    )
    relationship_references, relationship_blockers = (
        _plan_proposed_relationship_references(
            paths, final_inventory, reallocation_actions
        )
    )
    active_references, active_blockers = _plan_active_references(
        paths,
        final_inventory,
        {str(action["old_alias"]) for action in reallocation_actions},
    )
    if _path_fingerprint(paths.events_dir) != event_logs_fingerprint:
        raise LaunchError(
            "Event logs changed while recovery was being planned.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    final_fingerprint, final_sources = _storage_fingerprints(paths)
    if final_fingerprint != source_fingerprint:
        raise LaunchError(
            "Mixed-layout source changed while recovery was being planned.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
            details={"initial": source_fingerprint, "final": final_fingerprint},
        )
    if _path_fingerprint(paths.events_dir) != event_logs_fingerprint:
        raise LaunchError(
            "Event logs changed while recovery was being planned.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    final_sources["event_logs"] = event_logs_fingerprint
    if _path_fingerprint(paths.active_task_path) != active_state_fingerprint:
        raise LaunchError(
            "Active-task state changed while recovery was being planned.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    final_sources["active_task"] = active_state_fingerprint
    if hashlib.sha256(receipt_path.read_bytes()).hexdigest() != receipt_sha256:
        raise LaunchError(
            "Completed migration receipt changed while recovery was being planned.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    _assert_no_unmerged_git_paths(paths.workspace_root)
    _assert_no_active_locks(paths)
    inventory_fingerprint = hashlib.sha256(
        json.dumps(stable_before, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    prior_receipt = {
        "path": _JOURNAL_NAME,
        "sha256": receipt_sha256,
        "schema_version": journal.get("schema_version"),
        "completed_at": completed_at,
        "task_renames": [
            {
                "old": item.get("old"),
                "new": item.get("new"),
                "legacy_task_id": item.get("legacy_task_id"),
                "task_uuid": item.get("task_uuid"),
            }
            for item in _journal_list(journal, "task_renames")
        ],
    }
    preexisting_uuid_sources: tuple[dict[str, object], ...] = tuple(
        {
            "path": entry.path.relative_to(paths.ledger_dir).as_posix(),
            "task_uuid": str(entry.task_uuid),
            "legacy_task_id": entry.legacy_task_id,
            "state": entry.state,
            "source_fingerprint": final_sources.get(
                entry.path.relative_to(paths.ledger_dir).as_posix(), ""
            ),
        }
        for entry in base_inventory.entries
        if entry.source_kind == "uuid_task"
    )
    reference_blockers = (*relationship_blockers, *active_blockers)
    return MixedLayoutRecoveryPlan(
        ledger_ref=paths.ledger_ref,
        apply_safe=not reference_blockers,
        blockers=reference_blockers,
        task_renames=(),
        preexisting_uuid_sources=preexisting_uuid_sources,
        tombstone_conversions=(),
        reservation_creates=(),
        relation_backfills=(),
        inventory_before=stable_before,
        inventory_fingerprint=inventory_fingerprint,
        source_fingerprint=source_fingerprint,
        source_fingerprints=tuple(
            {"path": path, "sha256": fingerprint}
            for path, fingerprint in sorted(final_sources.items())
        ),
        event_attributions=event_attributions,
        task_reallocations=tuple(reallocation_actions),
        active_references=active_references,
        relationship_references=relationship_references,
        inventory_after=inventory_after,
        prior_receipt=prior_receipt,
        recovery_mode="completed_receipt_reallocation",
    )


def plan_mixed_layout_recovery(
    paths: TaskledgerStoragePaths,
) -> MixedLayoutRecoveryPlan:
    """Prove whether an unjournaled mixed ledger can be renamed without collisions."""
    from taskledger.storage.meta import read_storage_meta
    from taskledger.storage.task_directory_migration import (
        _JOURNAL_NAME,
        _assert_no_active_locks,
        _assert_no_unmerged_git_paths,
        _parse_legacy_id,
        _plan_legacy_gap_reservations,
        _prepare_task_relation_backfills,
        _read_journal,
    )
    from taskledger.storage.task_layout import _inspect_task_directories

    blockers: list[dict[str, object]] = []
    task_renames: list[dict[str, object]] = []
    uuid_sources: list[dict[str, object]] = []
    tombstone_conversions: list[dict[str, object]] = []
    reservation_creates: list[dict[str, object]] = []
    relation_backfills: list[dict[str, object]] = []
    inventory_before: tuple[tuple[str, str, str, str | None], ...] = ()
    inventory_fingerprint: str | None = None
    source_fingerprint: str | None = None
    source_fingerprints: dict[str, str] = {}
    task_reallocations: tuple[dict[str, object], ...] = ()
    inventory_after: tuple[tuple[str, str, str, str | None], ...] = ()
    prior_receipt: dict[str, object] | None = None
    recovery_mode: str | None = None

    try:
        source_fingerprint, source_fingerprints = _storage_fingerprints(paths)
        metadata = read_storage_meta(paths.workspace_root)
        if (
            metadata is None
            or metadata.storage_layout_version != TASKLEDGER_STORAGE_LAYOUT_VERSION
        ):
            raise LaunchError(
                "Mixed-layout recovery requires declared storage layout 6.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            )
        legacy_dirs, uuid_dirs, invalid_entries = _inspect_task_directories(
            paths.tasks_dir
        )
        if invalid_entries:
            raise LaunchError(
                "Mixed-layout recovery found invalid task-directory entries.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                details={"invalid_entries": invalid_entries},
            )
        if not legacy_dirs or not uuid_dirs:
            raise LaunchError(
                "Mixed-layout recovery requires both numeric and "
                "UUID task directories.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            )
        journal_path = paths.ledger_dir / _JOURNAL_NAME
        if journal_path.is_symlink():
            raise LaunchError(f"Migration journal is a symlink: {journal_path}.")
        journal = _read_journal(journal_path)
        completed_receipt = (
            journal is not None
            and journal.get("schema_version") == 1
            and journal.get("status") == "complete"
        )
        if journal is not None and not (
            journal.get("mode") == "mixed_reconciliation"
            and journal.get("status") == "rolled_back"
            or completed_receipt
        ):
            raise LaunchError(
                "Mixed-layout proof planning only applies without an active "
                "migration journal.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            )
        _assert_no_unmerged_git_paths(paths.workspace_root)
        _assert_no_active_locks(paths)
        if completed_receipt:
            recovery_mode = "completed_receipt_reallocation"
            assert journal is not None
            return _plan_completed_receipt_reallocations(
                paths,
                journal,
                source_fingerprint=source_fingerprint,
                source_fingerprints=source_fingerprints,
            )
        conflicts = inspect_task_identity_conflicts(paths)
        if conflicts:
            raise LaunchError(
                "Mixed-layout identity inventory contains collisions.",
                code=TASK_IDENTITY_CONFLICT,
                details={"conflicts": list(conflicts)},
            )
        inventory = scan_task_identity_inventory(paths)
        inventory_before = tuple(
            (entry.task_id, str(entry.task_uuid), entry.state, entry.legacy_task_id)
            for entry in inventory.entries
        )
        inventory_fingerprint = hashlib.sha256(
            json.dumps(inventory_before, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        identities_by_path = {
            entry.path: entry
            for entry in inventory.entries
            if entry.source_kind == "legacy_task"
        }
        for legacy_id in legacy_dirs:
            source = paths.tasks_dir / legacy_id
            _parse_legacy_id(legacy_id, source)
            task_path = source / "task.md"
            if task_path.exists() and not task_path.is_file():
                raise LaunchError(
                    f"Legacy task record path is not a file: {task_path}."
                )
            identity = identities_by_path.get(source)
            if identity is None or identity.legacy_task_id != legacy_id:
                raise LaunchError(
                    f"Legacy task identity is missing from inventory: {source}.",
                    code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
                )
            destination = paths.tasks_dir / str(identity.task_uuid)
            if destination.exists() or destination.is_symlink():
                raise LaunchError(
                    f"Deterministic UUID destination already exists: {destination}.",
                    code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
                    details={"source": str(source), "destination": str(destination)},
                )
            relative_source = source.relative_to(paths.ledger_dir).as_posix()
            task_renames.append(
                {
                    "old": relative_source,
                    "new": destination.relative_to(paths.ledger_dir).as_posix(),
                    "legacy_task_id": legacy_id,
                    "task_uuid": str(identity.task_uuid),
                    "state": identity.state,
                    "source_fingerprint": source_fingerprints[relative_source],
                }
            )

        for identity in inventory.entries:
            if identity.source_kind != "uuid_task":
                continue
            task_path = identity.path / "task.md"
            if task_path.exists() and not task_path.is_file():
                raise LaunchError(f"UUID task record path is not a file: {task_path}.")
            relative_source = identity.path.relative_to(paths.ledger_dir).as_posix()
            uuid_sources.append(
                {
                    "path": relative_source,
                    "task_uuid": str(identity.task_uuid),
                    "legacy_task_id": identity.legacy_task_id,
                    "state": identity.state,
                    "source_fingerprint": source_fingerprints[relative_source],
                }
            )

        for conversion in inspect_legacy_tombstone_drift(paths):
            source = Path(str(conversion["source_path"]))
            destination = Path(str(conversion["destination_path"]))
            tombstone_conversions.append(
                {
                    "old": source.relative_to(paths.ledger_dir).as_posix(),
                    "new": destination.relative_to(paths.ledger_dir).as_posix(),
                    "legacy_task_id": conversion["legacy_task_id"],
                    "task_uuid": conversion["task_uuid"],
                    "reason": conversion["reason"],
                    "created_at": conversion["created_at"],
                    "quarantined_path": conversion["quarantined_path"],
                    "transaction_id": conversion["transaction_id"],
                    "source_sha256": conversion["source_sha256"],
                }
            )

        legacy_ids = {
            entry.legacy_task_id
            for entry in inventory.entries
            if entry.legacy_task_id is not None and entry.source_kind != "reserved_gap"
        }
        used_uuids = {
            str(entry.task_uuid)
            for entry in inventory.entries
            if entry.source_kind != "reserved_gap"
        }
        reservations = _plan_legacy_gap_reservations(paths, legacy_ids, used_uuids)
        for reservation in reservations:
            reservation_creates.append(
                {
                    "new": reservation["new"],
                    "legacy_task_id": reservation["legacy_task_id"],
                    "task_uuid": reservation["task_uuid"],
                    "document": reservation["document"],
                }
            )

        relation_backfills.extend(
            _relation_backfill_actions(paths, _prepare_task_relation_backfills(paths))
        )

        final_fingerprint, final_sources = _storage_fingerprints(paths)
        if final_fingerprint != source_fingerprint:
            raise LaunchError(
                "Mixed-layout source changed while recovery was being planned.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={"initial": source_fingerprint, "final": final_fingerprint},
            )
        source_fingerprints = final_sources
        _assert_no_unmerged_git_paths(paths.workspace_root)
        _assert_no_active_locks(paths)
    except LaunchError as exc:
        blockers.append(_blocker(exc))
    except OSError as exc:
        blockers.append(
            {
                "code": "TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
                "message": f"Unable to prove mixed-layout recovery: {exc}",
                "details": {},
            }
        )

    return MixedLayoutRecoveryPlan(
        ledger_ref=paths.ledger_ref,
        apply_safe=not blockers,
        blockers=tuple(blockers),
        task_renames=tuple(task_renames),
        preexisting_uuid_sources=tuple(uuid_sources),
        tombstone_conversions=tuple(tombstone_conversions),
        reservation_creates=tuple(reservation_creates),
        relation_backfills=tuple(relation_backfills),
        inventory_before=inventory_before,
        inventory_fingerprint=inventory_fingerprint,
        source_fingerprint=source_fingerprint,
        source_fingerprints=tuple(
            {"path": path, "sha256": fingerprint}
            for path, fingerprint in sorted(source_fingerprints.items())
        ),
        task_reallocations=task_reallocations,
        inventory_after=inventory_after,
        prior_receipt=prior_receipt,
        recovery_mode=recovery_mode,
    )
