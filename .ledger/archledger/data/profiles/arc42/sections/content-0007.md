---
schema_version: 4
id: content-0007
type: section
section: deployment_view
title: Deployment View
order: 70
status: accepted
body_format: markdown
kind: content
version: 4
---

Taskledger is a single-node, file-system-based tool. Deployment consists of:

- **Installation**: `pip install taskledger` (PyPI) or local `pip install -e .`
- **Project initialization**: `taskledger init` registers or initializes the Ledgercore project at `.ledger/ledger.toml` and the Taskledger configuration at `.ledger/taskledger/config.toml`; canonical initialization does not create root `taskledger.toml` or `.taskledger/`
- **Runtime**: The CLI runs as a Python process and reads or writes through Ledgercore-resolved Taskledger mounts. There is no daemon or server.
- **CI integration**: Taskledger commands can be run in CI pipelines for status checks, validation, snapshot and export operations, and trace bundles
- **Agent integration**: Agent harnesses invoke Taskledger CLI commands as subprocess calls
