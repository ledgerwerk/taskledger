---
schema_version: 4
id: content-0003
type: section
section: context_and_scope
title: Context and Scope
order: 30
status: accepted
body_format: markdown
kind: content
version: 4
---

Taskledger operates within a software development project registered by Ledgercore. The canonical project manifest is `.ledger/ledger.toml`, with Taskledger configuration at `.ledger/taskledger/config.toml`; Ledgercore resolves the Taskledger `data`, `runtime`, `logs`, and `indexes` mounts. These logical mounts, rather than a checkout-local directory boundary, identify Taskledger-owned state. Root `taskledger.toml` and `.taskledger/` are legacy migration inputs only. Taskledger does not depend on external services, databases, or network endpoints. It manages task state and opaque references, and does not provide source search or symbol-analysis operations.
