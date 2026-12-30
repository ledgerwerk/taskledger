---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0005
release_version: v0.9.0
kind: fixed
summary: Fixed task cancellation guidance and orphaned-run recovery
status: accepted
audience: null
scopes: []
source_refs: []
paths:
- taskledger/cli_task.py
- taskledger/services/task_lifecycle.py
- taskledger/services/task_repair.py
- tests/test_help_subprocess.py
- tests/test_cancellation_recovery.py
issues: []
prs: []
sources:
- git:b44906483ce230701251a955e90e01810c75a464
- tl:task-0065
contributors:
- '@holgern'
breaking: false
internal: false
order: 5
---
Cancellation help identifies the mutually exclusive TASK_REF, --task, and --active selectors. Cancelling an active task now closes its owned run and clears active-task selection. Diagnosed orphaned runs require explicit repair before a cancelled or reopened task can continue.
