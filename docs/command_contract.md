# CLI Command Contract

Taskledger uses a task-first command grammar:

```text
taskledger [--root PATH] [--json] <area> <verb> [RESOURCE_REF] [--task TASK_REF] [options]
```

## Global Options

- `--root PATH` selects the workspace root.
- `--json` is root-level only and must appear before the command group.
- Command-local `--json` options are not part of the public contract.

The global `--cwd` option was removed in v0.7.0. `--cwd PATH` is command-local and supported only by `implement command` and `validate command`; `--root` still selects the origin workspace.

## Task Scoping

Task-scoped workflow commands default to the active task. Use
`--task TASK_REF` when explicitly targeting another task.

```bash
taskledger plan start
taskledger plan start --task task-0001
taskledger implement resume --task task-0001 --reason "Reacquire implementation lock."
taskledger implement restart --task task-0001 --summary "Fix validation findings."
taskledger implement finish --task task-0001 --summary "Implemented."
taskledger implement snapshot refresh --task task-0001 --reason "Accept current workspace as the implementation snapshot."
taskledger review record --task task-0001 --result pass --summary "No blocking issues."
taskledger validate status --task task-0001
```

Task-resource commands accept the task as their direct positional resource:

```bash
taskledger task show task-0001
taskledger task cancel task-0001 --reason "Duplicate"
taskledger task archive task-0001 --reason "Hide historical task"
taskledger task unarchive task-0001 --reason "Restore task"
taskledger task report task-0001
taskledger task report task-0001 --section external-work
taskledger task show tl:task-0001
taskledger task show tl-task-0001
```

Reference parsing helpers are available:

```bash
taskledger ref show task-0001
taskledger ref parse TL-TASK-0001
```

Fresh-session and monitoring commands are top-level read surfaces:

```bash
taskledger usage [TASK_REF] [--task TASK_REF] [-q]
taskledger --json usage
taskledger monitor [TASK_REF] [--task TASK_REF] [--refresh-seconds 2] [--once] [--max-events 10] [--max-ready 10] [--plain] [--no-clear]
taskledger history
```

`taskledger history` is project-scoped and does not require an active task.
It combines local completed tasks with ExternalWork records. Each item includes
provenance and evidence references. It never opens an origin project.
ExternalWork remains outside task lists, active-task selection, todo selection,
dependencies, and task-only counts.
Optional positional task refs are not supported for workflow commands.

## Plan guidance command

`taskledger plan guidance` is a read-only planning helper command that always
prints built-in plan-input guidance. When a project prompt profile is configured
it appends project-local advisory guidance:

```bash
taskledger plan guidance [--task TASK_REF] [--format markdown|json]
```

Rules:

- defaults to the active task when `--task` is omitted;
- `--format` accepts only `markdown` or `json`;
- when a planning run is active, it records a one-time guidance-view marker for
  that run and appends a `plan.guidance.viewed` event;
- root `--json` continues to return the standard CLI success/error envelope;
- `has_project_guidance` indicates whether a project prompt profile exists,
  not whether any guidance is available. Built-in guidance is always returned.

The command payload shape is:

- `kind`
- `task_id`
- `has_project_guidance`
- `guidance`
- `profile`
- `question_policy`

## Plan revision commands

`taskledger plan export` renders an editable plan draft outside durable
storage, and `taskledger plan amend` applies structured plan-review edits:

```bash
taskledger plan export [--task TASK_REF] [--version latest|N] [--file PATH] [--overwrite] [--stdout]
taskledger plan amend [--task TASK_REF] [--drop-criterion CRITERION_ID ...] [--drop-todo TODO_ID ...] [--remove-file PATH ...] --reason "..."
taskledger plan upsert [--task TASK_REF] [--file PATH] [--auto-revise]
```

Plan revision preparation should happen before submitting a revision, so export or
check failures do not leave an active planning run:

```bash
taskledger plan export --version latest --file ./plan.revision.md
# edit ./plan.revision.md
taskledger plan check --file ./plan.revision.md
taskledger plan upsert --auto-revise --file ./plan.revision.md
```

When an edited `./plan.md` already exists, check and submit it directly with
`plan upsert --auto-revise --file ./plan.md`; do not export over it. Auto-revision
proposes a version only. Explicit user approval is still required before
implementation.

`taskledger plan revise --task TASK_REF` also supports a deliberate transition from
implementation. It stops the matching owned implementation run, releases its
lock, preserves todo history, and returns the task to planning. Submit and
explicitly approve the revised proposal again before implementation. Do not use
this transition merely to prepare an export.

Plan proposal commands that accept `--file` reject file paths under
`.taskledger/` because that directory is private durable ledger state.

## Plan check command

`taskledger plan check` validates editable plan input without creating,
revising, proposing, accepting, locking, or releasing anything:

```bash
taskledger plan check [--task TASK_REF] [--file PATH] [--strict]
```

Rules:

- `--file` defaults to `plan.md` when omitted;
- `--strict` upgrades unknown-field warnings to errors and fails on any warning;
- task context is optional; `task_id` appears in the payload when resolvable;
- JSON uses the root `--json` option:
  ```bash
  taskledger --json plan check --file ./plan.md
  ```

Payload shape:

- `kind` (`plan_input_check`)
- `task_id`
- `passed`
- `strict`
- `summary` (`{errors, warnings}`)
- `issues`
- `parsed`

## Plan schema command

`taskledger plan schema` prints the editable plan input schema and one valid
example:

```bash
taskledger plan schema
```

Payload shape:

- `kind` (`plan_input_schema`)
- `schema`

## Plan review command

