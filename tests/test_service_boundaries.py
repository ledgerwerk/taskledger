from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = ROOT / "taskledger"
MAX_MODULE_LINES = 1200
MAX_FUNCTION_LINES = 250

MODULE_LINE_WHITELIST: dict[str, str] = {
    "taskledger/cli_repair.py": "Repair CLI command family remains cohesive.",
    "taskledger/exchange.py": "Archive validation and I/O share an ownership boundary.",
    "taskledger/migrations/layout6_to_layout7.py": (
        "Reviewed layout transition remains isolated in migration-only code."
    ),
    "taskledger/services/allocation_recovery.py": (
        "Allocation recovery preserves transaction and identity invariants."
    ),
    "taskledger/services/doctor_checks/project_inspection.py": (
        "Project inspection coordinates ordered read-only diagnostics."
    ),
    "taskledger/services/repair.py": "Repair facade coordinates domain-specific flows.",
    "taskledger/storage/mixed_layout_journal.py": (
        "Coordinates resumable mixed-layout apply, verification, and rollback."
    ),
    "taskledger/storage/mixed_layout_recovery.py": (
        "Builds read-only proofs for mixed-layout recovery plans."
    ),
    "taskledger/storage/task_directory_migration.py": (
        "Migrates UUID bundles with durable journal and recovery semantics."
    ),
}

# Exact current sizes are ratchets. Reduce each limit when the owning module shrinks.
MODULE_LINE_BUDGETS: dict[str, int] = {
    "taskledger/cli_repair.py": 1336,
    "taskledger/exchange.py": 1401,
    "taskledger/migrations/layout6_to_layout7.py": 2352,
    "taskledger/services/allocation_recovery.py": 1472,
    "taskledger/services/doctor_checks/project_inspection.py": 1346,
    "taskledger/services/repair.py": 1394,
    "taskledger/storage/mixed_layout_journal.py": 1710,
    "taskledger/storage/mixed_layout_recovery.py": 1468,
    "taskledger/storage/task_directory_migration.py": 1220,
}

FUNCTION_LINE_WHITELIST: dict[str, str] = {}

