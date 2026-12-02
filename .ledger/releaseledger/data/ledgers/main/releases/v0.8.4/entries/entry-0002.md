---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: v0.8.4
kind: changed
summary: Changed mixed-layout recovery with reviewed event ownership and explicit
  active-task resolution
status: accepted
audience: null
scopes: []
source_refs:
- git:53e5598a0ff80caedd9bd4ea80576eef7f42f6e5
paths:
- docs/command_contract.md
- taskledger/cli_migrate.py
issues: []
prs: []
sources: []
contributors: []
breaking: false
internal: false
order: 2
---
Recovery verifies a scoped backup before applying changes and preserves historical event bytes.