`taskledger plan review` is a read-only approval-facing plan renderer:

```bash
taskledger plan review [--task TASK_REF] [--version N] [--format markdown|json] [-o PATH]
```

Rules:

- defaults to the active task when `--task` is omitted;
- defaults to the latest proposed plan in `plan_review` stage when `--version` is omitted;
- renders Markdown by default and can emit JSON-formatted content with `--format json`;
- when `-o/--output` is provided, writes rendered content to a file path.

Taskledger stores task-local work state and opaque links. Cross-ledger
semantics belong to an organizer such as ledgerdeck.

Relevant commands for external artifact references:

```bash
taskledger link add --url specs/behavior/features/checkout/payment.feature --label "behavior spec"
taskledger file link specs/behavior/features/checkout/payment.feature --kind doc --label "behavior spec"
taskledger validate check --criterion ac-0001 --status pass --evidence "pytest tests/test_checkout_payment.py::test_payment_flow"
```

Rules:

- Links are opaque. Taskledger does not parse or interpret linked files.
- Validation evidence is recorded through generic `validate check`.

- `validate command -- ...` records managed validation command evidence during an active validation run.
- `validate resume --task TASK --reason "..."` restores the lock for the latest running validation run after a lock was removed; add `--repair-expired-lock` only for its matching expired validating lock. Resume preserves existing checks and command evidence and never starts a second run.
- A non-zero validation command does not create a `ValidationCheck`; explicitly classify and record criteria with `validate check`.
- A passing implementation command may be adopted explicitly as validation evidence with `validate check --from-implementation-check CHECK_ID` only when Taskledger reports an exact final/current workspace snapshot match.
- This is evidence reuse, not a generic command cache. Rerun validation when fresh execution or external runtime state matters.

## Archive import lock policy

Archive imports support explicit lock handling:

```bash
taskledger import ./taskledger-transfer.tar.gz --replace [--lock-policy drop|quarantine|keep]
taskledger import ./taskledger-task-<project>-<ledger>-task-0040-<ts>.tar.gz [--id-policy preserve|renumber-on-conflict|fail-on-conflict]
```

The default is `quarantine` so imported source-machine runtime locks are not
restored as active `lock.yaml` files. `keep` is diagnostic-only behavior
for full-fidelity lock restoration.

## Transfer archive manifest contract

Transfer archives include both machine identity and human-readable metadata:
`manifest.project.name` and `manifest.project.slug` are display metadata,
while `manifest.project.uuid` remains the safety identity.

```json
{
  "project": {
    "uuid": "<project_uuid>",
    "name": "<project_name>",
    "slug": "<project_slug>",
    "ledger_ref": "<ledger_ref>"
  }
}
```

Import compatibility is backward-safe: older archives that only contain
`project.uuid` and `project.ledger_ref` remain valid. UUID comparison is
still authoritative for import safety.

`taskledger import --dry-run` must not mutate taskledger state for either
archive or JSON payload imports.

## Export task selection

Taskledger export supports full-ledger and task-scoped archives:

```bash
taskledger export
taskledger export ./backup.tar.gz
taskledger export --task task-0040
taskledger export task-0040
taskledger export task-0040 -o ./task0040.tar.gz
```

## Positional Resource Refs

Positional refs are reserved for the direct resource being changed or shown:

```bash
taskledger task create TITLE [options]
taskledger task record TITLE [options]
taskledger task activate TASK_REF
taskledger task follow-up PARENT_REF TITLE [options]
taskledger todo done TODO_ID --task TASK_REF --evidence "pytest -q"
taskledger question answer QUESTION_ID --task TASK_REF --text "Yes."
taskledger handoff show HANDOFF_ID --task TASK_REF
taskledger require add REQUIRED_TASK_REF --task TASK_REF
taskledger release show 0.4.1
```

## Release commands

Release boundaries are durable project records, not task lifecycle states:

```bash
taskledger release tag 0.4.1 --at-task task-0030 --note "0.4.1 released"
taskledger release list
taskledger release show 0.4.1
```

`release tag` writes a durable release record under the project's
`releases/` directory. Release boundaries must point to done tasks.
Taskledger does not provide changelog entry, changelog context, or
[docs/changelog.md](changelog.md) build commands; those belong to the separate `releaseledger`
tool. Load both skills when cross-ledger release notes need task context.

`release show` and the `release tag` result also include a read-only
`work_projection`. It contains completed local task and ExternalWork evidence
within that release boundary. Incomplete ExternalWork is excluded, and successive
release projections do not count the same completed ExternalWork twice.

## Project-scoped storage

Taskledger maintains one active task namespace per project. Git branches, worktrees,
and checkout-local paths do not select separate task histories. Existing layout-6
data must be migrated with `ledgermigrate`:

```bash
ledgermigrate inspect --tool taskledger --project .
ledgermigrate plan --tool taskledger --project . --output /tmp/taskledger-migration.json
ledgermigrate apply --plan /tmp/taskledger-migration.json
taskledger doctor
```

Taskledger detects historical layouts but does not plan or apply them. Source
namespace references remain migration provenance, not runtime selectors. When
doctor reports `TASKLEDGER_MIGRATION_REQUIRED`, use the Ledgermigrate handoff
commands shown above, then rerun `taskledger doctor`. Taskledger exposes no
historical migration or recovery commands.

Taskledger also exposes local storage discovery and sync helpers:

