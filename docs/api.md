# taskledger API contract

This repository exposes a task-first public API. The supported modules are:

- `taskledger.errors`
- `taskledger.api.project`
- `taskledger.api.tasks`
- `taskledger.api.plans`
- `taskledger.api.questions`
- `taskledger.api.task_runs`
- `taskledger.api.reviews`
- `taskledger.api.introductions`
- `taskledger.api.locks`
- `taskledger.api.handoff`
- `taskledger.api.releases`
- `taskledger.api.work_history`
- `taskledger.api.repair`
- `taskledger.api.storage`
- `taskledger.api.sync`
- `taskledger.api.maintenance`

## Import boundary

Consumers must not import from:

- `taskledger.storage`
- `taskledger.storage.*`
- `taskledger.services`
- `taskledger.domain`

If a capability is missing, add it under `taskledger.api.*`.

## Global rule

All workspace-bound public entrypoints accept `workspace_root: Path` as the first
argument.

Task records keep local IDs as canonical persisted identity. Cross-ledger refs
(`<ledger.code>:<local_id>`) are derived in output payloads and must not be
persisted as `global_id` fields in canonical task records.

## Canonical errors

```python
from taskledger.errors import (
    TaskledgerError,
    LaunchError,
    InvalidPromptError,
    UnsupportedAgentError,
    AgentNotInstalledError,
)
```

## Public modules

### `taskledger.api.project`

- `init_project`
- `project_status`
- `project_status_summary`
- `project_doctor`
- `project_export`
- `project_import`
- `project_export_archive`
- `project_import_archive`
- `project_snapshot`
- `project_tree`

### `taskledger.api.tasks`

- `create_task`
- `record_completed_task`
- `show_active_task`
- `activate_task`
- `deactivate_task`
- `clear_active_task`
- `resolve_active_task`
- `list_task_summaries`
- `show_task`
- `edit_task`
- `cancel_task`
- `uncancel_task`
- `close_task`
- `archive_task`
- `unarchive_task`
- `create_follow_up_task`
- `list_archived_task_summaries`
- `add_requirement`
- `remove_requirement`
- `waive_requirement`
- `add_file_link`
- `file_status`
- `remove_file_link`
- `list_file_links`
- `refresh_file_baseline`
- `add_todo`
- `start_todo`
- `set_todo_done`
- `show_todo`
- `todo_status`
- `next_todo`
- `task_dossier`
- `render_task_report`
- `TaskReportOptions`
- `export_task_markdown`
- `TaskMarkdownExportOptions`
- `next_action`
- `can_perform`
- `reindex`
- `repair_task_record`
- `repair_orphaned_planning_run`
- `repair_planning_command_changes`
- `repair_non_implementation_changes`

### `taskledger.api.plans`

- `start_planning`
- `propose_plan`
- `plan_template`
- `upsert_plan`
- `check_plan_input`
- `plan_input_schema_text`
- `PlanReviewOptions`
- `build_plan_review_payload`
- `render_plan_review`
- `export_plan`
- `amend_plan`
- `regenerate_plan_from_answers`
- `materialize_plan_todos`
- `list_plan_versions`
- `show_plan`
- `diff_plan`
- `lint_plan`
- `plan_guidance`
- `approve_plan`
- `reject_plan`
- `revise_plan`
- `run_planning_command`

Planning guidance API example:

```python
from pathlib import Path

from taskledger.api.plans import plan_guidance

payload = plan_guidance(Path.cwd(), "task-0001")
# payload includes: kind, task_id, has_project_guidance, guidance, profile, question_policy
```

### `taskledger.api.questions`

- `add_question`
- `add_questions`
- `list_questions`
- `list_open_questions`
- `answer_question`
- `answer_questions`
- `dismiss_question`
- `question_status`

### `taskledger.api.task_runs`

- `start_implementation`
- `touch_external_work`
- `restart_implementation`
- `resume_implementation`
- `refresh_implementation_snapshot`
- `log_implementation`
- `add_implementation_deviation`
- `add_implementation_artifact`
- `add_change`
- `scan_changes`
- `run_implementation_command`
- `run_validation_command`
- `finish_implementation`
- `show_task_run`
- `resume_validation`
- `start_validation`
- `add_validation_check`
- `validation_status`
- `waive_criterion`
- `finish_validation`
- `list_runs`
- `list_changes`

`touch_external_work` resolves an exact initialized target and captures its baseline before direct editor writes. Implementation and validation command APIs can capture target-local records automatically when `command_cwd` points at an eligible external project. Target discovery is bounded and read-only; it does not initialize unregistered projects.

The `taskledger implement external list` and `taskledger implement external resolve` commands manage origin-run target decisions. Resolution supports only `not-in-scope`, requires an exact target UUID and a reason, and records a snapshot-bound user decision in the origin manifest. It does not create destination work or modify target files. Explicit or evidence-bearing targets must use normal ExternalWork finalization, and implementation finish rechecks each resolution against current target identity, snapshot, and evidence.

