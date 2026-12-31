# Usage

## Installation

```bash
python -m pip install -e .
python -m pip install -e ".[dev]"
```

## Contract verification

ContractLedger is a development-only tool. It reads behavioral contracts from Python docstrings; `Effects:` declarations describe behavior and are not inferred or enforced. The Taskledger runtime does not depend on or import ContractLedger.

The repository config scopes public-contract checks to `taskledger/` and uses managed baseline mode. After an intentional contract change, run the focused tests and:

```bash
contractledger scan --json
contractledger baseline sync --json
contractledger check --json
contractledger baseline diff --json
```

CI is read-only and runs `scan`, `check`, and `baseline diff`; it never runs `baseline sync`. Managed baseline synchronization is covered by the approved Taskledger change and does not authorize an agent to accept a Taskledger plan. Plan approval remains user-only.

## Shell completion

After installing `taskledger`, install completion for the current shell:

```bash
taskledger --install-completion
```

To print the generated completion script without installing it:

```bash
taskledger --show-completion
```

Restart your shell session after installation.

Agent workflows work best when the `taskledger` skill is installed in the
coding harness. The CLI uses a task-first lifecycle with explicit planning,
approval, implementation, validation, locks, and handoff gates; without the
skill, an agent may not know the intended command sequence or gate semantics.

## Initialize state

```bash
taskledger init
taskledger storage where
```

`taskledger init` writes a schema-3 Ledger manifest at `.ledger/ledger.toml` and
Taskledger configuration at `.ledger/taskledger/config.toml`. Default data is
external at `../ledger`; indexes are cache storage. Use `taskledger storage where`
and `taskledger storage set` for storage selection. Branch state remains in
the resolved data mount's `state.toml`.

The manifest registration is authoritative. A `.ledger/taskledger/` directory
or `config.toml` does not register Taskledger until `[ledgers.taskledger]` is
present in `.ledger/ledger.toml`. Once a canonical manifest is found, discovery
never falls back to `taskledger.toml`, `.taskledger.toml`, or `.taskledger/`.
Reads are side-effect free, and canonical-unregistered mutations fail before
writing; use `taskledger init` to add the registration. Doctor reports orphan
configs, legacy shadows, and split-brain histories. Back up and recover those
histories explicitly—Taskledger does not merge or delete them automatically.

## Historical storage handoff

Taskledger detects historical storage layouts but does not mutate them. When doctor
reports `TASKLEDGER_MIGRATION_REQUIRED`, follow its Ledgermigrate inspect, plan,
and apply commands, then rerun `taskledger doctor`. Ambiguous ownership is
reported as a blocker and requires a reviewed, source-bound attribution input in
Ledgermigrate. Taskledger exposes no historical migration or recovery commands.
Do not copy task directories or create storage bindings manually.

## Project-scoped storage

Taskledger stores one active task namespace per project. Git branches, worktrees,
and checkout-local paths do not select separate task histories. Existing canonical
layout-6 projects must use `ledgermigrate` for the reviewed layout-6 to layout-7
transition:

```bash
ledgermigrate inspect --tool taskledger --project .
ledgermigrate plan --tool taskledger --project . --output /tmp/taskledger-migration.json
ledgermigrate apply --plan /tmp/taskledger-migration.json
taskledger doctor
```

Historical source layouts are detected but never mutated by Taskledger. Use the
Ledgermigrate handoff described above for migration and reviewed attribution.

## Work across repositories

Project A owns the task, plan, approval, implementation run, and validation lifecycle. Target projects B and C retain their own ExternalWork records, change evidence, command evidence, and validation attempts. ExternalWork is not converted into a Taskledger task.

Implementation start performs bounded, read-only discovery of the origin repository, immediate siblings, nested repositories, known Git worktrees, and encountered targets. A target must resolve to the exact root of an initialized canonical Taskledger project with a unique project UUID and writable data and runtime mounts. Taskledger does not initialize targets or follow symlinks. Automatic discovery is not exhaustive and may be truncated. Unregistered, legacy, ambiguous, or read-only targets are not eligible.

For direct editor writes in B, touch each target once before its first write:

```bash
taskledger --root /A implement touch --path /B
```

This captures a target baseline and creates or reuses its local record. Do not create a separate record for each file or change. Managed commands create or reuse target-local evidence automatically:

