"""Read-only proof planning for safe recovery of mixed task-directory layouts."""

from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from taskledger.domain.states import TASKLEDGER_STORAGE_LAYOUT_VERSION
from taskledger.errors import LaunchError
from taskledger.storage.task_identity import (
    TASK_IDENTITY_CONFLICT,
    inspect_legacy_tombstone_drift,
    inspect_task_identity_conflicts,
    scan_task_identity_inventory,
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
            "inventory_before": [list(row) for row in self.inventory_before],
            "inventory_fingerprint": self.inventory_fingerprint,
            "source_fingerprint": self.source_fingerprint,
            "source_fingerprints": list(self.source_fingerprints),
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
        if journal is not None and not (
            journal.get("mode") == "mixed_reconciliation"
            and journal.get("status") == "rolled_back"
        ):
            raise LaunchError(
                "Mixed-layout proof planning only applies without an active "
                "migration journal.",
                code="TASKLEDGER_STORAGE_MIGRATION_RECOVERY_REQUIRED",
            )
        _assert_no_unmerged_git_paths(paths.workspace_root)
        _assert_no_active_locks(paths)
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
    )
