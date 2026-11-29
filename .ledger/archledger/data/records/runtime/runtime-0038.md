---
schema_version: 4
id: runtime-0038
type: runtime_scenario
title: Doctor integrity check
status: accepted
section: runtime_view
order: 40
participants:
  - taskledger doctor
  - taskledger doctor locks
  - taskledger doctor schema
  - taskledger doctor indexes
trigger: User runs taskledger doctor
result: Structured diagnostics with severity, code, message, and repair hints.
body_format: markdown
kind: runtime
version: 6
---

**Key source**: `taskledger/services/doctor.py` (facade), `taskledger/services/doctor_checks/project_inspection.py`, `taskledger/services/doctor_checks/lock_inspection.py`, `taskledger/services/doctor_checks/schema_inspection.py`, `taskledger/services/doctor_checks/index_inspection.py`, `taskledger/services/doctor_checks/task_checks.py`, and `taskledger/services/doctor_checks/migration_checks.py`.