```bash
taskledger storage where
taskledger sync preflight
taskledger sync status
taskledger sync commit --message "Sync project-a taskledger state"
taskledger export --output ./taskledger-transfer.tar.gz
taskledger import ./taskledger-transfer.tar.gz --dry-run
taskledger sync git status
taskledger sync git init --repo ../taskledger-state --project-path project-a
taskledger sync git commit --message "Sync project-a taskledger state"
cd "$(taskledger sync git cd)"
git pull --ff-only
git push
taskledger sync git hooks install
taskledger sync git hooks status
taskledger sync git hooks uninstall
```

Rules:

- `storage where` is read-only and reports the resolved workspace root,
  config path, `taskledger_dir`, project identity, storage layout, Git detection,
  and active lock count.
- Historical storage layouts are detected and handed off to Ledgermigrate.
- `sync preflight` performs only local checks. It must not perform network
  push/pull operations.
- `sync status` and `sync commit` operate only on the Git repository that
  contains the resolved `taskledger_dir`.
- `export` and `import` are root-level archive transfer commands; `sync`
  remains focused on storage and Git synchronization.
- `sync git` commands operate on a private external Git repository that stores
  full project taskledger state under `<repo>/<project_path>`.

## Config commands

Project config inspection and edits are available under `config`:

```bash
taskledger config list
taskledger config show
taskledger config keys
taskledger config get prompt_profiles.planning.max_required_questions
taskledger config describe prompt_profiles.planning.plan_body_detail
taskledger config set prompt_profiles.planning.max_required_questions 3
taskledger config set prompt_profiles.planning.question_policy always_before_plan
```

Rules:

- dotted keys target nested TOML tables (for example
  `prompt_profiles.planning.max_required_questions`);
- `config keys` lists available key names and path patterns;
- `config describe` provides key semantics, allowed values, defaults, and
  whether a key is explicitly set;
- `config set` accepts TOML literals (numbers, booleans, arrays, inline
  tables); when TOML parsing fails, the value is treated as a plain string;
- invalid values are rejected using standard LaunchError JSON/human envelopes.

## `next-action` result contract

`taskledger next-action` is the preferred fresh-context entrypoint for agents
and operators. It should identify the next concrete question, todo, criterion,
plan, dependency, or repair target instead of only naming a lifecycle bucket.

Human output should stay concise but actionable:

```text
todo-work: Implementation is in progress; 1 todos remain.
Next todo: todo-0001 -- Update next-action JSON payload.
Command: taskledger todo show todo-0001
Worker step: tester
Worker context: taskledger pipeline context tester
Worker handoff: taskledger handoff create --worker tester --summary "..."
Mark todo done after evidence exists: taskledger todo done todo-0001 --evidence "..."
Progress: 0/1 todos done
```

JSON output preserves the existing fields:

- `kind`
- `task_id`
- `status_stage`
- `active_stage`
- `action`
- `reason`
- `blocking`
- `next_command`

and may also include:

- `next_item` for the concrete target
- `commands` for ordered command hints with one primary command
- `progress` for question, todo, or validation queues
- `worker_pipeline` when an enabled `guided` worker pipeline has a pending
  step; this object includes `enabled`, `mode`, `next_step`,
  `context_command`, and `handoff_command`
- `template_command` plus `required_plan_fields` and
  `recommended_plan_fields` when the next step is regenerating a plan from
  answered questions
- `guidance_command` when planning guidance should be reviewed before drafting
  or regenerating a plan

Agents should inspect `next_item`, prefer `next_command` when it is safe,
avoid inventing question answers, and never mark todos done without evidence.

When a task is in `failed_validation`, `next-action` should direct agents
back to implementation with `taskledger implement restart --summary SUMMARY`.

When a task persists `planning`, `implementing`, or `validating` as its
status but `active_stage` is missing, `next-action` must not report
`The task is cancelled.` For an orphaned implementation with a still-running
latest implementation run and no active lock, it should direct agents to
`taskledger implement resume --task TASK_REF --reason "..."`.

For an implemented task whose validation is blocked by `IMPLEMENTATION_SNAPSHOT_MISMATCH`,
`next-action` must point to `validate-reconcile` and the audited recovery command
`taskledger implement snapshot refresh --reason "..."`, not to `implement restart` unless
the task is actually in `failed_validation`.
For an approved task with a non-implementation run still marked running,
`next-action` must not direct agents to `taskledger implement start`.
It should report a repair-oriented action and point to `taskledger doctor`.
Truly cancelled tasks recover through
`taskledger task uncancel --task TASK_REF --reason "..."`
to a durable non-active stage rather than directly re-entering an active stage.

Cancellation requires exactly one selector: positional `TASK_REF`, `--task TASK_REF`,
or `--active`. Combining a task reference with `--active` is a usage error.

`task uncancel --to` accepts `draft`, `plan_review`, `approved`, `implemented`, or
`failed_validation`. It restores only durable, non-active stages. `plan_review`
requires a proposed plan, `approved` an accepted plan, `implemented` a finished
implementation run, and `failed_validation` accepted-plan plus failed or blocked
validation evidence. Repair any diagnosed nonterminal orphaned run before
restoring a stage.

### Compact mutation output

Mutation commands emit compact acknowledgements instead of full task or run records.
This reduces LLM context consumption during implementation loops.

The following commands produce compact output:

- `todo add`: emits `todo_added` result with new todo, progress, and next command.
- `todo done` / `todo undone`: emits `todo_update` result with todo id, status, progress, and next command.
  Successful `todo done` renews the active implementation lease only when the
  current execution proves ownership. Read-only commands and other sessions do
  not renew it.
- `implement finish`: emits `task_lifecycle` result with task id, run id, status, and next command.

Human mode shows a one-line summary:

