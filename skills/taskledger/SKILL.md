---
name: taskledger
description: Manage staged coding tasks with plan approval, implementation logging, validation, locks, and fresh-context handoffs
license: Apache-2.0
compatibility: opencode
metadata:
  audience: coding-agents
  workflow: task-management
---

## When to use this skill

Use taskledger for staged coding work that needs a durable task record, reviewable plan, explicit user approval, implementation log, validation evidence, and fresh-context continuation.

## Never do these things

- Do not implement before a plan approval has been recorded. Prefer `plan accept` for explicit chat approval.
- Do not validate before implementation has been finished.
- Do not use repair commands (`repair lock`, `repair run`, `repair task`, `repair allocations`, `repair active-task`, `repair relation`, `repair index`, `repair change-runs`) in the normal lifecycle. Use them only for diagnosed corruption, after backing up the canonical configuration and resolved data mount and reviewing a dry-run plan. `repair change-runs` preserves the full original record and bytes in a task audit event, then removes only change records whose run is missing or is not an implementation run. Allocation transaction recovery (`repair allocations --recover`) is also exceptional; inspect its journal-backed plan first. For a normal expired implementation lock, use `implement resume --repair-expired-lock` instead.
- Do not break locks without a reason.
- Do not break locks for normal actor or harness transfer; use durable handoffs.
- Do not mark validation passed without checking every mandatory acceptance criterion.
- Do not inline large source files into taskledger records by default; use `@path` references.
- Do not import or call `taskledger.storage.*`, `taskledger.services.*`, or `taskledger.domain.*` from ad-hoc Python during normal task work. Use CLI commands or public `taskledger.api.*` only.
- Do not mutate archived tasks; unarchive first (`taskledger task unarchive TASK_ID --reason "..."`) unless the user explicitly requested read-only archived reporting.
- Do not pass approval escape hatches such as `--allow-empty-criteria`, `--allow-open-questions`, `--allow-empty-todos`, `--no-materialize-todos`, `--allow-lint-errors`, or `--allow-agent-approval` unless the user explicitly requested that bypass and gave a reason. All escape hatches require `--reason`.

## Core agent command path

Use this path first for routine work:

```text
usage
actor whoami
task active | task show | task create | task activate | task follow-up
ref show | ref parse
next-action | context | can
config list | config get | config set
plan start -> plan guidance -> plan template -> plan check -> plan upsert -> plan lint -> plan accept
question add | question add-many | question answer | question answer-many | question status | question answers
todo next | todo show | todo start | todo done | todo status
implement start | implement resume | implement change | implement scan-changes | implement finish
validate start | validate resume | validate status | validate command | validate check | validate finish
review record
handoff create | handoff review | handoff show | handoff claim | handoff release | handoff retarget | handoff close
```

Treat release, branch-ledger changes, repair/migration, network sync wrappers,
sync hooks, and `monitor` (human-only terminal observer) as advanced,
human-oriented, or repair support commands rather than normal lifecycle steps.

### Historical storage handoff

Taskledger detects historical storage layouts but does not mutate them. When doctor
reports `TASKLEDGER_MIGRATION_REQUIRED`, follow its Ledgermigrate inspect, plan,
and apply commands, then rerun `taskledger doctor`. Ambiguous historical
ownership must be resolved through Ledgermigrate's reviewed, source-bound
attribution workflow. Taskledger exposes no historical migration or recovery
commands. Do not copy old task directories or create storage bindings manually.

Current-format repairs remain available through the supported `repair` and
`storage` command groups. `storage set` changes topology only and does not
relocate data.

## Fresh context entry protocol

1. Run `taskledger usage`.
2. Run `taskledger actor whoami`.
3. Run `taskledger task active`.
4. Run `taskledger next-action`.
   - Treat this as the preferred fresh-context entrypoint.
   - Inspect `next_item` before parsing prose.
   - Run `next_command` when it is safe and appropriate.
   - Do not invent question answers, evidence, or approval notes.
5. Run `taskledger todo next`.
6. Run `taskledger context --for planner|implementer|validator --format markdown`.
7. Inspect `taskledger lock show` before active work.
8. Use `taskledger can implement` or `taskledger can validate` before those stages.
   - Use `taskledger can implement-resume` when `next-action` recommends resuming an existing implementation run.
   - Words such as “continue” or “resume work” do not imply the `implement resume`
     command. Always consult `next-action` first.
   - If lock diagnostics report `active_current_execution`, keep the lock and
     continue the todo loop. Do not resume or repair it.
9. If a durable handoff exists, claim it with `taskledger handoff claim handoff-0001` before continuing and close it after the intended next action starts.
10. After `taskledger import ... --replace`, assume imported locks are non-portable by default. Run `taskledger next-action`; if it reports `implement-resume`, use `taskledger implement resume --reason "Continue imported implementation."`.

11. Mutation commands (`todo add`, `todo done`, `todo undone`, `implement finish`) emit compact acknowledgements. For full task or todo detail, use `task show TASK_REF`, `task show` for the active task, `status`, `next-action`, or `todo show`.
    Example human output:

```text
todo-work: Implementation is in progress; 1 todos remain.
Next todo: todo-0001 -- Update next-action JSON payload.
Command: taskledger todo show todo-0001
Mark todo done after evidence exists: taskledger todo done todo-0001 --evidence "..."
Progress: 0/1 todos done
```

## User-requested review protocol

When the user asks to review, audit, check, verify, or assess an implementation
or completed task, treat the output as durable review evidence, not as
chat-only commentary.

1. Run the fresh context entry protocol and resolve the task explicitly.
2. Inspect the relevant task context, todos, implementation run, changed files,
   validation evidence, and user-provided review material.
3. Write the final review summary to a markdown file outside `.taskledger/`,
   for example `/tmp/taskledger-review-TASK_ID.md`.
