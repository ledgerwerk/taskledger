---
schema_version: 4
id: block-0032
type: black_box
title: Services Layer
status: proposed
section: building_block_view
level: 1
parent: block-0029
order: 30
interfaces:
  - Typed lifecycle, coordination, recovery, and read-model functions
location:
  - taskledger/services/
fulfilled_requirements: []
risks: []
tags: []
body_format: markdown
kind: block
version: 5
---

The service layer coordinates domain policies and canonical records through focused lifecycle, recovery, read-model, and diagnostic owners. Planning uses `planning_flow.py` with dedicated plan input, review, lint, and materialization modules; implementation and validation use `implementation_flow.py`, `validation_flow.py`, and `workspace_snapshot.py`. Task lifecycle operations are split across `task_lifecycle.py`, `task_collections.py`, `task_queries.py`, `task_views.py`, and `run_store.py`; the former `services/tasks.py` facade has been removed. Handoffs, navigation, task capability checks, report rendering, worker-pipeline overlays, event logging, archive/export, and dashboards have dedicated service modules. `doctor.py` is a thin facade over focused `doctor_checks/` modules. `taskledger.api.*` defines the supported Python API boundary, while CLI modules register command groups and translate arguments into API or service calls.