```text
added todo-0001 on task-0001  (0/3 done)
done todo-0001 on task-0001  (1/3 done)
finished implementation run-0001  task task-0001 -> implemented
```

JSON mode wraps the compact result in the standard success envelope with `result_type`.

For full task, run, or todo details after a mutation, use:

- `taskledger task show` or `taskledger status` for task-level detail.
- `taskledger todo show TODO_ID` for individual todo detail.
- `taskledger next-action` for the next concrete step.
- `taskledger todo next` for the next open todo.

Use `todo start TODO_ID` during implementation to establish a single durable
focus. `implement change --todo TODO_ID` and `implement command --todo TODO_ID -- ...`
accept an explicit focus; when omitted, they attach evidence to the active todo or
the next open todo. A conflicting explicit todo is rejected. `todo show` reports
owned evidence, and `todo done TODO_ID --from-check CHECK_ID` accepts a passing
check as completion evidence. Completion remains explicit and never follows merely
from a passing check.

The `next-action` result includes an additive `execution` object with `terminal`,
`continuation_required`, `requires_user_input`, `blocked_external`, and
`halt_reason`. These are advisory signals and do not replace lifecycle gates.

For Pi launchers that can provide stable execution identity, export
`TASKLEDGER_HARNESS=pi`, `TASKLEDGER_SESSION_ID` with the Pi session ID, and
`TASKLEDGER_OWNER_PID` with the long-lived harness process PID. The owner PID
must identify the harness, not a short-lived shell or Taskledger command. When
that PID is unavailable, omit it; Taskledger must not infer ownership from a
command PID or claim `active_current_execution` without proof. Identity inputs
apply when acquiring a lock and cannot retroactively prove ownership of an older
lock.

## Run and lock repair

A missing canonical task record can leave the active-task pointer and runtime lock in place. Forced deactivation clears only the dangling pointer. It does not silently remove the lock:

```bash
taskledger task deactivate --force --reason "Clear dangling active task after record loss."
taskledger repair locks
taskledger repair locks --apply --reason "Preserve and remove the orphaned runtime lock."
```

`repair locks` is dry-run by default. It reports orphan, expired, dead-process, malformed, and identity-unresolved findings separately. A readable expired lock with unresolved identity is not malformed or automatically repairable and remains a migration blocker. Inspect the dry-run before applying safe repairs; do not guess the lock owner.

`repair task-dirs` removes only empty slug directories backed by valid physical task records. It does not remove task-ID directories or incomplete allocations and does not require global identity uniqueness.

`repair change-runs` handles change records whose referenced run is missing or is not an implementation run. It is dry-run by default. Review the exact records and plan ID, then apply only that plan with a reason:

```bash
taskledger repair change-runs --task TASK_REF
taskledger repair change-runs --task TASK_REF --apply --plan-id PLAN_ID --reason "Preserve changes with no verified implementation-run owner."
```

Apply requires no active lock or running run. It removes the misattributed records from the code-change collection without assigning them to another run. Before removal, it appends the complete record data and exact original Markdown bytes to a task audit event. Doctor can then distinguish unresolved historical records from active implementation changes without inventing provenance.

Doctor also reports nonempty task allocation directories that lack `task.md`. If identity scans are skipped, Doctor still inspects runs and locks in known physical bundles. Allocation repair is dry-run by default; apply only with an explicit `--task-id` physical source or deliberate `--all` scope, the exact reviewed plan ID, and a reason. Review the physical source path separately from any display alias:

```bash
taskledger repair allocations
taskledger repair allocations --task-id task-0019
taskledger repair allocations --task-id task-0019 --apply --plan-id PLAN_ID --reason "Quarantine the reviewed physical source."
taskledger repair allocations --audit
```

The dry-run result includes top-level `apply_safe`, `plan_id`, and `next_command`,
plus `incomplete_allocations` entries containing `physical_source`, `source_kind`,
`legacy_source_id`, `source_fingerprint`, `repair_mode`, per-entry `apply_safe`,
`collision_findings`, `surviving_identity`, `planned_quarantine`, and nullable
`planned_tombstone`. Modes are `quarantine_and_tombstone` for an eligible orphan,
`quarantine_shadowed_legacy_source` for one stale legacy source with exactly one live
UUID owner, and `blocked_identity_conflict` for ambiguity. A shadowed-source repair
preserves the existing live owner and must not create a second tombstone. When any
selected entry or protection check is blocked, top-level `apply_safe` is false and `next_command` is null; do not apply the plan. Protection checks cover active-task pointers, locks, and running runs physically located in each selected source; run metadata alone does not establish physical ownership. If `active_task_pointer` is reported, rebind only to an explicitly verified UUID owner with a reviewed plan, then request a fresh allocation dry-run. Resolve lock and run blockers without bypassing lifecycle safety.

Historical allocation tombstones can also conflict with live migrated UUID tasks after the original incomplete source has already been quarantined. Use `--conflicts` to review the authoritative identity claimants; this is separate from `--all`, which targets currently incomplete directories:

```bash
taskledger --json repair allocations --conflicts
taskledger --json repair allocations --conflicts --allow-unverifiable
```

The plan classifies evidence-backed tombstone rehomes and shadowing-tombstone retirement. Retirement creates no replacement tombstone and does not invent a physical source ID. It preserves the original tombstone bytes under recovery storage, leaves the quarantine and live UUID owner unchanged, and records that the original source provenance remains unverifiable. It is applicable only when the plan is reviewed with `--allow-unverifiable` and applied with the exact `plan_id` and a non-empty reason. If using `--tombstone-id`, the same selection and override posture must be supplied again at apply:

