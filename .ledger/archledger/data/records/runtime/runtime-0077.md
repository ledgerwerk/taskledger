---
schema_version: 4
id: runtime-0077
type: runtime_scenario
title: Migration, reindex, and doctor interaction
status: accepted
section: runtime_view
order: 80
participants:
  - taskledger doctor
  - taskledger migrate
  - taskledger reindex
trigger:
  Developer upgrades taskledger and runs taskledger doctor which reports storage
  version mismatch
result:
  Storage layout is upgraded to TASKLEDGER_STORAGE_LAYOUT_VERSION with audit;
  indexes are rebuilt; doctor passes cleanly.
body_format: markdown
kind: runtime
version: 8
---

Use `taskledger migrate inspect` to identify layout changes and blockers before applying a migration. Migration and recovery are explicit operations, not side effects of normal task reads. For interrupted Ledgercore migrations, use the journal status and recovery flow. Without a Ledgercore journal, `taskledger migrate recover` inspects the active ledger for a task-directory recovery plan; apply, resume, and rollback are explicit actions.

Mixed-layout recovery may need a reviewed event-to-source-generation map and an explicit choice to clear or rebind an ambiguous active-task pointer. These inputs are not inferred from task slugs. Keep recovery separate from reindexing: indexes can be rebuilt from canonical records but cannot resolve ambiguous historical ownership. Run doctor again after recovery to verify the resulting state.

**Key source**: `taskledger/cli_migrate.py`, `taskledger/storage/task_directory_migration.py`, `taskledger/storage/mixed_layout_recovery.py`, and `taskledger/storage/event_map.py`.
