---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 2
entry_id: entry-0004
release_version: v0.9.0
kind: added
summary: Added target-local ExternalWork capture, history, and release projections
status: accepted
audience: null
scopes: []
source_refs:
- git:95024a63b9a64d4c50eb5df8ba7fe05df5b7754c
paths:
- taskledger/domain/external_work.py
- taskledger/services/external_work_tracking.py
- taskledger/services/external_work_discovery.py
- taskledger/services/work_history.py
- taskledger/cli_history.py
- taskledger/cli_implement.py
- taskledger/cli_validate.py
- docs/command_contract.md
issues: []
prs: []
sources: []
contributors:
- '@holgern'
breaking: false
internal: false
order: 4
---
Explicit target registration and cross-project command execution now capture changes, commands, and validation attempts in target-local ExternalWork records. Project history and release work projections can read those records without access to the origin project. ExternalWork remains separate from task counts, active-task selection, and other task-only collections.