```bash
taskledger repair allocations --conflicts --allow-unverifiable --apply --plan-id PLAN_ID --reason "Operator approved the reviewed identity-conflict recovery."
```

The full conflict set is selected by default; `--tombstone-id TASK_ID` narrows it. A committed subset reports `status: applied`, `remaining_conflicts`, and `ledger_healthy: false` without rolling back the valid selected repair. A rollback failure or pending audit replay returns non-zero and includes transaction recovery guidance. `repair allocations --audit` reports `shadow_tombstone_retired` separately while keeping the historical physical source marked unverifiable. Doctor first recommends the dry-run and does not invent an apply command before a plan exists.

Prior repairs with a misattributed tombstone can be reconciled only when event and quarantine provenance support the physical source. The dry-run is also the required review step:

```bash
taskledger repair allocations --reconcile-source-id task-0019 --tombstone-id task-0037
taskledger repair allocations --reconcile-source-id task-0019 --tombstone-id task-0037 --apply --plan-id PLAN_ID --reason "Correct the tombstone to the physical source ID."
```

Reconciliation preserves the old tombstone and quarantine payload and records an audit event. Do not delete either by hand. Use `taskledger repair allocations --audit` to inspect prior repair provenance.
Bulk allocation repair is all-or-nothing at the transaction level: every selected source is preflighted before mutation, and a staging failure rolls back the batch. A repair is successful only with `status: applied`; CLI failures return non-zero and retain counts, physical source IDs, rollback/audit errors, and recovery guidance in the structured error. Inspect journals and Doctor rather than interpreting partial output as success.

Interrupted transactions can be listed and reviewed without mutation. Recovery uses a fresh fingerprint over the journal and observed paths:

```bash
taskledger --json repair allocations --transactions
taskledger --json repair allocations --recover TRANSACTION_ID
taskledger repair allocations --recover TRANSACTION_ID --apply --plan-id PLAN_ID --reason "Recover the reviewed transaction."
```

Incomplete staging proposes rollback; `audit_pending` proposes audit-event replay. Do not edit transaction journals directly.

`repair active-task` recovers a damaged active-task pointer with a reviewed plan:

```bash
taskledger --json repair active-task --action clear
taskledger --json repair active-task --action rebind --target-uuid TASK_UUID
taskledger repair active-task --action clear --apply --plan-id PLAN_ID --reason "Clear the proven missing reference."
```

Clear is allowed only for a proven missing task reference. Rebind requires an explicit, uniquely verified UUIDv7 target; ambiguous, malformed, protected, and changed state remains blocked. Apply preserves an exact-byte backup, compares the reviewed bytes, journals the change, and emits an audit event. Run Doctor afterward.

`repair relation` backfills a known relationship UUID for one UUID task bundle or requirement sidecar. It is dry-run by default; apply only the exact reviewed plan:

```bash
taskledger repair relation --task-uuid TASK_UUID --field parent_task_uuid
taskledger repair relation --task-uuid TASK_UUID --field parent_task_uuid --apply --plan-id PLAN_ID --reason "Backfill the reviewed parent UUID."
```

## Maintenance garbage collection

`taskledger maintenance gc` is an explicit maintenance operation and is dry-run by default:

```bash
taskledger maintenance gc
taskledger maintenance gc --scope artifacts --task task-0042 --older-than 30d
taskledger maintenance gc --apply --scope runtime --older-than 14d --reason "Prune retained terminal snapshots."
```

Scopes are `all`, `runtime`, `artifacts`, and `cache`. Default retention is 14 days for terminal workspace snapshots, 30 days for unreferenced artifacts, and 7 days for quarantined cache generations. `--older-than` overrides the selected scopes. `--task` limits runtime/artifact cleanup to one canonical task ID and cannot be used with cache cleanup.

Artifact cleanup marks references from canonical task, run, todo, check, review, handoff, event, and agent-log records. Only old unreferenced artifacts owned by terminal, unlocked work are eligible. Runtime cleanup targets detailed manifests for terminal runs whose canonical summary hashes remain. Cache cleanup removes only old quarantined index generations, never the active indexes. Evidence/runtime deletion requires both `--apply` and `--reason`; every apply writes a durable report and attempts a project-level audit event. Canonical task history is never a GC target, and task completion does not run GC.

## Managed command wrappers

`plan command` and `implement command` mirror the inner command exit code by
default. Both wrappers pass the argument vector after `--` to the child without a
shell. They execute the child from the CLI invocation directory, or the explicit
`--root` directory, even when Taskledger discovers an ancestor workspace root for
ledger state, artifacts, and logs.

`implement command` and `validate command` accept a command-local `--cwd PATH` before `--`. It overrides only the child working directory. Relative paths resolve from the CLI invocation directory; `--root` continues to select the origin Taskledger project.

When `--cwd` resolves to another repository, Taskledger requires its exact root to be an initialized, unambiguous project. Implementation commands capture the target baseline and create or reuse its local ExternalWork record before execution. Validation commands retain each target-local attempt and bounded, redacted output. Target-local virtualenvs take precedence over the caller's inherited virtualenv. Missing or ambiguous targets fail before command execution. Direct editor writes still require `implement touch --path PATH` before the first write.
Automatic discovery is read-only and bounded to the origin repository, its immediate siblings, nested repositories, known Git worktrees, and explicitly encountered targets. It is limited by depth, candidate, entry, and time budgets and never initializes a project or follows symlinks. Eligibility requires an exact initialized canonical project root, a unique project identity, and writable data and runtime mounts. A truncated or ambiguous discovery is not exhaustive and must not be treated as successful attribution.