```bash
taskledger --root /A implement command --cwd /B -- pytest tests/ -q
taskledger --root /A validate command --cwd /B -- pytest tests/ -q
```

`--root` keeps Taskledger state in A. `--cwd` selects only the child command directory. Validation commands record attempts but do not automatically mark acceptance criteria as passed.

For a known target that changed relative to the captured baseline without a prior touch, inspect the exact UUID and state first:

```bash
taskledger --root /A --json implement external list --task task-0001
taskledger --root /A implement external resolve --task task-0001 --target TARGET_UUID --disposition not-in-scope --reason "This run did not perform work in the target."
```

Resolve only after verifying no run work or target evidence exists. Explicit targets and targets with any linked record or command/validation evidence cannot be excluded. Decisions are origin-only and fingerprint-bound. `--replace-stale` archives the prior decision before recording a reviewed new snapshot. A resolved target cannot receive implementation or validation evidence later in the same run.

Target identity is verified exactly before any decision is recorded: the stored locator must resolve to the exact initialized canonical project root with the expected project UUID. A Git worktree is not automatically an initialized Taskledger project: unrelated linked worktrees and confirmed stale or prunable worktree metadata do not block resolution and are never pruned or repaired. Distinct initialized roots carrying the same expected UUID, changed or missing targets, symlinked or nested locators, and incomplete identity verification fail closed. Correct the project identity configuration or restore the expected checkout, then retry. `--replace-stale` applies only to stale snapshot decisions and never bypasses identity verification.

Inspect B's local work and integrity without opening A:

```bash
taskledger --root /B --json history
taskledger --root /B --json doctor
taskledger --root /A task report task-0001 --section external-work
```

History is local to B. Doctor reports malformed records, missing evidence, unknown command results, and pending finalization. The origin task report shows its external target manifests. Incomplete ExternalWork is excluded from release projections.
Task-first workflow
\-------------------

```bash
taskledger task create rewrite-v2 --description "Migrate to the task-first design."
taskledger task activate rewrite-v2
taskledger plan start
taskledger question add --text "Should exports include v2?"
taskledger question answer-many --text "q-0001: Yes."
taskledger plan upsert --from-answers --criterion "Accepted workflow is implemented." --file ./plan.md
taskledger plan review --version 1
taskledger plan lint --version 1
taskledger plan accept --version 1 --note "Ready."
```

## Opaque links and external artifacts

Taskledger stores task-local work state and opaque links.
Cross-ledger semantics belong to an organizer such as ledgerdeck.
Use `taskledger link` or `taskledger file` for references to external artifacts;
Taskledger treats those references as opaque and does not interpret them.

Local IDs remain the stored identity. Global refs are derived as
`<ledger.code>:<local_id>`. Canonical output is lowercase colon refs
(`tl:task-0001`); uppercase and file-safe forms are accepted aliases.
Task records must not store `global_id`.

```bash
taskledger link add --url specs/behavior/features/checkout/payment.feature --label "behavior spec"
taskledger file link specs/behavior/features/checkout/payment.feature --kind doc --label "behavior spec"
taskledger validate check --criterion ac-0001 --status pass --evidence "pytest tests/test_checkout_payment.py::test_payment_flow"
```

## Planning guidance profiles

Taskledger always provides built-in planning guidance via `taskledger plan guidance`.
Project-local advisory guidance can extend this with project-specific advice. Configure
it in `.ledger/taskledger/config.toml` for canonical projects.
Historical `taskledger.toml` and `.taskledger.toml` files are migration inputs for Ledgermigrate, not active configuration for Taskledger v0.9.

Configure `[prompt_profiles.planning]` in that active config:

```toml
[prompt_profiles.planning]
profile = "strict"
question_policy = "always_before_plan"
max_required_questions = 3
min_acceptance_criteria = 2
todo_granularity = "atomic"
require_files = true
require_test_commands = true
require_expected_outputs = true
require_validation_hints = true
plan_body_detail = "detailed"
required_question_topics = ["scope", "compatibility", "test strategy"]
extra_guidance = "Every plan must mention docs, tests, and rollback or repair behavior."
```

Accepted values:

