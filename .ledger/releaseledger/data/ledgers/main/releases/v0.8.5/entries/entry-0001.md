---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.8.5
kind: fixed
summary: Fixed relation repair and migration recovery to resolve task identities safely
  and report actionable repair guidance
status: accepted
audience: null
scopes: []
source_refs:
- git:28ecb02ec7f5d3c67b3716795582ddeb97759c43
paths:
- taskledger/cli_migrate.py
- taskledger/services/task_relation_repair.py
- taskledger/storage/mixed_layout_recovery.py
- taskledger/storage/task_directory_migration.py
- taskledger/storage/task_identity.py
- tests/test_recovery_repairs.py
- tests/test_task_directory_migration.py
issues: []
prs: []
sources:
- git:28ecb02ec7f5d3c67b3716795582ddeb97759c43
contributors:
- '@holgern'
breaking: false
internal: false
order: 1
---