4. Record the review before answering:
   `taskledger review record --task TASK_ID --result pass|fail|blocked --summary-file /tmp/taskledger-review-TASK_ID.md`
5. Verify persistence with `taskledger review list --task TASK_ID` or
   `taskledger review show REVIEW_ID --task TASK_ID`.
6. Include the recorded review id in the final response.

Use `pass` only when no blocking issues were found. Use `fail` when the
review finds a blocking implementation or acceptance-criteria problem. Use
`blocked` when evidence is insufficient, the review is incomplete, or a
required test/evidence gap remains.

Do not skip `review record` merely because the task is already `done`;
post-completion review records are allowed. Skip recording only when the
user explicitly requested read-only review, the task has no implementation
run, the task is archived and must not be mutated, or taskledger cannot
run. If skipped, state the reason explicitly.

## Actor and harness protocol

1. Before mutating taskledger state, verify identity with `taskledger actor whoami`.
2. If identity is wrong, use `taskledger actor set --type <type> --name <name> [--role <role>] [--tool <tool>]` and `taskledger harness set --name <name> [--kind <kind>]` to persist the correct identity.
3. Alternatively, set `TASKLEDGER_ACTOR_TYPE`, `TASKLEDGER_ACTOR_NAME`, `TASKLEDGER_ACTOR_ROLE`, `TASKLEDGER_HARNESS`, and `TASKLEDGER_SESSION_ID` environment variables. Env vars take priority over stored values.
4. Use `taskledger actor clear` and `taskledger harness clear` to remove stored identity and revert to env/auto-detection.
5. Never claim to be a user unless the user explicitly instructed it.
6. User-only actions remain user-only: plan approval, acceptance criterion waivers, and dependency waivers.
7. For handoffs, use `--intended-actor` and `--intended-harness` to document the target actor and harness.

## CLI failure protocol

If any `taskledger ...` command fails with a Python traceback before taskledger emits a normal human or JSON error:

1. Stop issuing mutating taskledger commands immediately.
2. Do not retry the same mutation with different text.
3. Run exactly one read-only health probe: `taskledger actor whoami`.
4. If the health probe fails with the same import traceback, report that taskledger CLI startup is broken and no ledger mutation was recorded.
5. If the health probe succeeds, rerun the failed command once, then continue.
6. For repeated setup mutations, prefer batch commands such as `question add-many` when available.
7. If a command fails with a usage/parse error, do not retry a mutating command by dropping the target selector. Inspect `--help` and use explicit targeting:
   - task-resource commands: `taskledger task show TASK_REF`,
     `taskledger task cancel TASK_REF --reason "..."`, and
     `taskledger task uncancel --task TASK_REF --reason "..."`
   - cancellation uses exactly one target selector: positional `TASK_REF`,
     `--task TASK_REF`, or `--active`; never combine selectors
   - workflow commands: `taskledger plan start --task TASK_REF`, `taskledger implement start --task TASK_REF`, `taskledger validate start --task TASK_REF`

## Project-scoped storage protocol

Taskledger stores one active task namespace per project. Git branches, worktrees,
and checkout-local paths do not select separate task histories.

- Do not use `taskledger ledger` commands. That command group is removed.
- Preserve layout-6 source refs only as migration provenance, never as runtime selectors.
- Historical storage and recovery are owned by Ledgermigrate. Taskledger only
  detects old formats and hands them off through `TASKLEDGER_MIGRATION_REQUIRED`.

## Release boundary protocol

Use taskledger only to record the task boundary for a release. Taskledger does
not create changelog entries, render changelog context, or edit `CHANGELOG.md`.

1. Record and inspect release boundaries with:
   - `taskledger release tag VERSION --at-task TASK_ID --note "..."`
   - `taskledger release list`
   - `taskledger release show VERSION`
2. Release boundaries must point to done tasks. Resolve the task explicitly first:
   - `taskledger task dossier TASK_REF --format markdown`
3. When machine output is needed, `--json` is root-level:
   - correct: `taskledger --json release show 0.4.1`
   - incorrect: `taskledger release show 0.4.1 --json`
4. `release show` includes a read-only `work_projection` of completed local work for
   the release interval. It includes local ExternalWork evidence once, omits
   incomplete work, and is not a changelog entry.
5. Do not create changelog entries or edit `CHANGELOG.md` with taskledger. When the
   user asks for release notes, changelog entries, or `CHANGELOG.md` updates, use
   the `releaseledger` skill and releaseledger commands. Load both the taskledger
   and releaseledger skills when cross-ledger release notes need task context.

## Optional worker pipeline overlay

- Worker pipelines are optional project-local overlays, not mandatory lifecycle stages.
- No `[worker_pipeline]` config means no workflow change.
- Use `taskledger pipeline show`, `taskledger pipeline list`, and `taskledger pipeline next` to inspect the configured overlay.
- Use `taskledger context --worker STEP_ID` or `taskledger pipeline context STEP_ID` to render a worker-specific context on top of the existing base context.
- Use `taskledger handoff create --worker STEP_ID` to derive handoff mode and context from a configured worker step.
- In `guided` mode, inspect `taskledger next-action` for `worker_pipeline.next_step`, `context_command`, and `handoff_command` hints. These are advisory only; they do not add new lifecycle gates.
- For review worker steps, persist final review output with `taskledger review record --worker STEP_ID --result pass|fail|blocked --summary-file REVIEW.md` (or `--summary`).
- Reviewer worker steps (`spec-reviewer`, `code-reviewer`) may require `--scope task` when no focused run is available.
- Use `taskledger plan template --with-worker-pipeline --file ./plan.md` only when the project has an enabled worker pipeline and the task should use worker-tagged plan todos.
- `worker_step` on plan todos is valid only when the project has an enabled worker pipeline.

## Planning protocol