- `profile`: `compact`, `balanced`, `strict`, `exploratory`
- `question_policy`: `ask_when_missing`, `always_before_plan`, `minimal`
- `todo_granularity`: `minimal`, `implementation_steps`, `atomic`
- `plan_body_detail`: `terse`, `normal`, `detailed`
- `max_required_questions` and `min_acceptance_criteria` must be positive integers
- `require_files`, `require_test_commands`, `require_expected_outputs`, and
  `require_validation_hints` must be booleans
- `required_question_topics` must be a list of strings
- `extra_guidance` must be a string up to 4000 characters

Inspect guidance for the active task:

```bash
taskledger plan guidance
taskledger plan guidance --task task-0001
taskledger --json plan guidance
taskledger plan guidance --format json
```

Planning workflow integration:

```bash
taskledger plan start
taskledger plan guidance
taskledger plan template --include-guidance --file plan.md
# edit plan.md
taskledger plan check --file plan.md
taskledger plan upsert --file plan.md
taskledger plan lint --version 1
taskledger plan review --version 1
```

Revising a proposed plan safely: prepare the draft before opening a revision run. Export to a separate workspace file so an existing `plan.md` or local edits are not overwritten:

```bash
taskledger plan export --version latest --file ./plan.revision.md
# edit ./plan.revision.md (never edit .taskledger/ directly)
taskledger plan check --file ./plan.revision.md
taskledger plan upsert --auto-revise --file ./plan.revision.md
taskledger plan diff --from 1 --to 2
taskledger plan review --version 2
```

If `./plan.md` is already edited, check and submit it directly:

```bash
taskledger plan check --file ./plan.md
taskledger plan upsert --auto-revise --file ./plan.md
```

Auto-revision only proposes a new version; it does not approve it. Implementation still requires explicit user approval.

For structured scope trims, use:

```bash
taskledger plan amend --drop-criterion ac-0007 --drop-todo plan-todo-0010 --reason "User reduced scope."
```

Guidance output is deterministic and read-only. It is advisory only and does not
enforce plan fields by itself. It cannot override lifecycle gates, plan approval,
validation requirements, lock rules, required user answers, or higher-priority
harness instructions.

## Optional worker pipelines

Projects may optionally configure worker pipelines in
`.ledger/taskledger/config.toml` to
guide fresh-context handoffs without changing the underlying task lifecycle.
Worker pipelines are advisory overlays on the existing planning,
implementation, and validation lifecycle. They can be three steps, four steps,
five steps, or custom. When no worker pipeline is configured, taskledger
behavior is unchanged.

Example configuration:

```toml
[worker_pipeline]
enabled = true
name = "api-contract-first"
mode = "guided"

[[worker_pipeline.steps]]
id = "planner"
lifecycle_stage = "planning"
base_context = "planner"

[[worker_pipeline.steps]]
id = "tester"
label = "Test Writer"
lifecycle_stage = "implementation"
base_context = "implementer"
actor_role = "implementer"
kind = "check"
description = "Add or update failing tests before code changes."
required_output = ["New or updated failing tests with a short summary."]
must_not = ["Do not change production code in this step."]
todo_tag = "tests"
test_command_policy = "may_fail"

[[worker_pipeline.steps]]
id = "coder"
lifecycle_stage = "implementation"
base_context = "implementer"
kind = "todo"
description = "Implement the approved change and make the tests pass."
required_output = ["Code changes plus passing targeted checks."]
must_not = ["Do not skip required validation evidence."]
todo_tag = "implementation"
test_command_policy = "must_pass"

[[worker_pipeline.steps]]
id = "domain-reviewer"
lifecycle_stage = "review"
base_context = "spec-reviewer"
kind = "review"
```

Supported top-level keys are `enabled`, `name`, `mode`, and `steps`.
Supported step keys are `id`, `label`, `lifecycle_stage`,
`base_context`, `actor_role`, `kind`, `description`,
`required_output`, `must_not`, `todo_tag`, and
`test_command_policy`. `guided` mode remains advisory: it does not add
new planning, implementation, or validation gates. Instead it augments
`taskledger next-action` with worker-step metadata plus ready-to-run worker
context and handoff commands for the pending step.

Inspect and use the configured overlay explicitly:

```bash
taskledger pipeline show
taskledger pipeline list
taskledger pipeline next
taskledger next-action
taskledger pipeline context tester
taskledger context --worker tester
taskledger handoff create --worker tester --summary "Add failing tests only."
taskledger handoff create --worker domain-reviewer --scope task --summary "Review the implementation."
```

