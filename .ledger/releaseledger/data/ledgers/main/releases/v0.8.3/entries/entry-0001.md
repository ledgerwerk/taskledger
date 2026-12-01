---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.8.3
kind: added
summary: Added reviewed recovery for reused task IDs after completed migrations, preserving
  event ownership
status: accepted
audience: null
scopes: []
source_refs:
- git:6b32d3b2743bbed4eff5d6831936d00eca5bf5e8
paths:
- .ledger/ledger.toml
- .ledger/planledger/.ledger-project.toml
- .ledger/planledger/config.toml
- taskledger/cli_migrate.py
- taskledger/services/change_tracking.py
- taskledger/services/monitor.py
- taskledger/storage/event_identity_history.py
- taskledger/storage/mixed_layout_journal.py
- taskledger/storage/mixed_layout_recovery.py
- taskledger/storage/task_directory_journal.py
- taskledger/storage/task_directory_migration.py
- taskledger/storage/task_identity.py
- taskledger/storage/task_layout.py
- tests/test_task_directory_migration.py
- tests/test_task_identity.py
issues: []
prs: []
sources:
- git:6b32d3b2743bbed4eff5d6831936d00eca5bf5e8
contributors:
- '@holgern'
breaking: false
internal: false
order: 1
---