1. `taskledger task create "Short task request" --slug <slug>` when creating a fresh task.
2. For manually completed work (operational tasks, exploratory work, or tasks finished outside the task-first workflow), use `taskledger task record "Title" --summary "..." --change PATH:KIND:SUMMARY` to create a done task directly. **Never use `task record` as a shortcut for active task management**: it records already-completed work only, and does not acquire locks or replace the normal lifecycle gates.
3. `taskledger task activate <slug>` to activate the newly created task for planning.
4. For existing tasks, `taskledger task activate <slug>`.
5. `taskledger plan start`
   - At planning start, run `taskledger plan guidance`. Built-in plan-input guidance is always available; a project prompt profile adds project-local advice. Follow it when drafting questions, acceptance criteria, todos, and validation hints. Treat it as advisory; never use it to bypass approval, validation, locks, or required user answers.
6. Add questions with `taskledger question add --text "..." --required-for-plan` when decisions are missing.
   - Use `taskledger question add-many --required-for-plan --text $'Question 1\nQuestion 2'` when you already know multiple questions.
7. Ask the questions directly in the harness chat. Do not ask the user to run `taskledger question answer`.
8. Stop after asking required questions; do not invent answers.
9. Required planning questions are user-blocking. Do not satisfy them from repository inference. Record required answers only from explicit user responses with `--source explicit_user_chat` (or `--from-user-chat`).
10. When the user answers in chat, record the answers yourself with `taskledger question answer-many` or `taskledger question answer`.
11. Run `taskledger question status` and review all answered questions with `taskledger question answers` before writing the plan.
12. Before reading source files to discover plan format, run `taskledger plan template --from-answers --file ./plan.md` when answered questions exist, or `taskledger plan template --file ./plan.md` for a fresh plan skeleton.
    - Preserve the template field names. Do not hand-write Taskledger front matter from memory.
    - Acceptance criteria use `text`, not `description`. Todo-level `files:` are not captured by Taskledger.
    - If the project has an enabled worker pipeline and this task should use worker-tagged todos, add `--with-worker-pipeline`.
13. After editing `./plan.md`, always run: `taskledger plan check --file ./plan.md`.
14. If answered questions exist, write the next plan with `taskledger plan upsert --from-answers --file ./plan.md`.
15. Use `taskledger plan upsert --file ./plan.md` for plans that are not based on newly answered questions.
16. Never edit `.taskledger/` files directly. Treat `.taskledger/` as Taskledger private durable state.
17. To revise a proposed plan in `plan_review`, prepare the complete draft before entering revision planning:

- Export read-only to `./plan.revision.md`: `taskledger plan export --version latest --file ./plan.revision.md`.
- Edit the exported workspace file and check it: `taskledger plan check --file ./plan.revision.md`.
- Submit only the checked draft with `taskledger plan upsert --auto-revise --file ./plan.revision.md`.
- Inspect the diff and review the proposed version before asking the user to approve it.
- If an edited `./plan.md` already exists, check and submit it directly with `taskledger plan check --file ./plan.md` and `taskledger plan upsert --auto-revise --file ./plan.md`.
- Do not run `plan revise` merely to prepare an export from `plan_review`; prepare
  and check the draft first. From active implementation, run `plan revise` only as
  a deliberate replanning transition. It stops the matching owned implementation
  run, returns the task to planning, and preserves todo evidence. Then prepare and
  submit a new plan without `--auto-revise`; explicit approval is required again
  before implementation.
- Auto-revision proposes a version; it does not accept or approve it. Preserve the explicit user approval gate.
- For simple structured removals, prefer `taskledger plan amend ... --reason "..."`.

17. Ensure the plan front matter includes `acceptance_criteria` and `todos`; approved plan todos materialize into the implementation checklist.
18. For diagnostic commands needed to build the plan, preserve their output in a linked artifact or use `taskledger plan command -- ...`.
19. A proposed plan must include concrete `acceptance_criteria` and `todos` in front matter unless the user explicitly says the task is trivial.
20. After writing the plan, do not run `taskledger repair lock`; planning locks are released by plan proposal/upsert. Run `taskledger next-action`.
21. After `taskledger plan upsert --from-answers`, run `taskledger question status`. If it still reports `Plan regeneration needed: True`, do not ask for approval. Inspect `taskledger question answers`, `taskledger plan show --version N`, and `taskledger doctor`.
22. Before asking the user to approve, run `taskledger plan review --version N` and paste or summarize the rendered review. Then run `taskledger plan lint --version N` if the review did not include lint. Do not record approval until the user explicitly approves.
23. Record approval only with clear user intent such as approve, accept, go ahead, or start implementation. Use `taskledger plan accept --version N --note "User approved in harness: ..."` to record that decision.

### Approval presentation protocol

Before asking the user to approve a proposed plan:

1. Run `taskledger plan review --version N`.
2. Present a readable approval brief in chat. Do not only say that the plan is ready.
3. Include, in this order:
   - scope / decision status
   - required question status as `Questions X/Y answered`
   - proposed plan title
   - `Summary`
   - `Implementation Changes`
   - `Tests`
   - `Assumptions`
   - `Out of Scope / Deferred`
   - exact approval instruction
4. Use the stored plan body and machine-readable commitments from the review output. Do not invent extra scope.
5. If review output reports blockers, do not ask for approval. Present the blockers and the next remediation command.
6. If no blockers remain, ask for explicit approval using wording like:
   `Reply with "approve" or "go ahead" to start implementation.`

Bad approval prompt:

```text
Plan plan-v1 is ready for approval. It covers tests and docs. Reply approve.
```

Good approval prompt:

```text
Use the structured approval brief above, including scope status, question counts,
summary, implementation changes, tests, assumptions, and out-of-scope notes.
```