To include worker-step todo hints in a plan template, enable a worker pipeline
with `mode = "template"` or `mode = "guided"` and opt in per task:

```bash
taskledger plan template --with-worker-pipeline --file ./plan.md
```

Use `worker_step` only on plan todos for projects that have an enabled worker
pipeline:

```yaml
todos:
  - id: plan-todo-0001
    text: "Add failing regression tests."
    worker_step: "tester"
    validation_hint: "pytest -q tests/test_parser.py"
```

## Release boundary tags

Use taskledger only to record the task boundary for a release. Taskledger does not
manage changelog entries or edit [docs/changelog.md](changelog.md); that belongs to the separate
`releaseledger` tool.

```bash
taskledger release tag 0.4.1 --at-task task-0030 --note "0.4.1 released"
taskledger release show 0.4.1
taskledger release list
```

Release boundaries must point to done tasks. When the user asks for release notes,
changelog entries, or [docs/changelog.md](changelog.md) updates, use `releaseledger`. Load both
skills when cross-ledger release notes need task context.

## Recording manually completed work

For work completed outside the task-first lifecycle (operational tasks,
exploratory work, or manual testing), use `task record` to create a done
task directly without acquiring locks or lifecycle gates. **Never use**
`task record` as a shortcut for active task management.

```bash
taskledger task record "Deploy v0.4.1" --summary "Deployed to production" --change "deploy.sh:run:Updated config" --evidence "Monitoring shows no errors"
taskledger task record "Manual testing" --summary "Tested new API endpoints" --allow-empty-record --reason "Exploratory testing"
```

## Archiving tasks

Archiving hides tasks from default list/tree/dashboard views without deleting
history. It is a visibility operation, not an export archive operation.

```bash
taskledger task archive task-0030 --reason "Hide historical task"
taskledger task list --archived
taskledger task unarchive task-0030 --reason "Reopen historical task" --slug task-0030-reopened
taskledger tree --include-archived
```

## Post-completion follow-up deltas

When a task is already `done` and the user requests a small later change, do
not reopen the completed task. Create a follow-up task linked to the completed
parent and run the normal lifecycle on that child:

```bash
taskledger task follow-up rewrite-v2 "Rename submit label" --description "Small post-completion delta." --activate
taskledger plan start
taskledger plan upsert --file ./plan.md
taskledger plan review --version 1
taskledger plan accept --version 1 --note "Ready."
taskledger implement start
taskledger validate start
```

`task follow-up` keeps `done` terminal on the parent task while preserving a
traceable child record for the new delta.

## Fresh-context entrypoint

Use `taskledger next-action` before a broad `context` read when you need the
next concrete work item instead of a generic stage summary.

```bash
taskledger next-action
taskledger --json next-action
```

Human output now names the next question, todo, criterion, or repair step and
includes the primary command hint. JSON output preserves the existing
`task_next_action` fields and also includes `next_item`, `commands`, and
`progress`.

Agents should inspect `next_item` first, run `next_command` when it is safe,
avoid inventing question answers, and only mark todos done after evidence exists.

If `next-action` reports an orphaned implementation state or an active lock
recovery situation, inspect the task and lock first, then choose the recovery
path that matches the lock state:

Natural-language requests to “continue” or “resume work” do not imply `implement resume`.
Run `next-action` first. If the lock is classified as `active_current_execution`,
keep it and continue the todo loop; do not reacquire or repair it.

```bash
taskledger task show
taskledger task show task-0001
taskledger lock show
taskledger doctor
```

Lock recovery decision tree:

1. Run `taskledger lock show --task TASK`. `lock show` reports a
   `classification` field that names the lock state.
2. If there is no lock, run `taskledger next-action`.
3. If `classification` is `active_current_execution`, keep the lock and continue
   the todo loop. Do not run `implement resume` or repair the lock.
4. If `classification` is `expired` and the lock is an implementation lock
   for a running implementation run, run
   `taskledger implement resume --repair-expired-lock --task TASK --reason "..."`.
5. If `classification` is `active_dead_local_process`, run
   `taskledger repair lock --task TASK --reason "Holder PID ... is no longer running."`,
   then `taskledger implement resume --task TASK --reason "..."`.
6. If `classification` is `active_live_local_process` or `active_other_actor`,
   do not repair; use a handoff or wait for the holder to release.
