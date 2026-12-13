---
schema_version: 4
id: constraint-0016
type: constraint
title: Python 3.10+ with minimal ledgercore-backed dependencies
status: proposed
section: architecture_constraints
order: 10
category: technical
impact:
  Runtime stays independent of repository verification tools; dev and CI validate
  contracts without changing runtime dependencies or user-only workflow gates.
body_format: markdown
kind: constraint
version: 6
---

Runtime support remains Python 3.10+ with minimal Ledgercore-backed runtime dependencies. ContractLedger is repository-development tooling, supplied through the optional `dev` extra; production Taskledger modules do not import or depend on it. Public behavioral contracts live in Python docstrings and are checked with a package-scoped managed baseline. Intentional contract changes within an approved Taskledger task may synchronize this repository's baseline without a second human approval. CI runs scan, check, and baseline-diff commands without synchronizing. `Effects:` declarations are descriptive metadata, and CrossHair remains optional for pure, trusted targets only. Managed baseline synchronization does not change Taskledger's user-only plan approval gate.