24. Never replace a user-provided rich plan with only generated YAML criteria and todos. Preserve the user's plan body after the front matter and use front matter only to expose machine-readable fields to Taskledger.
25. A Taskledger plan is not just YAML front matter. The YAML block is for machine-readable `goal`, `acceptance_criteria`, `todos`, file links, and test commands. The rich human plan must remain as Markdown after the second `---`. Before approval, inspect `taskledger plan show --version N` or the saved `plan-vN.md` and verify that the accepted plan body is non-empty and contains the implementation rationale.

The plan file should use version ids like `plan-v1`, `plan-v2` in references. Do not use zero-padded forms.

## Implementation protocol

1. `taskledger context --for implementer --format markdown`
2. `taskledger implement start`
   - If validation already failed and the plan is still correct, prefer `taskledger implement restart --summary "Fix failed validation findings."`
   - If implementation start fails because another run is already running, stop and run `taskledger doctor`, not only `taskledger doctor locks`.
   - Do not edit project code until implementation has started or a valid implementation resume command succeeds.
3. `taskledger implement checklist` - review the mandatory and optional todo checklist before starting.
4. If no todos exist, create a concrete checklist: `taskledger todo add --text "..."`. Todo source is inferred automatically from the active lock: `implementer` during implementation, `planner` during planning, `user` otherwise.
5. Work one todo at a time:
   - Before the first direct editor write in another repository, run `taskledger implement touch --path ../B` from the origin project. Keep the origin task and implementation run active, and repeat for each target before editing.
   - `implement touch` resolves the exact initialized Ledgercore project, captures its baseline, and idempotently creates a target-local ExternalWork record. It is not a workspace registration command.
   - If touch reports an uninitialized, incompatible, read-only, ambiguous, or truncated target, do not initialize it or silently continue under another ledger. Keep origin evidence and report the limitation.
   - Implementation start performs bounded, read-only discovery across the origin, immediate siblings, nested repositories, known Git worktrees, and encountered targets. It never initializes projects or follows symlinks. Eligibility requires exact initialized canonical roots, unique identities, and writable data/runtime mounts; truncated or ambiguous discovery is not exhaustive.
   - `implement external list --task TASK` is read-only and shows exact UUID, source, state, eligibility, and decision evidence.
   - For a changed discovered target only, `implement external resolve --task TASK --target UUID --disposition not-in-scope --reason "..."` stores the reviewed decision in the origin manifest. Never exclude explicit touches, linked records, command/validation evidence, or uncertain identities.
   - Resolution is snapshot-bound. If the target changes later, inspect the new delta before `--replace-stale`; the superseded decision remains in history. Finish must still pass todo and origin snapshot gates. A resolved target cannot receive implementation or validation evidence later in the same run.
   - Do not create a separate ExternalWork record for each file or change. Touch each target once before direct editor writes; managed command wrappers create or reuse target-local records and capture command/validation evidence.
   - For managed commands in another repository, use `taskledger implement command --cwd ../B -- ...` or `taskledger validate command --cwd ../B -- ...`. Taskledger resolves the exact target and records target-local evidence before returning; do not rely on arbitrary shell `cd` text for attribution.
   - Failed external validation attempts remain in the target record. A target change after validation makes that evidence stale, so rerun the target validation before `validate finish`.
   - Make the code changes
   - `taskledger implement change --path ... --kind edit --summary "..."`
   - Run verification through `taskledger implement command -- ...` so exit code and output are recorded.
   - Managed `plan command`, `implement command`, and `validate command` pass argv after `--` without a shell. `implement command` and `validate command` accept command-local `--cwd PATH`; otherwise the child uses the CLI invocation directory or explicit `--root`. Workspace discovery does not change the child cwd.
   - Use normal project commands such as `python -m pytest`, `pytest`, `ruff`, or `mypy` inside managed commands. Origin commands use the inherited or workspace-local environment; an external `--cwd` prefers the target's `.venv` or `venv` and does not inherit the origin virtualenv activation.
   - Human mode emits captured child stdout/stderr before the summary. JSON mode keeps stdout/stderr and the actual child cwd inside the result envelope.
   - Both wrappers mirror the inner command exit code by default. Use `--allow-failure` when you intentionally want to record a non-zero inner command without failing the wrapper command; the recorded child failure remains unchanged.
   - Mark each todo done only after the relevant command or inspection evidence exists: `taskledger todo done <todo-id> --evidence "check-NNNN exited 0"`.
   - Optional: add `--source planner|implementer|user` to override the inferred source, though this is rarely needed.
6. `taskledger implement checklist` after each meaningful change to track progress.
7. In Git workspaces, prefer `taskledger implement scan-changes --from-git --summary "..."` before `implement finish` so change evidence includes a git-backed reconciliation checkpoint.
8. Do not run `implement finish` until `todo status` says all todos are complete.
9. `taskledger implement finish --summary "Completed all implementation todos..."`
10. For any user-requested review, record durable code review evidence after implementation with `taskledger review record ...` before answering; this is allowed before validation starts or after the task is already `done`.

**Critical**: `implement finish` will block until all non-skipped todos are done. Use `todo status` to verify readiness.

## Post-completion follow-up deltas

When a task is done and the user requests a small later change, do not reopen or mutate the completed task. Create a follow-up task linked to the completed parent:

```bash
taskledger task follow-up PARENT_REF "Short delta title" --description "..." --activate
```

Then run the normal compact lifecycle on the follow-up task. Keep the plan small, but preserve approval, implementation evidence, and validation evidence.

### Whole-task continuation rule

When the user requests completion of the whole approved task, treat actionable
`next-action` steps as non-terminal. Do not return a final response merely because
a patch or test batch succeeded. Work on one focused todo at a time, record its
changes and checks, and explicitly mark it done with evidence only when fully
satisfied. Otherwise continue the same todo. After completion, inspect
`taskledger --json next-action` and continue while `execution.continuation_required`
is true. Do not switch to a different active todo without an explicit transition.
If `next-action` reports `action=todo-work` and `execution.continuation_required=true`, an `active_same_actor` lock is not by itself a stop condition. Do not call `implement resume`, `can implement-resume`, `doctor`, or `handoff` solely because that classification is present. Continue the existing todo with the active run. A successful baseline test run is evidence, not task completion. Do not end the response after baseline tests if the current todo requires source changes and no source changes have been recorded. Before returning a final response during implementation, run `taskledger --json next-action`; if `execution.continuation_required=true`, continue work in the same response unless an external tool/runtime limit prevents further execution.