7. If `classification` is `active_unverifiable_remote_or_unknown_process`,
   do not infer staleness from local process checks; inspect handoffs or ask
   the user before repairing.
8. `next-action` itself returns `action=repair-lock` with diagnostics and the
   recommended command sequence when the active implementation lock has a dead local holder PID.

`--repair-expired-lock` is not a general stale-lock takeover flag. It only
handles locks whose `expires_at` is in the past. For non-expired active
locks, use the decision tree above.

If the task is actually `cancelled` and the user wants to continue, restore it
with `task uncancel` first, then run `next-action` again. A restored task may
return to a safe durable stage such as `approved` while an implementation run
is still `running`; in that case use `implement resume` instead of
`implement start`.

## Compact implementation loop

For routine same-session implementation, prefer `next-action` and the next todo
over a broad generated context read:

```bash
taskledger --json next-action
taskledger --json todo next
taskledger todo show todo-0003
# implement only that todo
pytest tests/...
taskledger todo done todo-0003 --evidence "pytest tests/... passed"
taskledger --json next-action
```

Completing a todo renews the active implementation lease only when the current
execution proves that it owns the lock. Read-only commands and other sessions do
not renew the lease.

Rules for agents:

- Install the `taskledger` skill in the coding harness before relying on agent-driven workflows.
- Prefer `next-action` and `todo next` over generated context during normal work.
- Use the todo `validation_hint` before marking a todo done.
- Record concise evidence with `todo done`.
- Do not create handoffs or context bundles unless the user asked to switch harness or session.

## Fresh-session startup and monitoring

Use `taskledger usage` as the compact startup command for a fresh coding-agent
session:

```bash
taskledger usage
taskledger --json usage
taskledger usage -q
taskledger usage --task task-0040
```

`usage` is read-only. It summarizes actor/harness identity, active work,
claimable handoffs, review-ready items, stale locks, open questions, and ready
tasks. JSON output preserves the existing envelope and returns
`result.kind == "usage"`.

`taskledger monitor` replaces the removed browser/TUI surfaces with a
dependency-free terminal snapshot:

```bash
taskledger monitor --once
taskledger monitor --refresh-seconds 2
taskledger monitor --task task-0040
taskledger --json monitor --once
```

`monitor` is read-only, works on narrow terminals such as Termux, and keeps
using taskledger's normal read models instead of introducing a separate UI
stack. Agents should continue to use `next-action`, `todo next`, and
`--json` as the canonical machine interface for routine same-session work.

### Linked file baselines and drift

Linked files can now capture a baseline snapshot and later report drift:

```bash
taskledger file link task-0040 src/foo.py --kind code --snapshot
taskledger file status task-0040
taskledger file refresh task-0040 src/foo.py --reason "Rebaseline after accepted implementation"
```

`file status` reports `new`, `modified`, `deleted`, `unchanged`, and
`unbaselined` states. It also keeps `context`: canonical fresh continuation
context and `handoff show` as the richer advanced/compatibility read
surfaces when broader state transfer is needed.

`task report` generates a human-readable Markdown report for a single task.
It is for humans who want to review, archive, or share a task outside the terminal.

```bash
taskledger task report --task task-0030 -o task30.md
taskledger task report --preset planning --without todos -o plan-review.md
taskledger task report --task task-0030 --include command-log
taskledger task report --task task-0030
```

`context` is agent-handoff-oriented. `task report` and root `report` HTML
commands are human-oriented. `task dossier` remains available as an
advanced full-context dump; prefer `context --for ...` for new
agent protocols.

`task transcript` renders a per-task command transcript from the ledger-level
agent log store:

```bash
taskledger task transcript --task task-0030 -o task30-transcript.md
taskledger task transcript --task task-0030 --include-output
taskledger task transcript --task task-0030 --raw
taskledger task transcript --task task-0030 --failures
taskledger --json task transcript --task task-0030
```

`task export` writes a single Markdown file containing a curated archive report, raw
record files from the taskledger bundle, and optional source-file snapshots.
Use it when handing a completed task to an LLM or coding agent for review,
documentation updates, or follow-up implementation work.

```bash
taskledger task export task-0030 -o task-0030.llm.md
taskledger task export task-0030 -o task-0030.records.md
taskledger task export task-0030 --source-file README.md -o task-0030.llm.md
taskledger --json task export task-0030 -o task-0030.llm.md
```