CLI_SERVICES_IMPORT_WHITELIST: dict[str, str] = {
    "taskledger/cli_monitor.py:taskledger.services.dashboard": (
        "Dashboard and view rendering are currently service-level read models."
    ),
    "taskledger/cli.py:taskledger.services.agent_logging": (
        "Root CLI initializes recorder and payload/error notes."
    ),
    "taskledger/cli_project.py:taskledger.services.tree": (
        "Tree rendering currently lives in services/tree.py."
    ),
    "taskledger/cli_monitor.py:taskledger.services.monitor": (
        "Root monitor command renders the terminal monitor read model."
    ),
    "taskledger/cli_navigation.py:taskledger.services.usage": (
        "Navigation command renders the fresh-session usage read model."
    ),
    "taskledger/cli_actor.py:taskledger.services.actors": (
        "Actor and harness resolution currently lives in services/actors.py."
    ),
    "taskledger/cli_common.py:taskledger.services.actors": (
        "CLI common resolves actor/harness context for event metadata."
    ),
    "taskledger/cli_common.py:taskledger.services.agent_logging": (
        "CLI common emits recorder task/payload/error notes."
    ),
    "taskledger/cli_implement.py:taskledger.services.agent_logging": (
        "Implement command wrapper records managed-shell command failures."
    ),
    "taskledger/cli_validate.py:taskledger.services.agent_logging": (
        "Validation command wrapper records managed-shell command failures."
    ),
    "taskledger/cli_repair.py:taskledger.services.doctor": (
        "Doctor commands still consume doctor service inspectors directly."
    ),
    "taskledger/cli_todo.py:taskledger.services.actors": (
        "Todo updates resolve identity for todo completion metadata.",
    ),
    "taskledger/cli_pipeline.py:taskledger.services.handoff": (
        "Pipeline context rendering currently reuses the handoff service payloads."
    ),
    "taskledger/cli_pipeline.py:taskledger.services.worker_pipeline": (
        "Pipeline CLI commands read the worker pipeline service overlay directly."
    ),
    "taskledger/cli_review.py:taskledger.services.actors": (
        "Review commands resolve reviewer/harness context."
    ),
    "taskledger/cli_plan.py:taskledger.services.plan_editing": (
        "Plan input path validation currently lives in services/plan_editing.py."
    ),
    "taskledger/cli_plan.py:taskledger.services.plan_lint": (
        "Plan lint payload model is still service-owned."
    ),
    "taskledger/cli_question.py:taskledger.services.actors": (
        "Question commands resolve actor/harness context."
    ),
    "taskledger/cli_plan.py:taskledger.services.workflow_guidance": (
        "Planning guidance profile read model is service-owned."
    ),
    "taskledger/cli_plan.py:taskledger.services.agent_logging": (
        "Plan command wrapper records managed-shell command failures."
    ),
    "taskledger/cli_plan.py:taskledger.services.planning_flow": (
        "Plan guidance command marks guidance viewed via planning flow service."
    ),
    "taskledger/cli_task.py:taskledger.services.actors": (
        "Task record command resolves completed-by actor metadata."
    ),
    "taskledger/cli_task.py:taskledger.services.agent_logging": (
        "Task CLI records direct UUID show diagnostics through the agent logger."
    ),
    "taskledger/cli_task.py:taskledger.services.agent_transcripts": (
        "Task transcript rendering currently lives in services."
    ),
    "taskledger/cli_task.py:taskledger.services.task_reports": (
        "Task report rendering and options are service-owned."
    ),
    "taskledger/cli_task.py:taskledger.services.task_export": (
        "Task export service for compiled LLM-ready Markdown."
    ),
    "taskledger/cli_task.py:taskledger.services.change_tracking": (
        "Task event history reads from the change-tracking service."
    ),
    "taskledger/cli_trace.py:taskledger.services.trace": (
        "Trace CLI delegates to the trace service."
    ),
    "taskledger/cli_migrate.py:taskledger.services.storage_migration": (
        "Migration CLI delegates to the storage migration service."
    ),
    "taskledger/cli_migrate.py:taskledger.services.storage_commands": (
        "Migration CLI uses storage command services for reviewed layout recovery."
    ),
    "taskledger/cli_runtime.py:taskledger.services.runtime_info": (
        "Runtime CLI delegates provenance collection to the runtime service."
    ),
    "taskledger/cli_lock.py:taskledger.services.actors": (
        "Lock commands resolve actor and harness context for lock changes."
    ),
    "taskledger/cli_navigation.py:taskledger.services.actors": (
        "Navigation commands resolve actor and harness context for usage metadata."
    ),
}
EXCEPT_EXCEPTION_WHITELIST: dict[str, str] = {
    "taskledger/services/storage_commands.py::storage_validate:except-1": (
        "Storage validation is best effort when Ledgercore reports unreadable mounts."
    ),
    "taskledger/services/repair.py::repair_locks:except-1": (
        "Bulk lock repair reports individual failures while continuing other repairs."
    ),
    "taskledger/services/repair.py::_apply_one_allocation_repair:except-1": (
        "Allocation apply rolls back moved source data when a transaction step fails."
    ),
    (
        "taskledger/services/task_relation_repair.py::"
        "_apply_task_relation_repair:except-1"
    ): (
        "Relation repair restores original task metadata "
        "after write verification fails."
    ),
    "taskledger/services/repair.py::reconcile_allocation_tombstone:except-1": (
        "Tombstone reconciliation rolls back both records if a transaction fails."
    ),
    "taskledger/cli.py::_register_optional_group:except-1": (
        "Optional command group import fallback reports missing modules gracefully."
    ),
    "taskledger/cli_migrate.py::migrate_recover_command:except-1": (
        "Migration apply reports unexpected failures as structured CLI errors."
    ),
    "taskledger/cli_migrate.py::migrate_cleanup_command:except-1": (
        "Migration cleanup reports unexpected failures as structured CLI errors."
    ),
    "taskledger/cli_ledger.py::ledger_list_command:except-1": (
        "Ledger root fallback degrades gracefully when legacy storage probes fail."
    ),
    "taskledger/cli_ledger.py::ledger_doctor_command:except-1": (
        "Ledger diagnostics command reports unknown failures as structured CLI errors."
    ),
    "taskledger/launcher.py::main:except-1": (
        "Launcher wrapper keeps user-facing startup errors consistent."
    ),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_build_scan_context:except-1"
    ): ("Doctor must continue scanning even when config parsing fails."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_build_scan_context:except-2"
    ): ("Doctor context assembly records run inventory failures and continues."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_build_scan_context:except-3"
    ): ("Doctor context assembly records active-task state failures and continues."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_build_scan_context:except-4"
    ): (
        "Doctor context assembly records project configuration failures and continues."
    ),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_project_phases:except-1"
    ): ("Doctor preserves project configuration diagnostics and continues scanning."),
    "taskledger/services/doctor_checks/lock_inspection.py::inspect_locks:except-1": (
        "Doctor lock inspection degrades gracefully when lock inventory fails."
    ),
    "taskledger/services/doctor_checks/schema_inspection.py::inspect_schema:except-1": (
        "Doctor schema inspection degrades gracefully when storage.yaml is unreadable."
    ),
    "taskledger/services/doctor_checks/schema_inspection.py::inspect_schema:except-2": (
        "Doctor schema inspection records unreadable storage metadata as an error."
    ),
    "taskledger/storage/recovery_transaction.py::apply_with_rollback:except-1": (
        "Recovery rolls back a failed apply but preserves process interruptions."
    ),
    "taskledger/storage/recovery_transaction.py::apply_with_rollback:except-2": (
        "Recovery reports automatic rollback failures through the owning flow."
    ),
    "taskledger/storage/recovery_transaction.py::rollback_actions:except-1": (
        "Recovery records per-action restore failures and keeps rollback retryable."
    ),
    "taskledger/storage/recovery_transaction.py::rollback_actions:except-2": (
        "Recovery stops when rollback progress cannot be persisted."
    ),
    "taskledger/services/doctor_checks/index_inspection.py::inspect_indexes:except-1": (
        "Doctor index inspection degrades gracefully when event loading fails."
    ),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_count_task_records_readonly:except-1"
    ): ("Doctor records sidecar parse failures and continues counting other records."),
    (
        "taskledger/services/doctor_checks/index_inspection.py::"
        "_inspect_indexes_readonly:except-1"
    ): ("Read-only index diagnosis captures load errors without rebuilding caches."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_project_phases:except-2"
    ): ("Doctor records artifact-policy scan failures as structured diagnostics."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_project_phases:except-3"
    ): ("Doctor records migration-state scan failures as structured diagnostics."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_project_phases:except-4"
    ): ("Doctor degrades snapshot inspection failures to a warning diagnostic."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_project_phases:except-5"
    ): ("Doctor skips conflict remediation hints if the planning probe fails."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_lock_consistency:except-1"
    ): ("Doctor records lock expiry classification failures and continues."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_task_integrity:except-1"
    ): ("Doctor preserves independent diagnostics when task-integrity scanning fails."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_project_with_boundary:except-1"
    ): ("Doctor converts expected project-state failures into structured output."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_run_lock_mismatches:except-1"
    ): ("Lock diagnosis skips malformed task-index entries and continues scanning."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_run_lock_mismatches:except-2"
    ): ("Lock diagnosis reports per-task run scan failures without aborting."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_scan_doctor_tasks:except-1"
    ): ("Doctor reports identity inventory failures and continues other phases."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_scan_doctor_tasks:except-2"
    ): ("Doctor records per-task loading errors and continues scanning bundles."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_scan_doctor_tasks:except-3"
    ): ("Doctor records raw task fallback failures without hiding other findings."),
    "taskledger/services/doctor_checks/lock_inspection.py::inspect_locks:except-2": (
        "Lock doctor records identity inventory failures as structured diagnostics."
    ),
    "taskledger/services/doctor_checks/lock_inspection.py::inspect_locks:except-3": (
        "Lock doctor records lock inventory failures as structured diagnostics."
    ),
    "taskledger/services/doctor_checks/lock_inspection.py::inspect_locks:except-4": (
        "Lock doctor returns diagnostics when run/lock matching fails."
    ),
    "taskledger/services/doctor_checks/schema_inspection.py::inspect_schema:except-3": (
        "Schema doctor records failures while scanning canonical task records."
    ),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_schema_health:except-1"
    ): (
        "Top-level doctor records schema aggregation failures "
        "without aborting its report."
    ),
    (
        "taskledger/services/doctor_checks/schema_inspection.py::"
        "_project_schema_diagnostics:except-1"
    ): ("Standalone schema doctor records project-scan failures as diagnostics."),
    (
        "taskledger/storage/mixed_layout_journal.py::"
        "rollback_mixed_layout_recovery:except-1"
    ): ("Mixed recovery records rollback-incomplete state for explicit retry."),
    ("taskledger/storage/task_identity.py::canonicalize_legacy_tombstones:except-1"): (
        "Tombstone canonicalization restores both paths when conversion fails."
    ),
    (
        "taskledger/services/doctor_checks/task_checks.py::"
        "_scan_task_integrity_phases:except-1"
    ): ("Task scan continues past broken introduction ref resolution."),
    "taskledger/services/tree.py::_build_task_nodes:except-1": (
        "Tree command handles task ref resolution errors by returning empty."
    ),
    "taskledger/services/lock_inventory.py::build_lock_inventory:except-1": (
        "Lock inventory preserves lock diagnosis failures for diagnostics."
    ),
    "taskledger/storage/lock_records.py::read_lock_records:except-1": (
        "Lock reader preserves malformed record failures for migration diagnostics."
    ),
    "taskledger/services/planning_flow.py::upsert_plan:except-1": (
        "Auto-revision reports recovery when run creation partially succeeds."
    ),
    "taskledger/services/planning_flow.py::upsert_plan:except-2": (
        "Auto-revision preserves recovery details when plan proposal fails "
        "after opening a planning run."
    ),
    "taskledger/storage/ledger_config.py::load_ledger_config:except-1": (
        "Ledger config loader reports parse/runtime differences consistently "
        "across Python versions."
    ),
    "taskledger/storage/migrations.py::_get_task_created_at:except-1": (
        "Migration scanner continues past one malformed legacy entry."
    ),
    "taskledger/storage/migrations.py::_merge_active_task_files:except-1": (
        "Migration planner emits actionable diagnostics for unknown migration errors."
    ),
    "taskledger/storage/migrations.py::_scan_file:except-1": (
        "Migration executor records unexpected write failures in audit output."
    ),
    "taskledger/storage/init.py::init_canonical_project_state:except-1": (
        "Canonical initialization restores the previous manifest after a failed write."
    ),
    "taskledger/migrations/hooks.py::finalize_migration:except-1": (
        "Migration index rebuild failures are translated into actionable launch errors."
    ),
    "taskledger/storage/project_config.py::load_project_config_document:except-1": (
        "Project config parsing normalizes TOML parser differences across runtimes."
    ),
    (
        "taskledger/storage/project_config.py::"
        "_validate_legacy_ledger_identity:except-1"
    ): ("Project config validation translates reference normalization failures."),
    "taskledger/storage/sidecar_index.py::rebuild_sidecar_index:except-1": (
        "Sidecar index rebuild skips tasks with read failures and continues."
    ),
    "taskledger/storage/task_index.py::rebuild_task_index:except-1": (
        "Task index rebuild skips unparseable task files and continues."
    ),
    "taskledger/storage/task_repository.py::save_task_from_paths:except-1": (
        "save_task_from_paths write-through index update degrades gracefully."
    ),
    "taskledger/storage/task_records.py::rewrite_task_refs:except-1": (
        "rewrite_task_refs falls back to plain string replacement when "
        "front matter parsing fails."
    ),
    "taskledger/storage/task_repository.py::save_question:except-1": (
        "save_question write-through sidecar index update degrades gracefully."
    ),
    "taskledger/storage/task_repository.py::save_run:except-1": (
        "save_run write-through sidecar index update degrades gracefully."
    ),
    "taskledger/storage/task_repository.py::save_code_review:except-1": (
        "save_code_review write-through sidecar index update degrades gracefully."
    ),
    "taskledger/storage/task_sidecars.py::save_todos:except-1": (
        "save_todos write-through sidecar index update degrades gracefully."
    ),
    (
        "taskledger/storage/task_repository.py::"
        "_task_latest_impl_run_from_paths:except-1"
    ): ("_task_latest_impl_run_from_paths returns None when resolution fails."),
    (
        "taskledger/storage/bundle_reads.py::"
        "list_handoffs_with_errors_from_paths:except-1"
    ): (
        "list_handoffs_with_errors_from_paths tolerates malformed handoffs "
        "and continues scanning."
    ),
    "taskledger/storage/task_repository.py::save_handoff:except-1": (
        "save_handoff write-through sidecar index update degrades gracefully."
    ),
    "taskledger/storage/task_repository.py::save_lock_from_paths:except-1": (
        "save_lock_from_paths active-lock index update degrades gracefully."
    ),
    "taskledger/storage/task_repository.py::save_lock_from_paths:except-2": (
        "save_lock_from_paths sidecar summary update degrades gracefully."
    ),
    "taskledger/services/maintenance.py::garbage_collect:except-1": (
        "Garbage collection reports individual deletion failures and continues."
    ),
    "taskledger/services/maintenance.py::garbage_collect:except-2": (
        "Garbage-collection audit event append degrades gracefully."
    ),
    "taskledger/storage/indexes.py::_best_effort_update_index:except-1": (
        "Derived-index update marks the index dirty instead of failing."
    ),
    "taskledger/storage/indexes.py::mark_index_dirty:except-1": (
        "Dirty-marker write degrades gracefully when it cannot be recorded."
    ),
    "taskledger/storage/sidecar_index.py::update_sidecar_summary:except-1": (
        "Sidecar summary write-through degrades gracefully on failure."
    ),
    "taskledger/storage/task_index.py::_best_effort_update_task_index:except-1": (
        "Task-index update marks the index dirty instead of failing."
    ),
    ("taskledger/storage/task_repository.py::save_introduction_from_paths:except-1"): (
        "save_introduction_from_paths introductions index degrades gracefully."
    ),
    "taskledger/storage/task_sidecars.py::save_requirements_from_paths:except-1": (
        "save_requirements_from_paths sidecar summary degrades gracefully."
    ),
    "taskledger/storage/task_repository.py::remove_lock_from_paths:except-1": (
        "remove_lock_from_paths active-lock index removal degrades gracefully."
    ),
    "taskledger/storage/task_repository.py::remove_lock_from_paths:except-2": (
        "remove_lock_from_paths sidecar summary update degrades gracefully."
    ),
    (
        "taskledger/services/active_task_recovery.py::"
        "_append_active_repair_event:except-1"
    ): ("Active-task audit append failures remain journaled for explicit replay."),
    "taskledger/services/active_task_recovery.py::_protection_state:except-1": (
        "Lock-inventory errors block active-task recovery instead of guessing safety."
    ),
    "taskledger/services/active_task_recovery.py::_protection_state:except-2": (
        "Run-scan errors block active-task recovery instead of guessing safety."
    ),
    "taskledger/services/active_task_recovery.py::_source_details:except-1": (
        "Identity scan errors classify the pointer as resolution_blocked."
    ),
    "taskledger/services/active_task_recovery.py::_source_details:except-2": (
        "Malformed source records prevent active-task identity inference."
    ),
    "taskledger/services/allocation_recovery.py::_append_transaction_events:except-1": (
        "Event append failures are captured for journal-backed idempotent replay."
    ),
    "taskledger/services/allocation_recovery.py::_append_transaction_events:except-2": (
        "Event verification failures remain pending for explicit audit recovery."
    ),
    (
        "taskledger/services/allocation_recovery.py::"
        "_rollback_identity_conflict_transaction:except-1"
    ): ("Identity rollback preflight verifies filesystem ownership."),
    (
        "taskledger/services/allocation_recovery.py::"
        "_rollback_identity_conflict_transaction:except-2"
    ): ("Identity rollback final journal failures remain explicit recovery errors."),
    ("taskledger/services/allocation_recovery.py::_rollback_transaction:except-1"): (
        "Allocation rollback preflight verifies source and quarantine ownership."
    ),
    ("taskledger/services/allocation_recovery.py::_rollback_transaction:except-2"): (
        "Allocation rollback preflight journal failures block unsafe restoration."
    ),
    ("taskledger/services/allocation_recovery.py::_rollback_transaction:except-3"): (
        "Allocation rollback final journal failures remain explicit recovery errors."
    ),
    (
        "taskledger/services/allocation_recovery.py::"
        "apply_allocation_repair_batch:except-1"
    ): ("Apply failure triggers coordinated rollback of the entire selected batch."),
    (
        "taskledger/services/allocation_recovery.py::"
        "apply_allocation_repair_batch:except-2"
    ): ("Audit replay errors are preserved as pending transaction state."),
    (
        "taskledger/services/allocation_recovery.py::"
        "apply_allocation_repair_batch:except-3"
    ): ("Post-commit diagnostics preserve transaction results on scan failure."),
    (
        "taskledger/services/allocation_recovery.py::"
        "_append_identity_conflict_events:except-1"
    ): ("Audit append failures remain pending for idempotent recovery."),
    (
        "taskledger/services/allocation_identity_conflicts.py::"
        "apply_identity_conflict_repair_batch:except-1"
    ): ("Batch failures trigger coordinated rollback and preserve journal state."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_append_identity_conflict_diagnostics:except-1"
    ): ("Doctor reports identity conflict inspection failures independently."),
    (
        "taskledger/services/doctor_checks/project_inspection.py::"
        "_inspect_task_integrity:except-2"
    ): ("Physical run/lock inspection failures become structured Doctor diagnostics."),
    (
        "taskledger/services/allocation_protection.py::"
        "inspect_allocation_protection:except-1"
    ): ("Malformed active-task state is reported as a protection blocker."),
    (
        "taskledger/services/allocation_protection.py::"
        "inspect_allocation_protection:except-2"
    ): ("Lock and physical-run inventory failures block allocation movement."),
    "taskledger/storage/physical_runs.py::list_physical_runs_from_paths:except-1": (
        "Unreadable physical run records fail inspection instead of being omitted."
    ),
    "taskledger/migrations/layout6_to_layout7.py::_active_task_candidates:except-1": (
        "Migration blocks when layout-6 active-task state cannot be resolved."
    ),
    "taskledger/migrations/layout6_to_layout7.py::_collect_introductions:except-1": (
        "Migration reports malformed introductions before applying any changes."
    ),
    (
        "taskledger/migrations/layout6_to_layout7.py::"
        "_collect_release_conflicts:except-1"
    ): ("Migration blocks on malformed or conflicting release records."),
    "taskledger/migrations/layout6_to_layout7.py::_inspect_locks:except-1": (
        "Migration blocks on malformed lock state rather than guessing ownership."
    ),
    (
        "taskledger/migrations/layout6_secondary_merge.py::"
        "snapshot_reference_owners:except-1"
    ): ("Malformed run records do not establish snapshot ownership."),
    (
        "taskledger/migrations/layout6_secondary_merge.py::"
        "_inspect_secondary_state:except-1"
    ): ("Migration reports invalid task-sidecar metadata during preflight."),
    (
        "taskledger/migrations/layout6_secondary_merge.py::"
        "_inspect_secondary_state:except-2"
    ): ("Migration blocks when secondary-state references cannot be verified."),
    "taskledger/migrations/layout6_to_layout7.py::_preflight_task_sources:except-1": (
        "Migration records source verification failures before any mutation."
    ),
    "taskledger/migrations/layout6_to_layout7.py::_read_sources:except-1": (
        "Migration reports unreadable source records in the reviewed plan."
    ),
    "taskledger/migrations/layout6_secondary_merge.py::_write_events:except-1": (
        "Migration restores staged event output when verification fails."
    ),
    "taskledger/migrations/layout6_secondary_merge.py::_write_snapshots:except-1": (
        "Migration rolls back staged snapshots when staged verification fails."
    ),
}


