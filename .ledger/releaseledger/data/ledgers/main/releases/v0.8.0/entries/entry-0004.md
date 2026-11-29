---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0004
release_version: v0.8.0
kind: removed
summary: Removed the ineffective storage_move Python API wrapper
status: accepted
audience: null
scopes: []
source_refs: []
paths:
- docs/v0.8-compatibility.md
- taskledger/api/__init__.py
- taskledger/api/storage.py
- tests/test_compatibility_baseline.py
- tests/test_taskledger_cli_api_parity.py
issues: []
prs: []
sources:
- tl:task-0047
contributors: []
breaking: true
internal: false
order: 4
---
storage_move had no supported way to move canonical mounts and was removed from the explicit API exports. Canonical mount topology remains Ledgercore-owned; legacy storage transitions use the explicit migrate command flow.