Distinction:

- `task report`: human-readable review/archive report.
- `context`: canonical fresh continuation context for an active agent.
- `handoff show`: durable transfer context created for another session or actor.
- `task dossier`: advanced/compatibility full-context dump.
- `task transcript`: command audit trail.
- `task export`: single-file LLM handoff/archive of one complete task bundle.

```text
todo-work: Implementation is in progress; 1 todos remain.
Next todo: todo-0001 -- Update next-action JSON payload.
Command: taskledger todo show todo-0001
Mark todo done after evidence exists: taskledger todo done todo-0001 --evidence "..."
Progress: 0/1 todos done
```

```json
{
  "kind": "task_next_action",
  "action": "todo-work",
  "next_command": "taskledger todo show todo-0001",
  "next_item": {
    "kind": "todo",
    "id": "todo-0001",
    "text": "Update next-action JSON payload.",
    "validation_hint": "Run: pytest tests/test_todo_implementation_gate.py -q; Expected: pass",
    "done_command_hint": "taskledger todo done todo-0001 --evidence \"...\""
  },
  "commands": [
    {
      "kind": "inspect",
      "label": "Show next todo",
      "command": "taskledger todo show todo-0001",
      "primary": true
    },
    {
      "kind": "complete",
      "label": "Mark todo done after evidence exists",
      "command": "taskledger todo done todo-0001 --evidence \"...\"",
      "primary": false
    }
  ],
  "progress": {
    "todos": {
      "total": 1,
      "done": 0,
      "open": 1,
      "open_ids": ["todo-0001"]
    }
  },
  "blocking": []
}
```

Record user approval only after explicit intent, using `plan accept`:

```bash
taskledger plan accept --version 1 --note "User approved in harness: Ready."
```

Use `plan command` to record diagnostic commands during planning:

```bash
taskledger plan command -- pytest tests/ -q
taskledger plan command --allow-failure -- pytest tests/ -q
taskledger implement command -- ruff check --config=.ruff.toml .
taskledger implement command --allow-failure -- python -c "raise SystemExit(7)"
```

Use `taskledger validate command -- ...` for durable validation execution evidence. A non-zero command is not automatically a failed acceptance criterion. Classify whether the target behavior was evaluated before recording `fail`; repair malformed cwd, import, fixture, quoting, or path-normalization probes and rerun them first.

If a validation session times out, inspect `taskledger lock show --task TASK` and follow `next-action`. Resume the existing run with `taskledger validate resume --task TASK --reason "Reacquire validation lock."` when the lock was already removed, or add `--repair-expired-lock` when the matching validating lock is expired. Do not start another validation run or discard existing checks.

When `[agent_logging].enabled = true` in `.ledger/taskledger/config.toml`, `taskledger`
records CLI invocations and managed command outputs. Both managed wrappers execute
the exact argv after `--` without a shell and from the CLI invocation directory, or
the explicit `--root` directory. Taskledger may discover an ancestor workspace for
ledger state, but that does not change the child's cwd. Human mode displays captured
stdout/stderr before the summary. JSON mode contains stdout/stderr and cwd only in
the result object. Keep logging opt-in because stdout/stderr may contain sensitive
data. Route task-relevant commands through `plan command`, `implement command`, and
`validate command` so their output is included in task transcripts and reports.

Managed commands use a usable inherited Python virtualenv first, then a valid
`.venv` or `venv` in the command directory or workspace, preferring the command
directory. Taskledger adjusts only the child `PATH` and `VIRTUAL_ENV` (and removes
child `PYTHONHOME` for auto-detected environments); it preserves argv, `PYTHONPATH`,
the child cwd, no-shell execution, and the parent environment. Use portable forms
such as `python -m pytest`, `pytest`, `ruff`, or `mypy` rather than hard-coding an
absolute virtualenv interpreter path.

> taskledger context --for implementer --format markdown
> taskledger implement start
> taskledger implement log --message "Started implementation."
> taskledger implement change --path taskledger/storage/task_store.py --kind edit --summary "Updated storage semantics."
> taskledger implement scan-changes --from-git --summary "Implementation diff summary."
> taskledger implement finish --summary "Implemented the approved plan."
> taskledger review record --result pass --summary "No blocking code-quality issues."
>
> taskledger context --for validator --format markdown
> taskledger validate start
> taskledger validate check --criterion ac-0001 --status pass --evidence "pytest -q tests/test_taskledger_v2_cli.py"
> taskledger validate finish --result passed --summary "Validated the rewrite."