class _FunctionVisitor(ast.NodeVisitor):
    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self._scope: list[str] = []
        self.lengths: dict[str, int] = {}

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scope.append(node.name)
        self.generic_visit(node)
        self._scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if node.end_lineno is not None:
            qualified_name = ".".join([*self._scope, node.name])
            self.lengths[f"{self.rel_path}::{qualified_name}"] = (
                node.end_lineno - node.lineno + 1
            )
        self._scope.append(node.name)
        self.generic_visit(node)
        self._scope.pop()


def _python_files() -> list[Path]:
    return sorted(PACKAGE_ROOT.rglob("*.py"))


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _except_exception_sites(rel_path: str, tree: ast.AST) -> set[str]:
    """Return stable semantic identities for catch-all exception handlers."""

    sites: set[str] = set()
    scope: list[str] = []
    handler_counts: dict[str, int] = {}

    class _Visitor(ast.NodeVisitor):
        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            scope.append(node.name)
            self.generic_visit(node)
            scope.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            scope.append(node.name)
            self.generic_visit(node)
            scope.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
            if isinstance(node.type, ast.Name) and node.type.id == "Exception":
                qualified_scope = ".".join(scope) or "<module>"
                ordinal = handler_counts.get(qualified_scope, 0) + 1
                handler_counts[qualified_scope] = ordinal
                sites.add(f"{rel_path}::{qualified_scope}:except-{ordinal}")
            self.generic_visit(node)

    _Visitor().visit(tree)
    return sites


