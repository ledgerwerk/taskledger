---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 3
entry_id: entry-0002
release_version: v0.9.0
kind: changed
summary: Improved plan revision to preserve completed work and require renewed approval
status: accepted
audience: null
scopes: []
source_refs:
- git:b44906483ce230701251a955e90e01810c75a464
paths:
- taskledger/services/planning_flow.py
- taskledger/services/task_lifecycle.py
- taskledger/services/task_repair.py
- taskledger/domain/policies.py
- docs/command_contract.md
issues: []
prs: []
sources: []
contributors:
- '@holgern'
breaking: false
internal: false
order: 2
---
Starting plan revision from an active implementation stops only the matching run owned by the caller, releases its lock, retains completed todo evidence, and returns to planning. The revised plan must be accepted by a user before implementation can start again.
