"""Unified lock inventory: enumerate, read, diagnose, classify.

The inventory reads runtime and bundle-local locks once, preserving parse errors
per file, and diagnoses each readable lock.  Callers no longer need to
catch ``LaunchError`` and silently return zero.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from taskledger.domain.actor import ActorRef
from taskledger.domain.models import TaskLock
from taskledger.errors import LaunchError
from taskledger.services.lock_diagnostics import (
    CLASSIFICATION_ACTIVE_DEAD_LOCAL_PROCESS,
    CLASSIFICATION_ACTIVE_HARNESS_SESSION,
    CLASSIFICATION_ACTIVE_LIVE_LOCAL_PROCESS,
    CLASSIFICATION_ACTIVE_NO_PID,
    CLASSIFICATION_ACTIVE_OTHER_ACTOR,
    CLASSIFICATION_ACTIVE_SAME_ACTOR,
    CLASSIFICATION_ACTIVE_UNVERIFIABLE_REMOTE_OR_UNKNOWN_PROCESS,
    CLASSIFICATION_EXPIRED,
    CLASSIFICATION_NONE,
    LockDiagnostics,
    diagnose_lock,
)
from taskledger.storage.lock_records import read_lock_records
from taskledger.storage.locks import lock_is_expired
from taskledger.storage.task_store import TaskledgerStoragePaths

logger = logging.getLogger(__name__)

# Classifications that are safe to repair automatically.
SAFE_REPAIR_CLASSIFICATIONS: frozenset[str] = frozenset(
    {
        CLASSIFICATION_EXPIRED,
        CLASSIFICATION_ACTIVE_DEAD_LOCAL_PROCESS,
    }
)

# Classifications that block migration (non-safe active locks).
ACTIVE_BLOCKING_CLASSIFICATIONS: frozenset[str] = frozenset(
    {
        CLASSIFICATION_ACTIVE_LIVE_LOCAL_PROCESS,
        CLASSIFICATION_ACTIVE_SAME_ACTOR,
        CLASSIFICATION_ACTIVE_HARNESS_SESSION,
        CLASSIFICATION_ACTIVE_OTHER_ACTOR,
        CLASSIFICATION_ACTIVE_NO_PID,
        CLASSIFICATION_ACTIVE_UNVERIFIABLE_REMOTE_OR_UNKNOWN_PROCESS,
    }
)


@dataclass(frozen=True, slots=True)
class LockInventoryEntry:
    """One discovered lock file with identity and lifecycle diagnostics.

    Effects:
    pure
    """

    task_id: str | None
    path: Path
    lock: TaskLock | None
    diagnostics: LockDiagnostics | None
    parse_error: str | None
    task_uuid: str | None = None
    orphan_missing_task: bool = False
    identity_error: str | None = None
    identity_error_code: str | None = None

    @property
    def is_malformed(self) -> bool:
        """Whether the lock record could not be parsed.

        Effects:
        pure
        """
        return self.parse_error is not None

    @property
    def identity_unresolved(self) -> bool:
        """Whether task identity could not be resolved safely.

        Effects:
        pure
        """
        return self.identity_error is not None

    @property
    def binding_status(self) -> str:
        """Classify the lock's binding to a physical task identity.

        Effects:
        pure
        """
        if self.identity_unresolved:
            return "unresolved"
        if self.orphan_missing_task:
            return "missing"
        return "resolved"

    @property
    def is_expired(self) -> bool:
        """Whether the lock lease has expired at the current time.

        Effects:
        system-time
        """
        if self.lock is None:
            return False
        try:
            return lock_is_expired(self.lock)
        except LaunchError:
            return False

    @property
    def is_active(self) -> bool:
        """Whether the lock is present and not expired.

        Effects:
        system-time
        """
        if self.lock is None:
            return False
        return not self.is_expired

    @property
    def classification(self) -> str:
        """Return the normalized lock classification for this entry.

        Effects:
        system-time
        """
        if self.is_malformed:
            return "malformed"
        if self.orphan_missing_task:
            return "orphan_missing_task"
        if self.diagnostics is not None:
            return self.diagnostics.classification
        return CLASSIFICATION_NONE

    def to_dict(self) -> dict[str, object]:
        """Serialize lock identity, parse state, and diagnostics.

        Effects:
        system-time
        """
        result: dict[str, object] = {
            "task_id": self.task_id,
            "task_uuid": self.task_uuid,
            "path": str(self.path),
            "classification": self.classification,
            "file_health": "malformed" if self.is_malformed else "valid",
            "lease_state": (
                self.diagnostics.classification
                if self.diagnostics is not None
                else None
            ),
            "identity_status": self.binding_status,
            "identity_error_code": self.identity_error_code,
            "identity_error": self.identity_error,
            "parse_error": self.parse_error,
            "orphan_missing_task": self.orphan_missing_task,
        }
        if self.lock is not None:
            result["lock"] = self.lock.to_dict()
        if self.diagnostics is not None:
            result["diagnostics"] = self.diagnostics.to_dict()
        return result


@dataclass(frozen=True, slots=True)
class LockInventory:
    """Aggregate lock entries and derived lifecycle counts.

    Effects:
    pure
    """

    entries: tuple[LockInventoryEntry, ...]

    @property
    def lock_file_count(self) -> int:
        """Count discovered lock files.

        Effects:
        pure
        """
        return len(self.entries)

    @property
    def active_count(self) -> int:
        """Count present, non-malformed locks that are still active.

        Effects:
        system-time
        """
        return sum(1 for e in self.entries if e.is_active and not e.is_malformed)

    @property
    def expired_count(self) -> int:
        """Count lock entries whose leases have expired.

        Effects:
        system-time
        """
        return sum(1 for e in self.entries if e.is_expired)

    @property
    def stale_count(self) -> int:
        """Count expired locks and locks owned by dead local processes.

        Effects:
        system-time
        """
        stale_classifications = {
            CLASSIFICATION_EXPIRED,
            CLASSIFICATION_ACTIVE_DEAD_LOCAL_PROCESS,
        }
        return sum(1 for e in self.entries if e.classification in stale_classifications)

    @property
    def malformed_count(self) -> int:
        """Count lock records that could not be parsed.

        Effects:
        pure
        """
        return sum(1 for e in self.entries if e.is_malformed)

    @property
    def unverifiable_count(self) -> int:
        """Count locks whose owning process cannot be verified.

        Effects:
        system-time
        """
        return sum(
            1
            for e in self.entries
            if e.classification
            == CLASSIFICATION_ACTIVE_UNVERIFIABLE_REMOTE_OR_UNKNOWN_PROCESS
        )

    @property
    def no_pid_count(self) -> int:
        """Count active locks with no process ID.

        Effects:
        system-time
        """
        return sum(
            1 for e in self.entries if e.classification == CLASSIFICATION_ACTIVE_NO_PID
        )

    @property
    def harness_session_count(self) -> int:
        """Count locks owned by a harness session.

        Effects:
        system-time
        """
        return sum(
            1
            for e in self.entries
            if e.classification == CLASSIFICATION_ACTIVE_HARNESS_SESSION
        )

    @property
    def other_actor_count(self) -> int:
        """Count active locks owned by another actor.

        Effects:
        system-time
        """
        return sum(
            1
            for e in self.entries
            if e.classification == CLASSIFICATION_ACTIVE_OTHER_ACTOR
        )

    @property
    def identity_unresolved_count(self) -> int:
        """Count lock entries with unresolved task identity.

        Effects:
        pure
        """
        return sum(1 for entry in self.entries if entry.identity_unresolved)

    @property
    def migration_blockers(self) -> tuple[LockInventoryEntry, ...]:
        """Return entries that block migration due to unsafe lock state.

        Effects:
        system-time
        """
        return tuple(
            entry
            for entry in self.entries
            if entry.is_malformed
            or entry.identity_unresolved
            or entry.classification in ACTIVE_BLOCKING_CLASSIFICATIONS
        )

    @property
    def safe_repairable(self) -> tuple[LockInventoryEntry, ...]:
        """Return stale entries that are safe to repair automatically.

        Effects:
        system-time
        """
        return tuple(
            entry
            for entry in self.entries
            if entry.classification in SAFE_REPAIR_CLASSIFICATIONS
            and not entry.identity_unresolved
        )

    @property
    def identity_blocked_repairable(self) -> tuple[LockInventoryEntry, ...]:
        """Return repairable stale locks with unresolved task identity.

        Effects:
        system-time
        """
        return tuple(
            entry
            for entry in self.entries
            if entry.classification in SAFE_REPAIR_CLASSIFICATIONS
            and entry.identity_unresolved
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize inventory counts and entry diagnostics.

        Effects:
        system-time
        """
        return {
            "lock_file_count": self.lock_file_count,
            "active_count": self.active_count,
            "expired_count": self.expired_count,
            "stale_count": self.stale_count,
            "malformed_count": self.malformed_count,
            "identity_unresolved_count": self.identity_unresolved_count,
            "unverifiable_count": self.unverifiable_count,
            "no_pid_count": self.no_pid_count,
            "harness_session_count": self.harness_session_count,
            "other_actor_count": self.other_actor_count,
            "entries": [entry.to_dict() for entry in self.entries],
        }