# specmason: req=REQ-0048 ac=AC-0526
def test_boundary_whitelists_include_reasons() -> None:
    for whitelist in (
        MODULE_LINE_WHITELIST,
        FUNCTION_LINE_WHITELIST,
        EXCEPT_EXCEPTION_WHITELIST,
    ):
        for key, reason in whitelist.items():
            assert key
            assert reason.strip()

    assert set(MODULE_LINE_WHITELIST) == set(MODULE_LINE_BUDGETS)
    assert all(budget > MAX_MODULE_LINES for budget in MODULE_LINE_BUDGETS.values())


# specmason: req=REQ-0048 ac=AC-0530
def test_service_module_line_budget() -> None:
    module_lines: dict[str, int] = {}
    for path in _python_files():
        rel = _relative(path)
        module_lines[rel] = len(path.read_text(encoding="utf-8").splitlines())

    unexpected = {
        rel: line_count
        for rel, line_count in module_lines.items()
        if line_count > MAX_MODULE_LINES and rel not in MODULE_LINE_WHITELIST
    }
    over_budget = {
        rel: (module_lines[rel], budget)
        for rel, budget in MODULE_LINE_BUDGETS.items()
        if module_lines.get(rel, 0) > budget
    }
    stale = {
        rel: module_lines.get(rel, 0)
        for rel in MODULE_LINE_WHITELIST
        if module_lines.get(rel, 0) <= MAX_MODULE_LINES
    }

    assert not unexpected, (
        "Modules above line budget without whitelist entry: "
        f"{sorted(unexpected.items())}"
    )
    assert not over_budget, (
        "Whitelisted modules exceeded their ratcheted line budgets: "
        f"{sorted(over_budget.items())}"
    )
    assert not stale, (
        "Whitelist entries no longer needed for module line budget: "
        f"{sorted(stale.items())}"
    )