### `taskledger.api.reviews`

- `record_code_review`
- `list_code_review_records`
- `show_code_review`

### `taskledger.api.introductions`

- `create_introduction`
- `list_introductions`
- `resolve_introduction`
- `link_introduction`

### `taskledger.api.locks`

- `show_lock`
- `break_lock`
- `list_locks`
- `load_active_locks`

### `taskledger.api.handoff`

- `render_handoff`
- `create_handoff`
- `list_all_handoffs`
- `show_handoff`
- `claim_handoff_api`
- `close_handoff_api`
- `cancel_handoff_api`
- `create_review_handoff`
- `release_handoff_api`
- `retarget_handoff_api`

Current focused-context signatures:

```python
render_handoff(
    workspace_root: Path,
    task_ref: str,
    *,
    mode: str | None = None,
    context_for: str | None = None,
    worker_step_id: str | None = None,
    scope: str | None = None,
    todo_id: str | None = None,
    focus_run_id: str | None = None,
    format_name: str = "markdown",
) -> str | dict[str, object]

create_handoff(
    workspace_root: Path,
    task_ref: str,
    *,
    mode: str | None = None,
    context_for: str | None = None,
    worker_step_id: str | None = None,
    scope: str | None = None,
    todo_id: str | None = None,
    focus_run_id: str | None = None,
    intended_actor_type: str | None = None,
    intended_actor_name: str | None = None,
    intended_harness: str | None = None,
    summary: str | None = None,
    next_action: str | None = None,
    actor: ActorRef | None = None,
    harness: HarnessRef | None = None,
) -> dict[str, object]
```

Focused handoffs store the generated Markdown context snapshot in the handoff
record body and return compact metadata, including `context_hash` and
`context_path`. When `worker_step_id` is supplied, taskledger derives the
handoff mode and context from the configured worker step, persists
`worker_step_id` in the handoff record, and includes the resolved worker-step
details in JSON context payloads.

### `taskledger.api.releases`

- `list_release_records`
- `show_release`
- `tag_release`

### `taskledger.api.work_history`

- `list_work_history`: local completed tasks and independent ExternalWork records,
  without resolving origin projects
- `release_work_history`: completed local-work projection for one release interval,
  with incomplete external work omitted

The history projection is read-only and does not change task, active-task, todo,
or dependency collections.

`list_work_history` reads only the selected project's local records. ExternalWork items retain their status and evidence references; the API does not open origin repositories. Use `taskledger --root TARGET --json history` and `taskledger --root TARGET --json doctor` to inspect target history and diagnose incomplete evidence. Origin-side run manifests are available through `taskledger task report TASK_REF --section external-work`.

### `taskledger.api.storage`

- `storage_where`
- `storage_path`
- `storage_validate`
- `storage_set`
- `storage_clear_override`
- `sync_preflight`
- `sync_status`
- `sync_commit`

### `taskledger.api.sync`

- `sync_git_init`
- `sync_git_paths`
- `sync_git_status`
- `sync_git_import_local`
- `sync_git_commit`
- `sync_git_export_local`
- `sync_git_pull`
- `sync_git_push`
- `sync_git_sync`
- `sync_git_hooks_install`
- `sync_git_hooks_status`
- `sync_git_hooks_uninstall`

### `taskledger.api.maintenance`

- `garbage_collect`

`garbage_collect(workspace_root, *, scope="all", task_id=None, older_than=None, apply=False, reason="")` reports eligible cache, runtime snapshot, and unreferenced artifact files. It is dry-run by default. Evidence/runtime deletion requires `apply=True` and a non-empty `reason`; canonical task records are never targets.

### `taskledger.api.repair`

- `repair_project_identity`
- `repair_locks`
- `repair_allocations`
- `repair_allocation_conflicts`
- `repair_active_task`
- `list_allocation_repair_transactions`
- `recover_allocation_repair_transaction`
- `audit_allocation_repairs`
- `reconcile_allocation_tombstone`
- `repair_task_relation`

`repair_allocation_conflicts` plans or applies a fingerprinted identity-conflict
batch. Tombstone retirement requires an explicit `allow_unverifiable` plan
posture and non-empty apply reason; a committed selector-scoped repair can
return expected remaining conflicts with `ledger_healthy: false`.

Allocation transaction and active-task recovery APIs use reviewed plans and explicit reasons for mutation. Transaction listing, diagnosis, and dry-run plans do not mutate canonical state. Never use these exceptional recovery APIs as normal lifecycle shortcuts.

## CLI reference

The registered CLI inventory and command grammar are maintained in
[`command_contract.md`](command_contract.md). The supported CLI categories and
agent path are summarized in [`public_surface.md`](public_surface.md). The CLI
uses root-level `--root` and `--json` options. `--cwd` is not part of the
supported contract.
