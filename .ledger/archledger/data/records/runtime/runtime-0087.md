---
schema_version: 4
id: runtime-0087
kind: runtime
type: runtime_scenario
title: Editable plan input preflight
status: accepted
section: runtime_view
order: 35
version: 7
participants:
  - taskledger plan check
  - taskledger plan upsert
  - taskledger plan lint
  - taskledger plan review
trigger: Agent or user runs taskledger plan check and plan upsert
result: Plan is upserted with no parse errors, lint findings, or stale answers.
body_format: markdown
---

**Trigger**: An agent or user edits a plan file and runs `taskledger plan check` and `taskledger plan upsert`.

**Flow**:

1. `plan check --file plan.md` runs the pure preflight parser in `taskledger/services/plan_input.py`, returning indexed issues and parsed counts without mutating state.
2. For canonical projects, worker-pipeline settings are read from `.ledger/taskledger/config.toml` and validate `worker_step` todo tags when configured. Legacy root configuration is read only through explicit migration compatibility.
3. `plan upsert --file plan.md` (or `--from-answers`) runs the same parser, persists the plan as a `PlanRecord`, and materializes todos.
4. `plan lint --version N` checks plan structure; `plan review --version N` renders the approval brief.

**Result**: A valid plan is persisted without parse errors or stale answers, ready for explicit user approval.