Do not voluntarily stop an implementation turn with all of these conditions: `continuation_required=true`, an active todo remains incomplete, no user input is required, no external blocker exists, and no source change/evidence satisfies the todo. In that state, continue implementing.

Stop for a terminal task, required user input or approval, an external or manual
blocker, another actor's lock, an unrecoverable tool or environment failure, or an
explicit user stop request. Focus on one todo is not one todo per chat response.

## Compact implementation loop

For routine same-session implementation, prefer the next action and the single
next todo over a broad generated context read:

```bash
taskledger --json next-action
taskledger --json todo next
taskledger todo show todo-0003
taskledger todo start todo-0003
# implement only that todo
taskledger implement command -- pytest tests/...
taskledger todo done todo-0003 --evidence "pytest tests/... passed"
taskledger --json next-action
```

Rules for agents:

1. Prefer `next-action` and `todo next` over generated context during normal work.
2. Use `validation_hint` before marking a todo done.
3. Mark a todo done only after evidence exists.
4. `todo done` renews the implementation lease only when this execution proves
   ownership. Read-only commands and other sessions do not renew it.
5. Record concise evidence.
6. Do not create handoffs or context bundles unless the user explicitly asked to switch harness or session.

## Which read command to use

| Need                      | Command                                             |
| ------------------------- | --------------------------------------------------- |
| Fresh session summary     | `usage`                                             |
| Next step                 | `next-action`                                       |
| Next implementation item  | `todo next`                                         |
| Active task summary       | `task show`                                         |
| Specific task summary     | `task show TASK_REF` or `task show --task TASK_REF` |
| Project/ledger overview   | `status`, `tree`                                    |
| Storage location          | `storage where`                                     |
| Sync safety check         | `sync preflight`                                    |
| Human dashboard           | `monitor`                                           |
| Offline work history      | `history`                                           |
| Reviewable report         | `task report`                                       |
| LLM/agent compiled export | `task export`                                       |
| Fresh worker context      | `context` or durable `handoff show`                 |
| Command audit             | `task transcript`                                   |

`taskledger history` works without an active task and reads only the current
project's local records. It does not resolve origin repositories or alter
task-only counts. Use `task report TASK_REF --section external-work` for origin run
projections. Handoff context also carries local ExternalWork records and target
finalization state.
Use `taskledger --root TARGET --json doctor` to diagnose invalid or missing local evidence and pending finalization. Do not replay a pending or unknown command automatically; inspect the target state and rerun validation when needed.
`task dossier` and root `view` remain advanced read surfaces. Prefer `context --for planner|implementer|validator` and `handoff show` for agent protocols. Use `file status TASK_REF` when you need linked-file drift checks.

## Validation protocol

1. `taskledger context --for validator --format markdown`
2. `taskledger validate start`
3. Check `taskledger validate status` to see current validation state and blockers.
4. Run verification with `taskledger validate command -- ...` whenever practical.
   - If a passing implementation check is reported reusable for the exact current snapshot, a validator may cite it explicitly with `--from-implementation-check CHECK_ID` instead of rerunning that command.
5. Record criterion results: `taskledger validate check --criterion ac-0001 --status pass|fail|warn|not_run --evidence "..."`
6. Optionally waive criteria with user authority: `taskledger validate waive --criterion ac-0001 --reason "..."`.
7. Check `taskledger validate status` again to confirm all mandatory gates pass.
8. Finish with `taskledger validate finish --result passed|failed|blocked --summary "..."`.
   - For passed runs, prefer a concise done-work summary that can be reused by release-note tooling.

### Validation command failure classification

A non-zero validation command is not automatically a failed acceptance criterion. Before `validate check --status fail`, determine whether the command actually evaluated the target behavior.

- **Target failure:** the check executed correctly and the accepted behavior failed. Record the criterion as `fail`.
- **probe/setup failure:** the validator command is invalid or could not reach the target behavior, for example because of cwd, imports, quoting, fixtures, or relative/absolute path representation. Correct the probe and rerun. Do not mark the criterion failed solely because the probe was malformed.
- If durable state is needed while repairing a probe, record the criterion as `not_run` with `--details` explaining the probe problem.
- For path-set comparisons, normalize both sides against the same explicit project root before equality checks.

If a validation lock expires while its run is still running, do not start a new validation run or discard its existing checks. Inspect `taskledger lock show --task TASK`, then:

- If classification is `expired` and the lock matches the latest running validation run, run `taskledger validate resume --task TASK --repair-expired-lock --reason "Continue validation after timeout."`.
- If an operator already removed the expired lock, run `taskledger validate resume --task TASK --reason "Reacquire validation lock after repair."`.
- Continue with `taskledger validate status`, `taskledger validate check ...`, and `taskledger validate finish ...`.

Resume reacquires the lock for the same run and preserves recorded validation evidence.

### Recovery Rules

- If validation fails, record the failure and do not hide it.
- Do not treat code review summaries as validation evidence unless the validation stage records criterion checks separately.
- Run `taskledger validate status` to inspect all blocking issues before finishing.
- If `validate start` reports `IMPLEMENTATION_SNAPSHOT_MISMATCH`, do not stage or unstage files blindly. Run `validate status` or `can validate`. If the user accepts the current workspace as the implementation result, run `taskledger implement snapshot refresh --reason "..."` and then `taskledger validate start`.
- If validation fails because implementation has a bug, finish validation as failed, run `taskledger next-action`, then restart implementation with `taskledger implement restart`. Use implementation context or an implementation handoff for the next actor.

