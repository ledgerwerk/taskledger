---
schema_version: 4
id: constraint-0017
type: constraint
title: File-system canonical storage with sidecar summary index
status: proposed
section: architecture_constraints
order: 20
category: technical
impact: State is file-based; query performance depends on index rebuilds.
body_format: markdown
kind: constraint
version: 4
---

Canonical task state is stored as Markdown records with YAML front matter in the Ledgercore-resolved Taskledger `data` mount, organized by the Taskledger ledger and task-bundle layout. This keeps state human-readable and diffable without tying the architecture to a checkout-local storage path. Rebuildable task and sidecar indexes live in the resolved cache `indexes` mount and can be reconstructed from canonical records. Query performance therefore depends on file scanning and derived-index rebuilding rather than a database engine.