Code review evidence can also be recorded after `validate finish` has moved the
task to `done`. This appends durable review evidence to the task and does not
reopen or otherwise mutate the task lifecycle stage.

When a user explicitly asks an agent for a review, the agent should persist
the final review with `taskledger review record` before answering. A
chat-only review is not durable task evidence. Post-completion review
records are append-only and do not reopen the task.

If validation finds an implementation bug and the accepted plan is still
correct, restart implementation instead of replanning:

```bash
taskledger validate finish --result failed --summary "Parser edge case still fails."
taskledger next-action
taskledger context --for implementer --format markdown
taskledger implement restart --summary "Fix failed validation findings."
```

If validation finds an implementation bug and the accepted plan is still
correct, restart implementation instead of replanning:

```bash
taskledger validate finish --result failed --summary "Parser edge case still fails."
taskledger next-action
taskledger context --for implementer --format markdown
taskledger implement restart --summary "Fix failed validation findings."
```

## Machine-readable output

```bash
taskledger --json info
taskledger --json task active
taskledger --json task show
taskledger --json task show task-0001
taskledger --json context --for validator --format json
taskledger --json review list --task task-0001
```

```json
{
  "ok": true,
  "command": "status",
  "result": {
    "kind": "taskledger_info",
    "workspace_root": "/workspace",
    "config_path": "/workspace/.ledger/taskledger/config.toml",
    "taskledger_dir": "/workspace/.ledger/taskledger",
    "project_dir": "/workspace/.ledger/taskledger",
    "counts": {
      "tasks": 1,
      "introductions": 0,
      "plans": 1,
      "questions": 1,
      "runs": 2,
      "changes": 1,
      "locks": 0
    },
    "active_task": null,
    "healthy": true
  },
  "events": []
}
```

## Resolved storage

Use the schema-3 Ledgercore mounts:

```bash
taskledger init
taskledger storage where
taskledger storage path data
taskledger storage path indexes
taskledger storage set data user-data --scope local
# Historical data relocation is handled by Ledgermigrate.
```

Default data is external at `../ledger`; indexes are checkout-specific cache data.

## Integrity and recovery

```bash
taskledger doctor
taskledger doctor locks
taskledger lock show
taskledger implement resume --reason "Reacquire implementation lock for existing running run."
taskledger task uncancel --task TASK_REF --reason "Restore the task to a safe durable stage."
taskledger next-action
taskledger repair index
taskledger task deactivate --force --reason "Clear dangling active task after record loss."
taskledger repair locks
taskledger repair locks --apply --reason "Preserve and remove the diagnosed orphaned runtime lock."
taskledger repair allocations
taskledger repair allocations --task-id task-0019
taskledger repair allocations --task-id task-0019 --apply --plan-id PLAN_ID --reason "Quarantine the reviewed physical source."
taskledger repair active-task --action rebind --target-uuid TARGET_UUID
taskledger repair active-task --action rebind --target-uuid TARGET_UUID --apply --plan-id PLAN_ID --reason "Rebind to the verified UUID owner."
taskledger repair task-dirs
taskledger maintenance gc --scope artifacts
```

Forced deactivation clears only a dangling active-task pointer. Run the lock-repair dry-run separately; apply only diagnosed locks and preserve the reason.

`repair task-dirs` removes only empty slug directories backed by valid physical task records. It does not remove task-ID directories or incomplete allocations and does not require global identity uniqueness.

Allocation repair is dry-run by default. Use an explicit physical source ID or deliberate `--all` scope, review the exact plan, and supply its plan ID and a reason when applying. Protection blockers cover active-task pointers, locks, and running runs physically inside each selected source.

If a plan reports `active_task_pointer`, do not apply it. Rebind only to an explicitly verified UUID owner with a reviewed `repair active-task` plan, then request a fresh allocation dry-run. Resolve lock or running-run blockers through the proper lifecycle or reviewed repair path. Verify strict identity, allocation audit, and Doctor after applying.

## Export and snapshots