`implement external list` reads only origin-run baselines and directly checks each recorded locator. `implement external resolve --task TASK --target UUID --disposition not-in-scope --reason REASON` records one exact target decision in the origin manifest only. Exclusion is limited to discovered targets with changed content and no linked target record or attributable evidence. Explicit touches, commands, validations, changes, missing targets, and ambiguous identity must be finalized or repaired through their normal evidence path, never excluded. Committing or cleaning a worktree does not erase its baseline content delta. `--replace-stale` retains the previous decision and is allowed only after the target snapshot changed. A resolved target cannot receive implementation or validation evidence later in the same run.

Target identity for `implement external resolve` is verified exactly: the recorded locator must resolve to the exact initialized canonical project root with the expected project UUID, and missing, symlinked, nested, or changed-identity locators fail closed with the expected and observed identity. A Git worktree is not automatically an initialized Taskledger project: additional linked worktrees without an initialized project and confirmed stale or prunable worktree metadata never block resolution and are never pruned or repaired. Distinct initialized roots carrying the same expected UUID remain a blocking identity conflict. Incomplete identity verification (truncated discovery, Git enumeration failure or timeouts, malformed listings, and unreadable or symlinked auxiliary roots) refuses the decision instead of persisting it. `--replace-stale` replaces only a stale snapshot decision after full identity verification; it never bypasses identity or discovery checks.

Managed command artifacts are bounded by the project `artifact_max_bytes` setting, defaulting to the 20,000,000-byte hard ceiling. Oversized persisted evidence is marked and retains both its beginning and end; only the durable artifact is truncated, not the child command's exit code or CLI stdout/stderr contract.
`validate command` uses the same managed execution behavior during an active validation run, but records command evidence only. It never automatically maps a non-zero child exit to a criterion result.

Managed commands preserve the caller environment, but resolve child executable lookup deterministically. For origin-project commands, a usable inherited `VIRTUAL_ENV` takes precedence. For explicit external targets, Taskledger removes the inherited virtualenv activation and checks `<command-cwd>/.venv`, `<command-cwd>/venv`, then the target root's `.venv` and `venv`. A candidate must contain `pyvenv.cfg` and a platform-appropriate Python executable. For an auto-detected environment, only the child environment is changed: its scripts directory is prepended to `PATH`, `VIRTUAL_ENV` is set, and inherited `PYTHONHOME` is removed. If no target-local candidate is valid, the remaining inherited environment is used. `PYTHONPATH` is preserved. No environment values are stored in ExternalWork evidence. This does not rewrite argv, invoke a shell, change the parent environment, or activate project environments for Taskledger's internal subprocesses. Portable commands such as `python -m pytest`, `pytest`, `ruff`, and `mypy` remain valid.

Captured stdout and stderr are included in the command result. Human mode emits
those streams before the recorded-command summary, while JSON mode keeps them only
inside the single JSON result envelope. The result and managed-shell log also record
the child cwd. `--allow-failure` changes only the wrapper exit code; the recorded
child exit code and failed check remain unchanged.

Use `--allow-failure` when you intentionally want to record a non-zero inner
exit code while returning wrapper exit code `0`:

```bash
taskledger plan command -- pytest tests/ -q
taskledger plan command --allow-failure -- pytest tests/ -q
taskledger implement command -- ruff check --config=.ruff.toml .
taskledger implement command --allow-failure -- python -c "raise SystemExit(7)"
taskledger validate command -- pytest tests/ -q
taskledger validate command --allow-failure -- python -c "raise SystemExit(7)"
taskledger --root /A implement touch --path /B

taskledger --root /A implement command --cwd /B -- pytest tests/ -q
taskledger --root /A validate command --cwd /B -- pytest tests/ -q
```

The subprocess fixture `tests/external_work/test_subprocess_workflow.py` exercises the A/B/C/D case. It prepares one approved task and plan in A, touches B and C, records target validation, then renames A before reading B history:

```text
$ taskledger --root /A implement touch --path ../B
$ taskledger --root /A implement touch --path ../C
$ taskledger --root /A todo done todo-0001 --task task-0001 --evidence "Created the explicitly touched target changes."
$ taskledger --root /A implement finish --task task-0001 --summary "Completed the explicitly touched external work."
$ taskledger --root /A validate start --task task-0001
$ taskledger --root /A validate command --cwd /B -- python -c "from pathlib import Path; assert Path('src/b-change.py').is_file()"
$ taskledger --root /A validate command --cwd /C -- python -c "from pathlib import Path; assert Path('src/c-change.py').is_file()"
$ taskledger --root /A validate check --task task-0001 --criterion ac-0001 --status pass --evidence "pytest confirms the origin and external-work contract."
$ taskledger --root /A validate finish --task task-0001 --result passed --summary "The origin and external-work changes passed validation."
$ mv /A /A-offline
$ taskledger --root /B --json history

Observed local records: A has 1 TaskRecord and 1 PlanRecord; B has 0 TaskRecords and 1 ExternalWork; C has 0 TaskRecords and 1 ExternalWork; D has 0 TaskRecords and 0 ExternalWork. B history succeeds with A unavailable and reports 0 tasks and 1 ExternalWork.
```

## Transcript review modes

`task transcript` defaults to review mode, which groups wrapper +
managed-shell pairs, highlights failures and wrapper/managed mismatches, and
flags late lifecycle commands. Raw per-record audit table is available with
`--raw`.

```bash
taskledger task transcript --task TASK_REF
taskledger task transcript --task TASK_REF --raw
taskledger task transcript --task TASK_REF --failures
```