def build_lock_inventory(
    paths: TaskledgerStoragePaths,
    *,
    current_actor: ActorRef | None = None,
) -> LockInventory:
    """Build a lock inventory across runtime and bundle-local lock files.

    Effects:
    filesystem-read
    process-identity
    system-time
    """
    from dataclasses import replace

    from taskledger.storage.task_identity import (
        AMBIGUOUS_LEGACY_TASK_REF,
        TASK_IDENTITY_CONFLICT,
        task_identity_for_ref,
        task_identity_for_stored_ref,
    )

    entries: list[LockInventoryEntry] = []
    for record in read_lock_records(paths):
        lock_path = record.path
        path_ref = (
            lock_path.stem
            if lock_path.parent.name == "locks"
            else lock_path.parent.name
        )
        path_uuid = (
            path_ref if len(path_ref) == 36 and path_ref.count("-") == 4 else None
        )
        task_id = path_ref if path_ref.startswith("task-") else None
        task_uuid = path_uuid
        lock = record.lock
        parse_error = record.parse_error
        if parse_error is not None:
            logger.warning("Malformed lock file %s: %s", lock_path, parse_error)
        identity = None
        identity_error: str | None = None
        identity_error_code: str | None = None
        if lock is not None:
            try:
                candidate = task_identity_for_stored_ref(
                    paths,
                    task_id=lock.task_id or task_id or "",
                    task_uuid=lock.task_uuid or path_uuid,
                )
                if candidate.state == "live":
                    identity = candidate
            except LaunchError as exc:
                if exc.code in {
                    AMBIGUOUS_LEGACY_TASK_REF,
                    TASK_IDENTITY_CONFLICT,
                }:
                    identity_error = (
                        f"Cannot resolve lock task identity {lock.task_id!r}: {exc}"
                    )
                    identity_error_code = exc.code
        elif path_uuid is not None:
            try:
                candidate = task_identity_for_ref(paths, path_uuid)
                if candidate.state == "live":
                    identity = candidate
            except LaunchError:
                pass

        if identity is not None:
            task_id = identity.task_id
            task_uuid = str(identity.task_uuid)
            if lock is not None:
                lock = replace(lock, task_id=task_id, task_uuid=task_uuid)
        elif lock is not None:
            task_id = task_id or lock.task_id
            task_uuid = task_uuid or lock.task_uuid

        diagnostics: LockDiagnostics | None = None
        if lock is not None:
            try:
                diagnostics = diagnose_lock(
                    lock,
                    task_id=task_id,
                    current_actor=current_actor,
                )
            except Exception as exc:  # noqa: BLE001
                parse_error = f"Failed to diagnose lock {lock_path}: {exc}"
                logger.warning("Lock diagnosis failed %s: %s", lock_path, exc)

        orphan_missing_task = (
            lock is not None
            and lock_path.parent.name == "locks"
            and identity is None
            and identity_error is None
        )
        entries.append(
            LockInventoryEntry(
                task_uuid=task_uuid,
                task_id=task_id,
                path=lock_path,
                lock=lock,
                diagnostics=diagnostics,
                parse_error=parse_error,
                orphan_missing_task=orphan_missing_task,
                identity_error=identity_error,
                identity_error_code=identity_error_code,
            )
        )

    return LockInventory(entries=tuple(entries))


