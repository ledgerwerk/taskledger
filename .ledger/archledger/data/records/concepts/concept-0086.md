---
schema_version: 4
id: concept-0086
kind: concept
type: concept
title: Implementation workspace snapshot
status: accepted
section: cross_cutting_concepts
order: 75
version: 8
applies_to:
  - taskledger implement start
  - taskledger implement finish
  - taskledger validate start
  - taskledger implement snapshot refresh
body_format: markdown
source_refs.1: "path: taskledger/services/implementation_flow.py

  role: implements

  reason: Persists snapshot metadata on implementation run

  test_refs: tests/test_implementation_checks.py"
---

The finished implementation run owns the validation baseline. `taskledger implement finish` stores Git and content fingerprints and a reference to the `worktree-content:v1` manifest. The manifest tracks per-path status, kind, size, and content hash. Snapshot capture excludes the legacy `.taskledger/` root and Ledgercore-resolved Taskledger data, runtime, logs, and indexes inside the worktree, so writing ledger state does not invalidate the baseline.

Implementation command records capture their own workspace fingerprint. That fingerprint is evidence of what the command ran against, not a substitute for the finish baseline. Validation checks the finish baseline before it starts. An explicit snapshot refresh with a reason records old and new snapshot details and appends an audit event.
