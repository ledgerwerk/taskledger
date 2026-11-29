---
schema_version: 4
id: runtime-0075
type: runtime_scenario
title: Git sync workflow for shared state
status: accepted
section: runtime_view
order: 60
participants:
  - taskledger sync git init
  - taskledger sync git commit
  - taskledger sync git status
  - taskledger sync git pull
  - taskledger sync git push
trigger: Developer runs taskledger sync git init to set up an external sync repo
result:
  Taskledger state is shared through a dedicated Git repository that the user
  pushes and pulls manually.
body_format: markdown
kind: runtime
version: 6
---

**Trigger**: A developer configures Git synchronization for a shared Taskledger state store.

**Flow**:

1. `taskledger sync git init` configures a Git-backed repository for the Ledgercore-resolved Taskledger `data` mount, with an optional explicit repository and project path.
2. `sync git status` and `sync git paths` inspect the resolved data location and repository state.
3. `sync git pull` and `sync git push` exchange the durable data mount through user-controlled Git operations.
4. `runtime`, `logs`, and cache `indexes` are not part of the canonical durable-data sync; indexes are rebuildable from data.

**Result**: Shared task data follows the canonical Ledgercore mount layout. The physical path is resolved by Ledgercore, not by root `taskledger.toml` or a `.taskledger/` directory. Users control Git network operations; Taskledger does not automate push or pull.
