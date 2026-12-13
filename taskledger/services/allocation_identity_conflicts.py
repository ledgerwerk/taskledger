"""Plan and apply journaled task identity conflict repairs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from taskledger.errors import LaunchError
from taskledger.services.allocation_recovery import (
    _JOURNAL_SCHEMA_VERSION,
    _append_identity_conflict_events,
    _conflict_identity_payload,
    _conflict_signature,
    _ensure_ledger_path,
    _fingerprint,
    _identity_uuid_conflict_is_covered,
    _plan_legacy_conflict_action,
    _read_conflict_tombstone,
    _remaining_identity_claim_conflicts,
    _rollback_identity_conflict_transaction,
    _write_journal,
)
from taskledger.timeutils import utc_now_iso

if TYPE_CHECKING:
    from taskledger.storage.task_store import TaskledgerStoragePaths


def plan_identity_conflict_recovery(
    paths: TaskledgerStoragePaths,
    *,
    allow_unverifiable: bool = False,
    tombstone_id: str | None = None,
) -> dict[str, object]:
    """Classify identity conflicts and fingerprint a reviewed repair plan.

    Effects:
    filesystem-read
    """
    from uuid import NAMESPACE_URL, uuid5

    from taskledger.storage.task_identity import inspect_task_identity_conflicts

    try:
        conflicts = inspect_task_identity_conflicts(paths)
    except LaunchError as exc:
        conflicts = ()
        actions: list[dict[str, object]] = [
            {
                "kind": "identity_conflict_repair_action",
                "identity_kind": None,
                "legacy_task_id": None,
                "repair_mode": "blocked_identity_conflict",
                "evidence_status": "unverifiable",
                "requires_operator_override": False,
                "operator_override": allow_unverifiable,
                "apply_safe": False,
                "reason": str(exc),
                "next_command": None,
            }
        ]
    else:
        selected_legacy_conflicts = tuple(
            conflict
            for conflict in conflicts
            if conflict.get("identity_kind") == "legacy_task_id"
            and (tombstone_id is None or conflict.get("identity") == tombstone_id)
        )
        selected = tuple(
            conflict
            for conflict in conflicts
            if tombstone_id is None
            or conflict.get("identity") == tombstone_id
            or _identity_uuid_conflict_is_covered(conflict, selected_legacy_conflicts)
        )
        actions = []
        for conflict in selected:
            if _identity_uuid_conflict_is_covered(conflict, selected_legacy_conflicts):
                continue
            try:
                action = _plan_legacy_conflict_action(
                    paths, conflict, allow_unverifiable=allow_unverifiable
                )
            except LaunchError as exc:
                action = {
                    "kind": "identity_conflict_repair_action",
                    "identity_kind": conflict.get("identity_kind"),
                    "legacy_task_id": conflict.get("identity"),
                    "repair_mode": "blocked_identity_conflict",
                    "evidence_status": "blocked",
                    "requires_operator_override": False,
                    "operator_override": allow_unverifiable,
                    "apply_safe": False,
                    "reason": str(exc),
                    "claimant_signature": conflict.get("sources", []),
                }
            actions.append(action)

    base = {
        "allow_unverifiable": allow_unverifiable,
        "tombstone_id": tombstone_id,
        "conflicts": list(conflicts),
        "actions": actions,
    }
    base_fingerprint = hashlib.sha256(
        json.dumps(base, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    transaction_number = 0
    while True:
        transaction_id = str(
            uuid5(
                NAMESPACE_URL,
                f"taskledger-allocation-conflict:{base_fingerprint}:{transaction_number}",
            )
        )
        transaction_dir = (
            paths.ledger_dir
            / "_recovery"
            / "allocation-repair-transactions"
            / transaction_id
        )
        if not transaction_dir.exists():
            break
        transaction_number += 1
    for action in actions:
        legacy_id = action.get("legacy_task_id")
        if action.get("repair_mode") in {
            "retire_shadowing_tombstone",
            "rehome_tombstone_verified",
        } and isinstance(legacy_id, str):
            action["preserved_tombstone"] = (
                paths.ledger_dir
                / "recovery"
                / "misattributed-allocation-tombstones"
                / transaction_id
                / f"{legacy_id}.toml"
            ).as_posix()
    plan_payload = {**base, "transaction_id": transaction_id}
    plan_id = hashlib.sha256(
        json.dumps(plan_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    apply_safe = bool(actions) and all(
        bool(action.get("apply_safe")) for action in actions
    )
    return {
        "kind": "task_allocation_conflict_repair",
        "status": "dry_run" if actions else "nothing_to_repair",
        "dry_run": True,
        "plan_id": plan_id,
        "transaction_id": transaction_id,
        "allow_unverifiable": allow_unverifiable,
        "apply_safe": apply_safe,
        "repair_mode": (
            actions[0].get("repair_mode") if len(actions) == 1 else "batch"
        ),
        "actions": actions,
        "identity_conflicts": list(conflicts),
        "ledger_healthy": not conflicts,
    }


def _validate_identity_conflict_action_inputs(
    paths: TaskledgerStoragePaths, action: dict[str, Any]
) -> None:
    from taskledger.storage.task_identity import inspect_legacy_identity_claims

    tombstone_path = Path(str(action["tombstone_path"]))
    quarantine_path = Path(str(action["quarantined_path"]))
    preserved_path = Path(str(action["preserved_tombstone"]))
    owner = action.get("surviving_identity")
    _ensure_ledger_path(paths, tombstone_path, must_exist=True)
    _ensure_ledger_path(paths, quarantine_path, must_exist=True)
    _ensure_ledger_path(paths, preserved_path, must_exist=False)
    if hashlib.sha256(tombstone_path.read_bytes()).hexdigest() != action.get(
        "tombstone_sha256"
    ):
        raise LaunchError(
            "Identity conflict tombstone changed after review.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    if _fingerprint(quarantine_path) != action.get("quarantine_fingerprint"):
        raise LaunchError(
            "Identity conflict quarantine changed after review.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    if not isinstance(owner, dict):
        raise LaunchError("Identity conflict plan lacks its reviewed live owner.")
    owner_path = paths.ledger_dir / str(owner.get("path", ""))
    _ensure_ledger_path(paths, owner_path, must_exist=True)
    if _fingerprint(owner_path) != owner.get("source_fingerprint"):
        raise LaunchError(
            "Identity conflict live owner changed after review.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    claims = inspect_legacy_identity_claims(paths, str(action["legacy_task_id"]))
    current_signature = [_conflict_identity_payload(paths, source) for source in claims]
    if current_signature != action.get("claimant_signature"):
        raise LaunchError(
            "Identity conflict claimant set changed after review.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )
    source_id = action.get("source_id")
    if isinstance(source_id, str) and inspect_legacy_identity_claims(paths, source_id):
        raise LaunchError(
            "Verified replacement source ID acquired a claimant after review.",
            code="TASKLEDGER_REPAIR_PLAN_CHANGED",
        )


def _verify_identity_conflict_action(
    paths: TaskledgerStoragePaths, action: dict[str, Any]
) -> None:
    from taskledger.storage.task_identity import inspect_legacy_identity_claims

    legacy_task_id = str(action["legacy_task_id"])
    tombstone_path = Path(str(action["tombstone_path"]))
    preserved_path = Path(str(action["preserved_tombstone"]))
    quarantine_path = Path(str(action["quarantined_path"]))
    owner = action.get("surviving_identity")
    if not isinstance(owner, dict):
        raise LaunchError("Conflict repair journal lacks the reviewed live owner.")
    for path in (preserved_path, quarantine_path):
        _ensure_ledger_path(paths, path, must_exist=True)
    if tombstone_path.exists() or not preserved_path.is_file():
        raise LaunchError(
            "Original tombstone was not preserved outside the identity set."
        )
    if hashlib.sha256(preserved_path.read_bytes()).hexdigest() != action.get(
        "tombstone_sha256"
    ):
        raise LaunchError("Preserved tombstone bytes differ from the reviewed plan.")
    if _fingerprint(quarantine_path) != action.get("quarantine_fingerprint"):
        raise LaunchError("Reviewed quarantine changed during tombstone recovery.")

    owner_path = paths.ledger_dir / str(owner.get("path", ""))
    _ensure_ledger_path(paths, owner_path, must_exist=True)
    if _fingerprint(owner_path) != owner.get("source_fingerprint"):
        raise LaunchError("Reviewed live UUID owner changed during tombstone recovery.")
    claims = inspect_legacy_identity_claims(paths, legacy_task_id)
    owner_matches = [
        _conflict_identity_payload(paths, source)
        for source in claims
        if source.source_kind == "uuid_task" and source.state == "live"
    ]
    if owner_matches != [owner] or any(
        source.source_kind == "tombstone" for source in claims
    ):
        raise LaunchError(
            "Retired legacy ID is not solely owned by the reviewed live task."
        )

    repair_mode = action.get("repair_mode")
    source_id = action.get("source_id")
    if repair_mode == "retire_shadowing_tombstone":
        if source_id is not None or action.get("new_tombstone") is not None:
            raise LaunchError(
                "Shadow tombstone retirement must not assert a replacement ID."
            )
        return
    if repair_mode != "rehome_tombstone_verified" or not isinstance(source_id, str):
        raise LaunchError("Unsupported identity conflict repair mode in journal.")
    new_tombstone = Path(str(action["new_tombstone"]))
    _ensure_ledger_path(paths, new_tombstone, must_exist=True)
    replacement_claims = inspect_legacy_identity_claims(paths, source_id)
    if (
        len(replacement_claims) != 1
        or replacement_claims[0].source_kind != "tombstone"
        or replacement_claims[0].state != "tombstone"
        or replacement_claims[0].path != new_tombstone
    ):
        raise LaunchError(
            "Verified source ID is not solely owned by its replacement tombstone."
        )
    replacement = _read_conflict_tombstone(new_tombstone)
    if new_tombstone.stem.startswith("task-"):
        identity_valid = (
            replacement.get("schema_version") == 1
            and replacement.get("object_type") == "task_id_tombstone"
            and replacement.get("id") == source_id
        )
    else:
        identity_valid = (
            replacement.get("schema_version") == 2
            and replacement.get("object_type") == "task_identity_tombstone"
            and replacement.get("task_uuid") == action.get("replacement_task_uuid")
            and replacement.get("legacy_task_id") == source_id
        )
    if (
        not identity_valid
        or replacement.get("transaction_id") != action.get("transaction_id")
        or replacement.get("quarantined_path")
        != action.get("quarantined_relative_path")
    ):
        raise LaunchError(
            "Replacement tombstone does not match the reviewed transaction."
        )


def apply_identity_conflict_repair_batch(
    workspace_root: Path,
    paths: TaskledgerStoragePaths,
    *,
    plan_id: str,
    reason: str,
    allow_unverifiable: bool,
    tombstone_id: str | None = None,
) -> dict[str, object]:
    """Apply a reviewed identity-conflict plan as one journaled transaction.

    Effects:
    filesystem-read
    filesystem-write
    system-time
    """
    import base64

    from taskledger.storage.task_identity import (
        identity_mutation_lock,
        inspect_task_identity_conflicts,
        invalidate_task_identity_inventory,
        scan_task_identity_inventory,
    )

    if not reason.strip():
        raise LaunchError("Identity conflict repair requires --reason when applying.")
    with identity_mutation_lock(paths):
        plan = plan_identity_conflict_recovery(
            paths,
            allow_unverifiable=allow_unverifiable,
            tombstone_id=tombstone_id,
        )
        if plan.get("plan_id") != plan_id:
            raise LaunchError(
                "Identity conflict repair plan changed; inspect a fresh dry-run.",
                code="TASKLEDGER_REPAIR_PLAN_CHANGED",
                details={
                    "expected_plan_id": plan_id,
                    "current_plan_id": plan.get("plan_id"),
                },
            )
        actions_raw = plan.get("actions")
        if not isinstance(actions_raw, list) or not actions_raw:
            raise LaunchError("No reviewed identity conflicts are available to repair.")
        if not plan.get("apply_safe"):
            raise LaunchError(
                "Identity conflict plan contains blocked actions or lacks "
                "explicit override.",
                code="TASKLEDGER_ALLOCATION_REPAIR_BLOCKED",
                details={"actions": actions_raw},
            )
        transaction_id = str(plan["transaction_id"])
        txn_dir = (
            paths.ledger_dir
            / "_recovery"
            / "allocation-repair-transactions"
            / transaction_id
        )
        journal_path = txn_dir / "journal.json"
        journal_actions: list[dict[str, Any]] = []
        for entry in actions_raw:
            if not isinstance(entry, dict):
                raise LaunchError("Identity conflict plan contains an invalid action.")
            _validate_identity_conflict_action_inputs(paths, entry)
            tombstone_bytes = Path(str(entry["tombstone_path"])).read_bytes()
            journal_actions.append(
                {
                    **entry,
                    "transaction_id": transaction_id,
                    "status": "prepared",
                    "tombstone_backup_base64": base64.b64encode(tombstone_bytes).decode(
                        "ascii"
                    ),
                    "preserved": False,
                    "replacement_written": False,
                }
            )
        journal: dict[str, Any] = {
            "schema_version": _JOURNAL_SCHEMA_VERSION,
            "transaction_kind": "identity_conflict_repair",
            "transaction_id": transaction_id,
            "plan_id": plan_id,
            "scope": (
                "conflicts" if tombstone_id is None else f"conflict:{tombstone_id}"
            ),
            "phase": "prepared",
            "audit_status": "pending",
            "reason": reason.strip(),
            "actions": journal_actions,
            "created_at": utc_now_iso(),
        }
        _ensure_ledger_path(paths, txn_dir, must_exist=False)
        txn_dir.mkdir(parents=True, exist_ok=False)
        _write_journal(journal_path, journal)
        try:
            journal["phase"] = "staging"
            _write_journal(journal_path, journal)
            for action in journal_actions:
                _validate_identity_conflict_action_inputs(paths, action)
                tombstone_path = Path(str(action["tombstone_path"]))
                preserved_path = Path(str(action["preserved_tombstone"]))
                preserved_path.parent.mkdir(parents=True, exist_ok=True)
                tombstone_path.rename(preserved_path)
                action["preserved"] = True
                action["status"] = "old_tombstone_preserved"
                _write_journal(journal_path, journal)
                if action["repair_mode"] == "rehome_tombstone_verified":
                    from taskledger.storage.task_ids import write_task_tombstone

                    replacement_path = write_task_tombstone(
                        paths,
                        str(action["replacement_task_uuid"]),
                        legacy_task_id=str(action["source_id"]),
                        reason=reason,
                        quarantined_path=Path(str(action["quarantined_path"])),
                        transaction_id=transaction_id,
                        created_at=(
                            str(action["replacement_created_at"])
                            if action.get("replacement_created_at") is not None
                            else None
                        ),
                    )
                    if replacement_path != Path(str(action["new_tombstone"])):
                        raise LaunchError(
                            "Replacement tombstone differs from reviewed plan."
                        )
                    action["replacement_written"] = True
                    action["status"] = "replacement_written"
                    _write_journal(journal_path, journal)
                _verify_identity_conflict_action(paths, action)
                action["status"] = "locally_verified"
                _write_journal(journal_path, journal)

            invalidate_task_identity_inventory()
            before_raw = plan.get("identity_conflicts", [])
            before_conflicts = (
                tuple(conflict for conflict in before_raw if isinstance(conflict, dict))
                if isinstance(before_raw, list)
                else ()
            )
            removed_tombstones = {
                Path(str(action["tombstone_path"])) for action in journal_actions
            }
            expected_conflicts = _remaining_identity_claim_conflicts(
                before_conflicts, removed_tombstones
            )
            remaining = inspect_task_identity_conflicts(paths)
            if _conflict_signature(remaining) != _conflict_signature(
                expected_conflicts
            ):
                raise LaunchError(
                    "Identity conflict batch produced an unexpected conflict state.",
                    code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
                    details={"remaining_conflicts": list(remaining)},
                )
            strict_error: str | None = None
            if not expected_conflicts:
                try:
                    scan_task_identity_inventory(paths)
                except LaunchError as exc:
                    strict_error = str(exc)
                    raise LaunchError(
                        f"Final task identity validation failed: {strict_error}",
                        code="TASKLEDGER_TASK_IDENTITY_CONFLICT",
                    ) from exc
            for action in journal_actions:
                action["status"] = "committed"
            journal["phase"] = "committed"
            journal["ledger_healthy"] = strict_error is None and not expected_conflicts
            journal["remaining_conflicts"] = list(remaining)
            _write_journal(journal_path, journal)
        except Exception as exc:  # noqa: BLE001
            journal["failure"] = str(exc)
            rollback_errors = _rollback_identity_conflict_transaction(
                paths, journal_path, journal
            )
            remaining = inspect_task_identity_conflicts(paths)
            failed = [{"source_id": None, "error": str(exc)}]
            return {
                "kind": "task_allocation_conflict_repair",
                "status": "rollback_incomplete" if rollback_errors else "rolled_back",
                "dry_run": False,
                "plan_id": plan_id,
                "transaction_id": transaction_id,
                "attempted_count": len(journal_actions),
                "repaired_count": 0,
                "failed_count": len(failed),
                "repaired": [],
                "failed": failed,
                "rollback_errors": rollback_errors,
                "reason": reason.strip(),
                "ledger_healthy": False,
                "remaining_conflicts": list(remaining),
                "journal_path": str(journal_path),
            }

        audit_errors = _append_identity_conflict_events(
            workspace_root, paths, journal_path, journal
        )
        return {
            "kind": "task_allocation_conflict_repair",
            "status": "audit_pending" if audit_errors else "applied",
            "dry_run": False,
            "plan_id": plan_id,
            "transaction_id": transaction_id,
            "attempted_count": len(journal_actions),
            "repaired_count": len(journal_actions),
            "failed_count": 0,
            "repaired": [
                {
                    "legacy_task_id": action["legacy_task_id"],
                    "repair_mode": action["repair_mode"],
                    "tombstone_path": action["tombstone_path"],
                    "preserved_tombstone": action["preserved_tombstone"],
                    "new_tombstone": action.get("new_tombstone"),
                }
                for action in journal_actions
            ],
            "failed": [],
            "reason": reason.strip(),
            "ledger_healthy": bool(journal.get("ledger_healthy")),
            "remaining_conflicts": list(journal.get("remaining_conflicts", [])),
            "journal_path": str(journal_path),
            "audit_errors": audit_errors,
        }
