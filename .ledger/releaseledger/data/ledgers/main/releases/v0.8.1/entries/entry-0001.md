---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.8.1
kind: added
summary: Added reviewed recovery for mixed task-directory layouts and legacy tombstone
  drift
status: accepted
audience: null
scopes: []
source_refs:
- git:26c497855b71b0b5181f3d4ba5f786aa2835834c
paths:
- README.md
- docs/command_contract.md
- docs/service_boundary_whitelist.md
- scripts/check_architecture.py
- skills/taskledger/SKILL.md
- taskledger/cli_migrate.py
- taskledger/services/allocation_identity_conflicts.py
- taskledger/services/allocation_recovery.py
- taskledger/services/doctor_checks/project_inspection.py
- taskledger/services/doctor_checks/schema_inspection.py
- taskledger/services/repair.py
- taskledger/services/storage_commands.py
- taskledger/storage/layout_migration_apply.py
- taskledger/storage/layout_migration_common.py
- taskledger/storage/migrations.py
- taskledger/storage/mixed_layout_journal.py
- taskledger/storage/mixed_layout_recovery.py
- taskledger/storage/task_directory_journal.py
- taskledger/storage/task_directory_migration.py
- taskledger/storage/task_identity.py
- taskledger/storage/task_ids.py
- taskledger/storage/task_layout.py
- tests/test_recovery_repairs.py
- tests/test_service_boundaries.py
- tests/test_task_directory_migration.py
- tests/test_task_identity.py
- tests/test_task_layout.py
issues: []
prs: []
sources:
- git:26c497855b71b0b5181f3d4ba5f786aa2835834c
contributors:
- '@holgern'
breaking: false
internal: false
order: 1
---