`--review` is the default (no flag needed). `--raw` shows every record
without collapsing. `--failures` renders only failed command rows and retry
detection. `--raw`, `--review`, and `--failures` are mutually exclusive.

`task export` writes a Markdown file with a deterministic body combining a curated
archive report, raw task-bundle record files, and optional source-file snapshots.
It is the recommended command for handing a task to an LLM/coding agent.

```bash
taskledger task export TASK_REF -o task.llm.md
taskledger task export --task TASK_REF --no-source-files -o task.records.md
taskledger --json task export TASK_REF -o task.llm.md
```

`taskledger doctor` and `taskledger doctor locks` report running runs without
matching active locks. Orphaned running planning runs can be finished only
through an explicit repair command with a reason:

```bash
taskledger repair run --task TASK_REF --run RUN_ID --reason "Planning was already completed."
```

The repair command refuses to finish non-planning runs, non-running runs, or
The repair command refuses to change a run that still has a matching active lock. It finishes only orphaned planning runs. It can explicitly abandon a diagnosed nonterminal orphaned run for a cancelled task or a task reopened for planning; select the run with `--run` when required. This recovery does not approve plans or bypass lifecycle gates.

## Post-completion follow-up deltas

`taskledger task follow-up PARENT_REF TITLE` is the supported path for small
post-completion changes. It requires a `done` parent task, creates a new draft
child task with `parent_task_id` and `parent_relation=follow_up`, and keeps
the parent task terminal.

## Human monitoring UI

`taskledger usage` is the compact fresh-session startup command:

```bash
taskledger usage [TASK_REF] [--task TASK_REF] [-q]
taskledger --json usage
```

Rules:

- it is read-only and must not claim handoffs, repair locks, or mutate task
  state;
- root `--json` returns the standard CLI envelope with `result.kind == "usage"`;
- it summarizes actor, harness, active work, inbox items, and ready tasks;
- agents should continue to use `next-action`, `todo next`, and other JSON
  commands as the canonical same-session automation interface.

`taskledger monitor` is the dependency-free human-oriented terminal monitor:

```bash
taskledger monitor [TASK_REF] [--task TASK_REF] [--refresh-seconds 2] [--once] [--max-events 10] [--max-ready 10] [--plain] [--no-clear]
```

Rules:

- it is read-only and never mutates `.taskledger/` state;
- root `--json` prints a single `monitor_snapshot` payload and exits;
- non-JSON mode refreshes on a timer until interrupted;
- `--plain` disables styling and `--no-clear` appends snapshots instead of
  clearing the terminal;
- it replaces the removed server/TUI surface; agents should keep using JSON
  commands for automation.

## Focused context and handoff options

## Code review commands

`review` stores optional durable code-review evidence without adding a new
lifecycle stage. Review evidence may be recorded before validation or after a
task has reached `done`; storing the review remains append-only and does not
reopen the completed task:

```bash
taskledger review record [--task TASK_REF] --result pass|fail|blocked (--summary TEXT | --summary-file PATH) [--from-git] [--commit COMMIT] [--worker STEP_ID] [--handoff HANDOFF_ID] [--run RUN_ID]
taskledger review list [--task TASK_REF]
taskledger review show REVIEW_REF [--task TASK_REF]
```

JSON mode returns a stable payload with `kind = "code_review_recorded"` for
`review record` and includes `review_id`, `task_id`, `result`,
`source`, `implementation_run`, `worker_step_id`, and compact git
metadata fields when present.

When a user explicitly asks an agent for a review, the agent should persist
the final review with `taskledger review record` before answering. A
chat-only review is not durable task evidence. Post-completion review
records are append-only and do not reopen the task.

Focused worker contexts keep lifecycle `mode` separate from worker-role
`--for`:

```bash
taskledger context --for planner|implementer|validator|spec-reviewer|code-reviewer|reviewer|full [--scope task|todo|run] [--todo TODO_ID] [--run RUN_ID] [--format markdown|json|text] [--task TASK_REF]
taskledger handoff create --mode planning|implementation|validation|review|full [--for planner|implementer|validator|spec-reviewer|code-reviewer|reviewer|full] [--scope task|todo|run] [--todo TODO_ID] [--run RUN_ID] [--task TASK_REF]
taskledger handoff create --worker STEP_ID [--scope task|todo|run] [--todo TODO_ID] [--run RUN_ID] [--task TASK_REF]
taskledger pipeline context STEP_ID [--scope task|todo|run] [--todo TODO_ID] [--run RUN_ID] [--format markdown|json|text] [--task TASK_REF]
taskledger handoff show HANDOFF_ID --format text|markdown|json [--task TASK_REF]
```

Rules:

- `--todo` implies `--scope todo`.
- `--run` implies `--scope run`.
- `--scope todo` requires `--todo`.
- `--scope run` requires `--run`.
- `--for` accepts the role names shown above; `spec` and `code` normalize to
  `spec-reviewer` and `code-reviewer`.
- `handoff create --worker` derives mode and context from the configured
  worker step and stores `worker_step_id` in the handoff record.
- `pipeline context STEP_ID` is equivalent to `context --worker STEP_ID`.
- `spec-reviewer` and `code-reviewer` worker contexts require `--run` or
  explicit `--scope task` when they are not bound to a validation/review run.
- `handoff show --format markdown` prints the stored snapshot body.

## Removed Pre-Release Aliases

These aliases are intentionally not registered:

- `task new`
- `task clear-active`
- `implement add-change`
- `validate add-check`
- `file unlink`
- `link link`
- `link unlink`