### Storage-corruption recovery

- Snapshot the canonical configuration and the full resolved data mount before repair; `storage where` identifies mounts without assuming data is checkout-local.
- Start with read-only `doctor`, `doctor schema`, `doctor indexes`, and allocation-provenance audit output. Preserve those results.
- Treat lock file health, lease state, and identity binding separately. A readable expired lock with unresolved identity is not malformed or automatically repairable, and remains a migration blocker. Doctor continues physical run/lock checks for known bundles when logical identity scans are skipped; run metadata does not override physical ownership.
- Keep `repair task-dirs` narrow. It removes only empty slug directories supported by valid physical task records. It does not remove task-ID directories or require global identity uniqueness.
- Use explicit physical source scope, never a display alias. Allocation protection checks active-task pointers, locks, and running runs physically inside each selected source. A run stored under a surviving UUID owner does not belong to a different source merely because its metadata names that source.
- If an allocation plan reports an `active_task_pointer` blocker, do not apply it. Rebind a damaged or ambiguous pointer only to an explicitly verified UUIDv7 owner, using a reviewed `repair active-task` plan. Then make and review a fresh allocation dry-run; apply only that exact plan ID with a reason. Clear only a proven missing reference.
- Treat `repair allocations --all` as one coordinated transaction. Review every selected physical source and the full preflight; the command must not leave a subset silently reported as successful. A non-zero exit, non-`applied` status, or nonzero failure count is a failed repair even when some evidence was committed.
- For historical authoritative identity conflicts, use `repair allocations --conflicts` even when no incomplete directory remains. Review the full plan; use `--allow-unverifiable` only after explicit operator approval, then apply the exact plan ID and same selector/override posture with a reason. Never invent `--reconcile-source-id` or infer a legacy ID from a quarantine path.
- Tombstone retirement preserves original tombstone bytes and the quarantine payload, creates no replacement tombstone, and records source provenance as unverifiable. A committed subset may report `ledger_healthy: false` with expected remaining conflicts; inspect those separately instead of treating the valid repair as rolled back. Re-run Doctor and allocation audit after apply.
- For an interrupted allocation repair, inspect `repair allocations --transactions`, then run `repair allocations --recover TRANSACTION_ID` to review the exact journal and observed filesystem state. Apply only its current plan ID with a reason. Recovery rolls back an incomplete staging transaction or replays pending audit events; never edit or delete transaction journals by hand.
- End-to-end sequence: backup → Doctor and allocation audit → resolve any pointer blocker by explicit rebind → fresh reviewed allocation plan → apply that exact plan → verify strict identity, allocation audit, and Doctor → resume the normal task workflow. Never infer a replacement task or treat Doctor `ok: true` alone as proof of health.
- Do not rebuild indexes until identity, relationship, and schema checks are healthy. Preserve tombstones and quarantine payloads; do not manually delete evidence.
- Follow [`docs/recovery_identity.md`](../../docs/recovery_identity.md) for the full runbook. Its Readio section is written guidance for a separate operator only; do not discover, access, or mutate that external ledger as part of Taskledger work.

### Waiver Rules

- Only user actors can waive acceptance criteria.
- Each waiver must include a reason and is permanently recorded in the validation history.
- Waived criteria are marked as satisfied for gate checking but remain visible in status reports.

## Opaque links and external artifacts

Taskledger stores task-local work state and opaque links. Cross-ledger
semantics belong to an organizer such as ledgerdeck. Use `taskledger link`
or `taskledger file` for references to external artifacts; taskledger does
not interpret those references.

```bash
taskledger link add --url specs/behavior/features/checkout/payment.feature --label "behavior spec"
taskledger file link specs/behavior/features/checkout/payment.feature --kind doc --label "behavior spec"
taskledger validate check --criterion ac-0001 --status pass --evidence "pytest tests/test_checkout_payment.py::test_payment_flow"
taskledger validate check --criterion ac-0001 --status pass --from-implementation-check check-0002 --details "Reused exact-snapshot implementation evidence"
```

## Required logging

- Every implementation run must have a todo checklist unless the user explicitly says the task is too small.
- Log every meaningful implementation change with `taskledger implement change`.
- Record deviations from the approved plan with `taskledger implement deviation`.
- Mark todos done with evidence: `taskledger todo done <todo-id> --evidence "pytest -q"`.
- When transcript logging is enabled in project config, run task-relevant commands through `taskledger plan command -- ...`, `taskledger implement command -- ...`, or `taskledger validate command -- ...` so stdout/stderr becomes durable transcript evidence. The managed result and shell log include the actual child cwd.
- Do not paste secrets into command arguments, evidence strings, or expected command output when transcript logging is enabled.
- Use `taskledger handoff create --mode implementation|validation --intended-actor agent --intended-harness codex` when switching actor or harness.
- Use `taskledger handoff claim handoff-0001` before continuing work from a handoff.
- Use `taskledger file add --path ... --kind code|test|doc|config|dir|other` for files that matter.
- Store failed validation; do not hide it.

## Fresh-worker context protocol

Use focused contexts for one-worker tasks:

- Implement one todo:
  `taskledger context --for implementer --todo todo-0003`
- Review spec compliance for an implementation run:
  `taskledger context --for spec-reviewer --run run-0008`
- Review code quality for an implementation run:
  `taskledger context --for code-reviewer --run run-0008`
- Store durable handoff context before switching harness:
  `taskledger handoff create --mode implementation --todo todo-0003`

## Handoff protocol

Use durable handoffs when switching harnesses or switching between human and agent work.

To hand work to another actor:

1. Run `taskledger handoff create --mode implementation|validation --intended-actor agent|user --intended-harness codex --summary "..."`
2. Do not break a lock for normal transfer.
3. Tell the receiving actor to claim the handoff before continuing.

