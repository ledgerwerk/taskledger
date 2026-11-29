---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.8.0
kind: removed
summary: Removed beta source-intelligence commands and unsupported search import paths
status: accepted
audience: null
scopes: []
source_refs:
- tl:task-0047
paths:
- docs/v0.8-compatibility.md
- taskledger/command_inventory.py
- taskledger/api/__init__.py
- taskledger/api/search.py
- taskledger/cli_search.py
- taskledger/search.py
- taskledger/services/workspace_search.py
- tests/test_compatibility_baseline.py
issues: []
prs: []
sources: []
contributors: []
breaking: true
internal: false
order: 1
---
The search, grep, symbols, and deps CLI surfaces and taskledger.api.search module are removed. Remaining empty search compatibility modules are also removed. No replacement is provided because source intelligence is outside Taskledger's task-state scope.