def require_migration_safe_locks(
    inventory: LockInventory,
    *,
    project_root: Path,
) -> None:
    """Raise LaunchError if inventory entries block migration.

    Blocks on malformed lock files, unresolved task identity, or active locks
    outside the safe-repair classifications.

    Effects:
    pure
    """
    if inventory.lock_file_count == 0:
        return

    blockers = inventory.migration_blockers
    if not blockers:
        return

    details: dict[str, object] = {
        "lock_file_count": inventory.lock_file_count,
        "active_count": inventory.active_count,
        "expired_count": inventory.expired_count,
        "malformed_count": inventory.malformed_count,
        "identity_unresolved_count": inventory.identity_unresolved_count,
        "stale_count": inventory.stale_count,
        "blocker_task_ids": [
            entry.task_id for entry in blockers if entry.task_id is not None
        ],
        "blocker_classifications": [entry.classification for entry in blockers],
    }

    has_malformed = inventory.malformed_count > 0
    has_identity_unresolved = inventory.identity_unresolved_count > 0
    has_active_blockers = any(
        entry.classification in ACTIVE_BLOCKING_CLASSIFICATIONS for entry in blockers
    )

    if has_malformed or has_identity_unresolved:
        raise LaunchError(
            "Taskledger storage migration is blocked by "
            f"{inventory.malformed_count} malformed lock file(s), "
            f"{inventory.identity_unresolved_count} lock(s) with "
            f"unresolved task identity, "
            f"and {inventory.active_count} active lock(s). "
            "Resolve malformed locks and task identity conflicts before migrating.",
            code="TASKLEDGER_STORAGE_MIGRATION_LOCK_STATE_INVALID",
            details=details,
        )
    if has_active_blockers:
        raise LaunchError(
            f"Taskledger storage migration is blocked by "
            f"{inventory.active_count} active lock(s). "
            f"Break stale locks with `taskledger repair locks --apply` "
            f"or individually with `taskledger repair lock --task <id>`.",
            code="TASKLEDGER_STORAGE_MIGRATION_ACTIVE_LOCKS",
            details=details,
        )