To receive work:

1. Run `taskledger actor whoami`.
2. Run `taskledger handoff claim handoff-0001`.
3. Run `taskledger next-action`.
4. Run `taskledger context --for implementer|validator --format markdown`.

## Cross-harness review handoff protocol

For an independent review of an implementation run, the producer creates a review handoff:

```bash
taskledger handoff review --run RUN_ID --kind code --intended-harness HARNESS
# or: taskledger handoff create --mode review --for code-reviewer --run RUN_ID ...
```

The receiving harness claims and reads the durable review context, then records evidence through the handoff:

```bash
taskledger handoff claim HANDOFF_ID
taskledger handoff show HANDOFF_ID --format markdown
taskledger review record --handoff HANDOFF_ID --result pass|fail|blocked --summary-file REVIEW.md
taskledger handoff close HANDOFF_ID --reason "Review recorded."
```

A review handoff is read-only with respect to implementation lifecycle. Do not run `implement resume`, acquire/transfer/break the implementation lock, or mark implementation todos done merely to perform review. The implementation owner should stop modifying the reviewed snapshot while review is in progress. If the reviewer is interrupted, use `taskledger handoff release HANDOFF_ID --reason "..."`; use `handoff retarget` only for an open handoff. Same-session claims are idempotent and claim/release history is retained.

## Never do these things

- Do not finish implementation while `taskledger todo status` shows open, active, or blocked todos.
- Do not skip mandatory todos unless the user explicitly authorizes the skip with a reason.
- Do not rely on prior chat context when a taskledger handoff exists; claim and read the durable context.

## Failure handling

- If an implementation lock has expired between sessions and the run is still resumable, use `taskledger implement resume --repair-expired-lock --reason "..."`. This is the normal fresh-session continuation path for expired implementation locks.
- If a lock is stale, inspect it first with `taskledger lock show` or `taskledger next-action` (both return a `classification`), then run `taskledger repair lock --reason "..."` only when diagnostics prove corruption, expiry, or a dead local holder PID. Use generic `repair lock` only when `doctor`/`lock show` confirms corrupted or orphaned state, not for normal expired implementation locks.

Lock recovery decision tree:

1. Run `taskledger lock show --task TASK` or `taskledger next-action`.
2. If there is no lock, follow `next-action`.
3. If `classification` is `active_current_execution`, keep the lock and continue
   the todo loop. Do not run `implement resume` or repair the lock.
4. If `classification` is `expired` and it is an implementation lock for a
   running run, run `taskledger implement resume --repair-expired-lock --task TASK --reason "..."`.
5. If `classification` is `expired` and the lock matches the latest running
   validation run, run `taskledger validate resume --task TASK --repair-expired-lock --reason "..."`.
6. If `classification` is `active_dead_local_process`, run
   `taskledger repair lock --task TASK --reason "Holder PID ... is no longer running."`, then resume the matching run with `implement resume` or `validate resume`.
7. If `classification` is `active_live_local_process` or `active_other_actor`,
   do not repair; use a handoff or wait for the holder to release.
8. If `classification` is `active_unverifiable_remote_or_unknown_process`, do
   not infer staleness from local process checks; inspect handoffs or ask the
   user before repairing.

`--repair-expired-lock` is not a general stale-lock takeover flag. It only handles locks whose `expires_at` is in the past. For non-expired active locks, use the classification returned by `lock show` or `next-action`.

- If breaking an implementation lock leaves a running implementation run behind, use `taskledger implement resume --reason "..."` instead of `implement start`.
- If a cancelled task still has a nonterminal orphaned run, inspect doctor
  diagnostics and the run/lock state. Use `taskledger repair run --task TASK --run RUN --reason "..."` only for the diagnosed orphan, then uncancel to a
  durable stage. Do not resume a run belonging to a cancelled task.
- If `taskledger next-action` recommends a command but `taskledger can <action>` rejects it, treat this as a lifecycle inconsistency. Run `taskledger doctor` and follow the repair guidance.
- Use `taskledger repair run --task TASK --run RUN --reason "..."` only when
  diagnostics identify an orphaned running planning run, an orphaned nonterminal
  run on a cancelled task, or an orphaned implementation run on a task reopened for
  planning. Never repair a run with a matching active lock.
- If doctor reports a running implementation run with no matching lock and the task is still resumable, run `taskledger implement resume --task TASK --run RUN --reason "Reacquire implementation lock."`.
- Never use repair to bypass approval, validation, or active implementation locks.
- If validation fails, record the failure and return to implementation or replanning.
- Missing or empty checkout-local indexes caches are bootstrapped automatically
  before canonical mutations and rebuilt from authoritative records. A
  non-empty unbound cache is quarantined rather than deleted; conflicting
  markers are not auto-adopted. Read-only commands do not bootstrap the cache.
- If indexes are stale or an unusual cache-binding problem needs explicit
  repair, run `taskledger repair index`. Do not tell users to manually create
  `.ledger-project.toml`.
- If a task is truly cancelled and the user wants to continue, use
  `taskledger task uncancel --task TASK_REF --reason "..." [--to STAGE]` to
  restore one durable non-active stage: `draft`, `plan_review`, `approved`,
  `implemented`, or `failed_validation`. `plan_review` needs a proposed plan,
  `approved` an accepted plan, `implemented` a finished implementation run, and
  `failed_validation` accepted-plan plus failed/blocked validation evidence.
  Repair diagnosed nonterminal orphaned runs first.
- If dependencies must be bypassed, only a user waiver may unblock implementation.

## Transcript review mode

Use transcript review rendering for fast post-run diagnosis:

```bash
taskledger task transcript --task TASK_REF
taskledger task transcript --task TASK_REF --raw
taskledger task transcript --task TASK_REF --failures
```

Review mode is the default. Use `--raw` when full per-record audit rows are needed.

## Command examples