Use `task create`, `task deactivate`, `implement change`,
`validate check`, `file add`, `file remove`, `link add`, and
`link remove` instead.

## Approval escape hatches

Plan approval escape hatches require `--reason` to prevent silent bypass:

Approval also requires `--note` for user approval. Agent approval additionally
requires `--allow-agent-approval --reason "..."`.

## Todo source inference

When `todo add` is called without an explicit `--source`, the source is
inferred from the active lock:

| Active lock stage | Inferred source |
| ----------------- | --------------- |
| `implementing`    | `implementer`   |
| `planning`        | `planner`       |
| No active lock    | `user`          |

Plan-materialized todos always use `source=plan`.

## Storage Compatibility

Taskledger stores canonical project configuration in schema-3 `.ledger/ledger.toml`
and Taskledger config in `.ledger/taskledger/config.toml`. Legacy
`taskledger.toml` and `.taskledger.toml` remain readable for explicit migration.

The default `data` mount is persistent external storage at `../ledger`; `indexes`
is cache storage. A local `.ledger/ledger.local.toml` may select `user-data`.
Commands keep `--root` scoped to the source workspace, not the storage root.

Taskledger uses:

- storage layout version 7 in the UUID-scoped data root's `storage.yaml`
- schema-2 canonical ledger state
- per-record `schema_version`
- per-record `object_type`
- per-file `file_version` for durable Markdown/YAML/JSON record files

Storage layout history is maintained by migration receipts. The current layout keeps
branch-scoped ledgers under `<data-root>/ledgers/<ledger_ref>/`.

Within each ledger, canonical task bundles live at
`tasks/<uuidv7>/task.md`. UUIDv7 is the stable storage identity and relationship
key; `task-####` remains the derived user-facing alias and is never a directory
name. Historical layout transitions are owned by Ledgermigrate; Taskledger
commands do not migrate during reads or writes.

Historical storage layouts and task-directory transitions are detected, not
mutated, by Taskledger. When doctor reports
`TASKLEDGER_MIGRATION_REQUIRED`, use the Ledgermigrate inspect, plan, and apply
commands shown under Project-scoped storage, then rerun `taskledger doctor`.
Ambiguous historical ownership is reported as a blocker and requires a reviewed,
source-bound attribution input in Ledgermigrate.

Checkout-scoped indexes under the resolved cache mount are optional derived
caches or registries. Read-only commands continue to work from canonical
Markdown/YAML records and do not initialize a missing cache. Before a canonical
mutation, Taskledger initializes a missing or empty cache binding and rebuilds
the derived indexes. A non-empty cache without its binding marker is atomically
quarantined beside the cache and rebuilt from canonical records. Conflicting or
invalid markers, symlinks, and non-directory cache paths are not adopted
automatically. The remaining derived caches may be plain JSON arrays with no
version metadata and can be rebuilt explicitly with:

```bash
taskledger repair index
```

`taskledger repair index` uses the same recovery path and reports any quarantine
location. The `indexes` mount is fixed to cache storage, so
`taskledger storage set indexes cache` is an idempotent topology request;
non-cache indexes storage is rejected directly.

A newer storage version than the installed taskledger supports is rejected with
a clear error.

## Lock recovery contract

Lock diagnostics are exposed through three surfaces:

- `taskledger lock show --task TASK` returns a `diagnostics` object and
  a structured human block. The `classification` field names the lock state:
  `none`, `expired`, `active_dead_local_process`,
  `active_live_local_process`, `active_unverifiable_remote_or_unknown_process`,
  `active_no_pid`, `active_current_execution`, `active_harness_session`,
  `active_same_actor`, or `active_other_actor`.
  `active_current_execution` requires matching strong execution evidence, such
  as a shared harness session ID or a stable same-host owner PID; actor-name
  equality alone is not ownership proof.
- `taskledger --json next-action` returns `lock_status` whenever a lock
  exists, and sets `action=repair-lock` with a diagnostics blocker when the
  active implementation lock has a dead local holder PID.
- `taskledger implement resume --repair-expired-lock` returns a
  `LOCK_CONFLICT` error (exit code 4) with diagnostics when a non-expired
  lock belongs to another or unknown execution. If the selected run is already
  active and `classification` is `active_current_execution`, resume succeeds
  as a no-op with `changed=false`, preserving the existing lock and run IDs
  without a repair or release event.
  For ordinary continuation, inspect `next-action` and continue the todo loop;
  do not use `implement resume` or lock repair while this execution owns the lock.
  `--repair-expired-lock` is not a general stale-lock takeover flag. It only
  applies to locks whose `expires_at` is in the past. For non-expired active
  locks, follow the classification returned by `lock show` or `next-action`.

For non-expired active locks classified as `active_dead_local_process`, the
canonical recovery sequence is:

```bash
taskledger repair lock --task TASK --reason "Holder PID ... is no longer running."
taskledger implement resume --task TASK --reason "Reacquire implementation lock after stale holder repair."
```

For `active_live_local_process` or `active_other_actor`, do not repair;
use a handoff or wait for the holder to release. For
`active_unverifiable_remote_or_unknown_process`, do not infer staleness
from local process checks; inspect handoffs or ask the user before repairing.

## Storage and historical migration

`taskledger config path` reports the project-located Taskledger configuration.
`taskledger storage path data|runtime|logs|indexes` reports named resolved mounts.
Use `storage validate`, `storage set`, and `storage clear-override` for current
schema-3 storage configuration. `storage set` changes topology only. Historical
format conversion and recovery are owned by Ledgermigrate; Taskledger only
reports the stable migration-required handoff and does not expose local
migration commands.
