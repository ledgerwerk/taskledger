---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.8.6
kind: added
summary: Added focused implementation work with linked evidence and explicit completion
  from passing checks
status: accepted
audience: null
scopes: []
source_refs:
- git:c77b22213d59ceeca3d825e61e980616d25d0518
paths:
- docs/api.md
- docs/command_contract.md
- skills/taskledger/SKILL.md
- taskledger/api/tasks.py
- taskledger/cli_implement.py
- taskledger/cli_todo.py
- taskledger/command_inventory_rows.py
- taskledger/command_inventory_types.py
- taskledger/domain/sidecars.py
- taskledger/services/change_tracking.py
- taskledger/services/handoff.py
- taskledger/services/implementation_flow.py
- taskledger/services/navigation.py
- taskledger/services/plan_editing.py
- taskledger/services/plan_input.py
- taskledger/services/plan_lint.py
- taskledger/services/plan_template.py
- taskledger/services/task_collections.py
- taskledger/services/workflow_guidance.py
- tests/test_command_inventory.py
- tests/test_compatibility_baseline.py
- tests/test_docs_and_skill.py
- tests/test_execution_disposition.py
- tests/test_plan_todo_granularity.py
- tests/test_todo_focus.py
issues: []
prs: []
sources:
- git:c77b22213d59ceeca3d825e61e980616d25d0518
contributors:
- '@holgern'
breaking: false
internal: false
order: 1
---
