---
schema_version: 4
id: runtime-0088
kind: runtime
type: runtime_scenario
title: Implementation workspace snapshot lifecycle
status: accepted
section: runtime_view
order: 55
version: 9
participants:
  - taskledger implement start
  - taskledger implement finish
  - taskledger validate start
  - taskledger implement snapshot refresh
trigger:
  Implementation finish records the workspace baseline that validation start
  checks.
result:
  Validation runs only when the current workspace matches the implementation
  snapshot; mismatches are recovered with implement snapshot refresh.
body_format: markdown
---

1. `implement start` checks the accepted plan and dependencies, starts the implementation run, and acquires the stage lock. It does not establish the validation baseline.
2. `implement finish` requires the running implementation and completed mandatory todos. It captures the current Git and worktree content, saves the snapshot manifest, and checks that the baseline is stable before marking the run finished and releasing the lock.
3. `validate start` compares the current workspace against the finished implementation baseline. Content drift blocks validation; staging-only changes do not.
4. To accept an intentional baseline change, use `implement snapshot refresh --reason "..."` or `validate start --refresh-implementation-snapshot --reason "..."`. Refresh records an `implementation.snapshot.refreshed` event.

**Key source**: `taskledger/services/implementation_flow.py`, `taskledger/services/workspace_snapshot.py`, and `taskledger/services/validation_flow.py`.
