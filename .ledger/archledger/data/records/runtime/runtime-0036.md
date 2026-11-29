---
schema_version: 4
id: runtime-0036
type: runtime_scenario
title: Lock acquisition, heartbeat, and release
status: accepted
section: runtime_view
order: 20
participants:
  - plan start
  - implement start
  - validate start
  - implement finish
  - validate finish
  - lock show
trigger: Service calls _start_run for planning implementation or validation
result:
  Active stage lock and run are paired; release happens on finish or explicit
  break.
body_format: markdown
kind: runtime
version: 6
---

**Key source**: `taskledger/services/run_store.py` (`_start_run`), `taskledger/storage/locks.py`, `taskledger/domain/lock.py`.
