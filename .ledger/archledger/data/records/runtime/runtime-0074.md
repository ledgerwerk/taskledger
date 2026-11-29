---
schema_version: 4
id: runtime-0074
type: runtime_scenario
title: Branch-scoped ledger selection and fork
status: accepted
section: runtime_view
order: 50
participants:
  - taskledger ledger fork
  - taskledger ledger adopt
  - taskledger ledger status
trigger:
  Developer creates a long-lived Git branch and runs taskledger ledger fork
  REF
result:
  Legacy branch-scoped task state uses .taskledger/ledgers only for projects
  without canonical Ledgercore registration.
body_format: markdown
kind: runtime
version: 7
---

This scenario describes legacy branch-scoped ledgers only. It applies to projects without canonical Ledgercore registration and is migration-era behavior, not the current storage model.

**Trigger**: A developer in a legacy project runs `taskledger ledger fork REF` while preparing branch-local task state.

**Flow**:

1. The legacy command records the selected ledger in root `taskledger.toml` and creates branch-scoped state under `.taskledger/ledgers/<ledger_ref>/`.
2. Default legacy commands read and write only the selected branch ledger.
3. Duplicate logical task IDs can exist in separate legacy ledgers.
4. `taskledger ledger adopt` copies a selected task into the current legacy ledger when needed.

**Result**: This legacy layout is an explicit migration input. Canonical projects instead use `.ledger/ledger.toml`, `.ledger/taskledger/config.toml`, and Ledgercore-resolved mounts; they do not create or use the legacy paths.
