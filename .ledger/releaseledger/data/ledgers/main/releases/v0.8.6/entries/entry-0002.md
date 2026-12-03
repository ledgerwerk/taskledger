---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: v0.8.6
kind: added
summary: Added audited repair for change records without verified implementation runs
status: accepted
audience: null
scopes: []
source_refs:
- git:de07d247ee037ff7fb03605d862766120ee1b94f
paths:
- docs/api.md
- docs/command_contract.md
- skills/taskledger/SKILL.md
- taskledger/api/tasks.py
- taskledger/cli_lock.py
- taskledger/cli_migrate.py
- taskledger/cli_navigation.py
- taskledger/cli_repair.py
- taskledger/command_inventory_rows.py
- taskledger/services/doctor_checks/task_checks.py
- taskledger/services/navigation.py
- taskledger/services/task_capabilities.py
- taskledger/services/task_repair.py
- taskledger/storage/event_identity_history.py
- taskledger/storage/event_map.py
- taskledger/storage/migrations.py
- taskledger/storage/mixed_layout_active_task.py
- taskledger/storage/mixed_layout_events.py
- taskledger/storage/mixed_layout_journal.py
- taskledger/storage/mixed_layout_recovery.py
- tests/test_command_inventory.py
- tests/test_docs_and_skill.py
- tests/test_doctor.py
- tests/test_execution_disposition.py
- tests/test_task_directory_migration.py
- tests/test_taskledger_cli_api_parity.py
- tests/test_taskledger_v2_cli.py
issues: []
prs: []
sources:
- git:de07d247ee037ff7fb03605d862766120ee1b94f
contributors:
- '@holgern'
breaking: false
internal: false
order: 2
---