```bash
taskledger actor whoami
taskledger actor set --type agent --name my-agent --role implementer
taskledger actor clear
taskledger harness set --name pi --kind agent_harness
taskledger harness clear
taskledger task create "Parser fix" --slug parser-fix
taskledger task follow-up parser-fix "Rename parser copy" --description "Small post-completion delta." --activate
taskledger question add --text "Should legacy storage be removed?" --required-for-plan
taskledger question add-many --required-for-plan --text $'What release boundary should be used?\nShould the changelog include validation evidence?'
taskledger question answer --question q-0001 --text "No." --from-user-chat
taskledger question answer-many --text $'q-0001: No.\nq-0002: Yes.' --from-user-chat
taskledger question answer-many --text "q-0001: No." --text "q-0002: Yes." --from-user-chat
taskledger question answer-many --file answers.yaml --source explicit_user_chat
taskledger question status
taskledger question answers
taskledger question list --status answered
taskledger next-action
# Read advisory planning guidance before drafting plan content.
taskledger plan guidance
taskledger plan template --from-answers --file ./plan.md
# edit plan.md
taskledger plan check --file ./plan.md
taskledger plan upsert --from-answers --file ./plan.md
taskledger plan review --version 1
taskledger plan lint --version 1
taskledger plan accept --version 1 --note "User approved in harness."
taskledger context --for implementer --format markdown
taskledger context --for implementer --todo todo-0003
taskledger context --for spec-reviewer --run run-0008
taskledger context --for code-reviewer --run run-0008
taskledger review record --worker code-review --from-git --result pass --summary-file ./REVIEW.md
taskledger release tag 0.4.1 --at-task task-0030 --note "0.4.1 released"
taskledger release list
taskledger release show 0.4.1
taskledger task dossier task-0035 --format markdown
taskledger import ./taskledger-transfer.tar.gz --dry-run
taskledger export --task task-0040
taskledger export task-0040 -o ./task0040.tar.gz
taskledger import ./task0040.tar.gz --id-policy renumber-on-conflict
taskledger storage where
taskledger sync preflight
taskledger sync status
taskledger export --output ./taskledger-transfer.tar.gz
taskledger import ./taskledger-transfer.tar.gz --dry-run
taskledger sync git status
taskledger sync git pull
taskledger sync git push
taskledger sync git push --message "Checkpoint task state."
taskledger implement resume --reason "Reacquire implementation lock for existing running run."
taskledger implement resume --repair-expired-lock --reason "Continue after expired lock."
taskledger implement restart --summary "Fix failed validation findings."
taskledger implement change --path taskledger/services/validation_flow.py --kind edit --summary "Hardened validation gates."
taskledger task uncancel --task TASK_REF --actor agent --allow-agent-uncancel --reason "User explicitly requested continuation in harness."
taskledger todo done todo-0001 --evidence "uv run pytest -q" --artifact tests/test_parser.py
taskledger validate check --criterion ac-0001 --status pass --evidence "uv run pytest -q"
taskledger handoff create --mode implementation --todo todo-0003 --intended-actor agent --intended-harness codex --summary "Ready for focused implementation."
taskledger handoff review --run run-0002 --kind code --intended-harness pi
taskledger review record --handoff handoff-0001 --result pass --summary-file ./REVIEW.md
taskledger handoff release handoff-0001 --reason "Reviewer session interrupted."
taskledger handoff create --mode validation --intended-actor agent --intended-harness codex --summary "Ready for validation."
taskledger task dossier --format markdown
taskledger task export task-0030 -o task-0030.llm.md
```

## Task-centered traceability

Taskledger owns temporal work truth. Cross-ledger links are opaque file or
ID references.

Use `taskledger trace TASK --format json` for a read-only `taskledger.trace.v1`
bundle that exposes task IDs, accepted AC IDs, opaque link refs, source refs,
evidence refs, implementation/review refs, and handoffs.

## Canonical storage layout

New projects use `.ledger/ledger.toml` with schema version 3 and the Taskledger
config at `.ledger/taskledger/config.toml`. The manifest's
`[ledgers.taskledger]` registration is authoritative; a config directory or
binding marker alone does not register a tool. The default `data` mount is
persistent external storage rooted at `../ledger`; `indexes` is always cache
storage. A machine-local `.ledger/ledger.local.toml` may override the data mount
with `user-data`. Resolve both mounts through `taskledger storage where` or
`taskledger storage path`, and change them with `taskledger storage set` or
`taskledger storage clear-override`.

Once `.ledger/ledger.toml` is found, never fall back to root `taskledger.toml`,
`.taskledger.toml`, or `.taskledger/`, even when Taskledger is unregistered,
uninitialized, or invalid. Read commands must not initialize directories,
indexes, or project-local logs. Canonical-unregistered mutations must stop
before writing with `TASKLEDGER_REGISTRATION_MISSING`; use `taskledger init` to
add the registration. Doctor reports orphan canonical configs, legacy shadow
projects, and `TASKLEDGER_SPLIT_BRAIN` when both roots contain records. Back up
and inspect both roots before explicit recovery; never auto-delete or auto-merge
shadow histories.

### UUID-backed task bundles and numeric aliases

In storage layout 6, canonical task bundles live under `<data-root>/ledgers/<ledger_ref>/tasks/<uuidv7>/`. UUIDv7 is the stable physical storage identity and authoritative cross-task relationship key. The user-facing `task-####` reference remains the normal CLI/API alias; it is derived from the UUID identity inventory and is not a directory name. Use Taskledger commands and resolved references rather than constructing task paths from numeric aliases.

Existing layout-5 numeric bundles migrate deterministically and recoverably to UUIDv7 directories before the first mutation. The migration preserves ordinal gaps and reserves tombstoned or incomplete allocations so aliases are not accidentally reused. Read-only commands do not migrate. Do not manually rename or copy task directories; let the migration preflight and recovery flow handle conversion.
