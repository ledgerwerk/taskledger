---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.8.2
kind: fixed
summary: Fixed mixed-layout recovery to validate and safely repair task relationships
status: accepted
audience: null
scopes: []
source_refs:
- git:9fb239cbd427d4aba847e38cd312cb205518328a
paths:
- taskledger/storage/mixed_layout_journal.py
- taskledger/storage/mixed_layout_recovery.py
- taskledger/storage/task_directory_journal.py
- taskledger/storage/task_directory_migration.py
- tests/test_task_directory_migration.py
issues: []
prs: []
sources:
- git:9fb239cbd427d4aba847e38cd312cb205518328a
contributors:
- '@holgern'
breaking: false
internal: false
order: 1
---
