---
schema_version: 4
id: runtime-0077
type: runtime_scenario
title: Migration, reindex, and doctor interaction
status: accepted
section: runtime_view
order: 80
participants:
  - taskledger doctor
  - taskledger migrate
  - taskledger reindex
trigger:
  Developer upgrades taskledger and runs taskledger doctor which reports storage
  version mismatch
result:
  Storage layout is upgraded to TASKLEDGER_STORAGE_LAYOUT_VERSION with audit;
  indexes are rebuilt; doctor passes cleanly.
body_format: markdown
kind: runtime
version: 7
---

**Key source**: `taskledger/storage/task_directory_migration.py`, `taskledger/storage/task_identity.py`, `taskledger/storage/task_layout.py`, `taskledger/storage/task_store.py`, and the `taskledger/services/doctor.py` facade.
