---
schema_version: 4
id: deploy-0039
type: infrastructure
title: Local development deployment
status: proposed
section: deployment_view
level: 1
parent: null
order: 10
environment: development
maps_building_blocks: []
body_format: markdown
kind: deploy
version: 3
---

**Node**: Developer workstation or CI runner.

**Software**:

- Python 3.10+
- taskledger (pip installed)
- Host project registered with Ledgercore

**Canonical project configuration**:

- `.ledger/ledger.toml` identifies the Ledgercore project and its mounts
- `.ledger/taskledger/config.toml` contains Taskledger configuration
- `.ledger/ledger.local.toml` is an optional machine-local override

**Storage**:

- Taskledger durable Markdown records use the Ledgercore-resolved `data` mount
- Rebuildable task and sidecar indexes use the resolved cache `indexes` mount
- `runtime` and `logs` are separate resolved mounts for local runtime state and diagnostics
- Physical mount paths are resolved by Ledgercore rather than fixed by Taskledger

Root `taskledger.toml` and `.taskledger/` are legacy migration inputs, not the current deployment layout.

**Network**: None required for normal local operation.

**Installation**: `pip install taskledger` or `pip install -e .` from source. Single entry point: `taskledger` CLI.