```bash
taskledger init --project-name "Taskledger"
taskledger export
taskledger export --task task-0040
taskledger export task-0040
taskledger export --output ./taskledger-transfer.tar.gz
taskledger import ./taskledger-transfer.tar.gz --dry-run
taskledger import ./taskledger-transfer.tar.gz --dry-run
taskledger import ./taskledger-task-planledger-main-task-0040-20260509T101500Z.tar.gz
taskledger import ./taskledger-task-planledger-main-task-0040-20260509T101500Z.tar.gz --id-policy fail-on-conflict
taskledger import ./taskledger-transfer.tar.gz --replace
```

For private multi-PC full-state sync with external storage, use:

```bash
taskledger sync git init --repo ../taskledger-state --project-path project-a
taskledger sync git status
taskledger sync git pull
taskledger sync git push
taskledger sync git push --message "Sync project-a taskledger state"
taskledger snapshot ./artifacts
```

When no explicit output path is passed, default export archives are written
inside the resolved workspace root. Filenames are project-specific:

```text
taskledger-export-{project_slug}-{ledger_ref}-{timestamp}.tar.gz
taskledger-task-{project_slug}-{ledger_ref}-{task_id}-{timestamp}.tar.gz
```

`project_slug` is derived from `project_name` in `.ledger/taskledger/config.toml`.
If unset, taskledger falls back to the workspace directory name.
UUID safety checks still use `project_uuid` only.

Export include flags are content-affecting:

- `--no-include-bodies` removes record body fields from the exported payload.
- `--include-run-artifacts` embeds artifact files under `artifacts/` in the archive.

## Artifact file-size policy

Taskledger-owned artifact files are limited to 20,000,000 bytes by default and may only be lowered with `artifact_max_bytes`. Oversized command evidence retains its head and tail and includes a deterministic truncation marker; it does not change command execution or exit-code behavior. Import/export, doctor, and Taskledger-managed Git push enforce the same policy. Existing Git history is not rewritten and Git LFS is not used.
Cross-machine imports preserve durable task/run records but quarantine imported
runtime locks by default. For an imported in-progress implementation, run:

```bash
taskledger next-action
taskledger implement resume --reason "Continue imported implementation."
```

Use `--lock-policy keep` only when you explicitly want diagnostic lock
restoration behavior.

## Single-task transfer from a config-only checkout

```bash
# fresh checkout on another PC
taskledger init
taskledger task create "Fix import edge case" --slug fix-import-edge-case --description "..."
# ... normal plan / implementation / validation lifecycle ...
taskledger export task-0040

# main dev repo
taskledger import ./taskledger-task-planledger-main-task-0040-20260509T101500Z.tar.gz
taskledger task list
taskledger task show task-0040
```

## Task-centered traceability

Taskledger owns temporal work truth: task history, plans, acceptance criteria,
implementation changes, validation checks, reviews, locks, and handoffs.
Cross-ledger links are opaque file or ID references.

Use `taskledger trace TASK --format json` to emit a read-only
`taskledger.trace.v1` task bundle. The bundle links task IDs, accepted AC IDs,
opaque link refs, source refs, evidence refs, changes, reviews, and handoffs.

Evidence import is explicit and auditable through
`taskledger validate check --criterion ... --status ... --evidence ...`.

## Canonical project layout

Taskledger uses a schema-3 `.ledger/ledger.toml` manifest and `.ledger/taskledger/config.toml`. The canonical mounts are durable `data` (external storage rooted at `../ledger`), checkout-local `runtime` (user-data), diagnostic `logs` (user-data), and rebuildable `indexes` (cache). A machine-local `.ledger/ledger.local.toml` may select `user-data` for `data`. Use `taskledger storage where`, `taskledger storage path data|runtime|logs|indexes`, `taskledger storage set`, and `taskledger storage clear-override` to inspect or change mounts.

When moving a canonical checkout to another PC, copy or pull both the project and its sibling `../ledger` data store, then run `taskledger init` on that PC. Init preserves the project UUID and task numbering, creates missing runtime/log directories in the machine-local Ledgercore roots, and safely quarantines and rebuilds a non-empty unbound indexes cache.

Canonical task bundles live under `<data-root>/ledgers/<ledger_ref>/tasks/<uuidv7>/`. UUIDv7 is the stable storage and relationship identity; `task-####` remains the derived CLI/display alias and is not a directory name. Current canonical projects use storage layout 7. Taskledger detects historical layouts and hands them to Ledgermigrate; ordinary reads and writes do not migrate them in place.
