---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 2
entry_id: entry-0002
release_version: v0.8.0
kind: changed
summary: Changed plan approval to use plan accept as the sole command
status: accepted
audience: null
scopes: []
source_refs: []
paths:
- docs/v0.8-compatibility.md
- taskledger/command_inventory.py
- taskledger/cli_plan.py
- tests/test_compatibility_baseline.py
issues: []
prs: []
sources:
- tl:task-0047
contributors: []
breaking: true
internal: false
order: 2
---
Removed the duplicate plan approve command; plan accept remains the single explicit user-only approval command.