# specmason: req=REQ-0048 ac=AC-0529
def test_service_function_line_budget() -> None:
    long_functions: dict[str, int] = {}
    for path in _python_files():
        rel = _relative(path)
        visitor = _FunctionVisitor(rel)
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        long_functions.update(
            {
                name: line_count
                for name, line_count in visitor.lengths.items()
                if line_count > MAX_FUNCTION_LINES
            }
        )

    unexpected = {
        name: line_count
        for name, line_count in long_functions.items()
        if name not in FUNCTION_LINE_WHITELIST
    }
    stale = {
        name: long_functions.get(name, 0)
        for name in FUNCTION_LINE_WHITELIST
        if long_functions.get(name, 0) <= MAX_FUNCTION_LINES
    }

    assert not unexpected, (
        "Functions above line budget without whitelist entry: "
        f"{sorted(unexpected.items())}"
    )
    assert not stale, (
        "Whitelist entries no longer needed for function line budget: "
        f"{sorted(stale.items())}"
    )


# specmason: req=REQ-0048 ac=AC-0528
def test_except_exception_sites_are_whitelisted() -> None:
    found_sites: set[str] = set()
    for path in _python_files():
        rel = _relative(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found_sites.update(_except_exception_sites(rel, tree))

    expected_sites = set(EXCEPT_EXCEPTION_WHITELIST)
    unexpected = sorted(found_sites - expected_sites)
    stale = sorted(expected_sites - found_sites)

    assert not unexpected, f"Unapproved except Exception sites: {unexpected}"
    assert not stale, f"Whitelist sites no longer present: {stale}"


def test_except_exception_identity_ignores_source_line_shifts() -> None:
    original = ast.parse(
        "def load():\n    try:\n        return 1\n"
        "    except Exception:\n        return 0\n"
    )
    shifted = ast.parse(
        "\n\n\ndef load():\n    try:\n        return 1\n"
        "    except Exception:\n        return 0\n"
    )

    assert _except_exception_sites("example.py", original) == _except_exception_sites(
        "example.py", shifted
    )


# specmason: req=REQ-0048 ac=AC-0527
def test_cli_services_imports_are_whitelisted() -> None:
    found_imports: set[str] = set()
    for path in ROOT.glob("taskledger/cli*.py"):
        rel = _relative(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            if not node.module or not node.module.startswith("taskledger.services"):
                continue
            found_imports.add(f"{rel}:{node.module}")

    expected_imports = set(CLI_SERVICES_IMPORT_WHITELIST)
    unexpected = sorted(found_imports - expected_imports)
    stale = sorted(expected_imports - found_imports)

    assert not unexpected, f"Unapproved CLI->services imports: {unexpected}"
    assert not stale, f"Stale CLI->services import whitelist entries: {stale}"


# specmason: req=REQ-0048 ac=AC-0532
def test_validation_module_has_no_private_tasks_imports() -> None:
    path = ROOT / "taskledger" / "services" / "validation.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))

    forbidden: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.module is None or node.module.split(".") != [
            "taskledger",
            "services",
            "tasks",
        ]:
            continue
        for alias in node.names:
            if alias.name.startswith("_"):
                forbidden.append(alias.name)

    assert not forbidden, (
        "validation.py must not import private helpers from the task service facade: "
        f"{sorted(forbidden)}"
    )


# specmason: req=REQ-0048 ac=AC-0531
def test_task_service_facade_has_been_removed() -> None:
    service_path = ROOT / "taskledger" / "services" / "tasks.py"
    assert not service_path.exists()

    imports: list[tuple[str, int]] = []
    for source_path in (ROOT / "taskledger").rglob("*.py"):
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module is not None
                and node.module.split(".") == ["taskledger", "services", "tasks"]
            ) or (
                isinstance(node, ast.Import)
                and any(
                    alias.name.split(".") == ["taskledger", "services", "tasks"]
                    for alias in node.names
                )
            ):
                imports.append((str(source_path.relative_to(ROOT)), node.lineno))
    assert (
        not imports
    ), f"Production imports of the task service facade remain: {imports}"


# specmason: req=REQ-0048 ac=AC-0531
def test_task_api_modules_use_focused_service_owners() -> None:
    checks = (
        (
            ROOT / "taskledger" / "api" / "tasks.py",
            "taskledger.services.task_lifecycle",
            {"activate_task", "create_task"},
        ),
        (
            ROOT / "taskledger" / "api" / "tasks.py",
            "taskledger.services.task_collections",
            {"add_todo"},
        ),
        (
            ROOT / "taskledger" / "api" / "tasks.py",
            "taskledger.services.task_views",
            {"list_task_summaries", "show_task"},
        ),
        (
            ROOT / "taskledger" / "api" / "plans.py",
            "taskledger.services.planning_flow",
            {"propose_plan", "start_planning"},
        ),
        (
            ROOT / "taskledger" / "api" / "task_runs.py",
            "taskledger.services.implementation_flow",
            {"finish_implementation", "start_implementation"},
        ),
        (
            ROOT / "taskledger" / "api" / "task_runs.py",
            "taskledger.services.validation_flow",
            {"finish_validation", "start_validation"},
        ),
    )
    for path, module_name, expected_names in checks:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported_names = {
            alias.name
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module == module_name
            for alias in node.names
        }
        assert expected_names <= imported_names, (
            f"{path.relative_to(ROOT)} must import {sorted(expected_names)} "
            f"from {module_name}"
        )
