---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 2
entry_id: entry-0003
release_version: v0.8.0
kind: changed
summary: Changed storage migration command paths to the migrate family
status: accepted
audience: null
scopes: []
source_refs: []
paths:
- docs/v0.8-compatibility.md
- taskledger/command_inventory.py
- taskledger/cli_migrate.py
- taskledger/cli_storage.py
- tests/test_command_inventory.py
- tests/test_storage_migration.py
issues: []
prs: []
sources:
- tl:task-0047
contributors: []
breaking: true
internal: false
order: 3
---
The former storage migration, storage migration status, and storage migration recover commands are now migrate journal, migrate journal status, and migrate journal recover. The former storage move command is now migrate apply.
