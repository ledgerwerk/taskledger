---
schema_version: 4
id: glossary-0073
type: glossary_term
title: Worker Pipeline
status: proposed
section: glossary
order: 130
term: Worker Pipeline
definition:
  An optional advisory overlay that guides fresh-context handoffs through
  sequential worker steps.
body_format: markdown
kind: glossary
version: 4
---

An optional advisory overlay that guides fresh-context handoffs through a sequence of worker steps (for example, `planner`, `tester`, `implementer`, and `reviewer`). Worker pipelines do not override lifecycle gates. For canonical projects, configuration is stored in `.ledger/taskledger/config.toml`; legacy root `taskledger.toml` settings are migration input only. The feature is implemented by `taskledger/storage/worker_pipeline_config.py` and surfaced through `taskledger pipeline show` and the `worker_pipeline` block in `taskledger next-action`.
