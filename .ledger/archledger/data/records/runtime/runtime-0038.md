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
version: 7
---

Doctor checks that each change record references an implementation run belonging to the same task. Missing runs and non-implementation runs are reported with repair hints. A Git-backed change scan is implementation evidence; it does not repair earlier run attribution.

`taskledger repair change-runs` previews records without implementation provenance and returns a fingerprinted plan ID. Applying the reviewed plan requires `--apply`, `--plan-id`, and `--reason`, plus an idle task with no lock or running run and task event logging enabled. If the plan has drifted, apply is refused. The repair preserves the original record bytes in a `repair.change_run_reconciliation` audit event before removing the change sidecars and their task references and rebuilding indexes. It does not infer a replacement run. Legacy planning command records also have a targeted `taskledger repair planning-command-changes` flow.

**Key source**: `taskledger/services/doctor.py`, `taskledger/services/doctor_checks/task_checks.py`, and `taskledger/services/task_repair.py`.
