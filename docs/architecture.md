---
title: "Architecture Documentation"
version: 15
generator: "archledger 0.4.1.dev1+g67b8cac44.d19800101"
arc42_template_version: "9.0-EN"
---

# Architecture Documentation

Generated from archledger records. Do not edit this generated file directly.

# Introduction and Goals

## Current canonical storage boundary

The current canonical design uses the schema-3 Ledgercore project at `.ledger/ledger.toml` with Taskledger configuration at `.ledger/taskledger/config.toml`. Taskledger mounts are separated into authoritative durable `data`, checkout-local `runtime`, diagnostic `logs`, and rebuildable cache `indexes`. Canonical initialization never creates `.taskledger/` or root `taskledger.toml`; those names are legacy migration inputs only.

Taskledger operational state is resolved outside the application source repository by default. `.ledger/ledger.local.toml` is a machine-local override and `.taskledger/` is ignored as legacy residue. The legacy `.taskledger` layout described in older sections remains compatibility and migration material, not the canonical storage design.

Taskledger is a task-first durable state layer for staged coding work. It provides a Python CLI and library that manages the full lifecycle of coding tasks: creation, planning, user approval, implementation, validation, and completion.

The system is designed for use by both human developers and automated coding agents. Its primary goals are:

- **Durable task state**: Every task, plan, run, lock, todo, and validation check is persisted as a Markdown record with YAML front matter in the project Ledgercore data mount. State survives process restarts, context switches, and handoffs between actors.
- **Explicit lifecycle gates**: Transitions between stages (draft -> planning -> plan_review -> approved -> implementing -> implemented -> validating -> done) are enforced by policy decisions. User approval is required before implementation begins. Validation checks gate completion.
- **Fresh-context handoffs**: Agents and humans can create, claim, and close handoff records that capture enough context (task state, plan, todos, questions, lock status) for a fresh process to continue work without reading the entire history.
- **Machine-readable output**: Every CLI command supports `--json` for structured output with a stable envelope shape (`ok`, `command`, `result_type`, `result`, `events`, `warnings`) and deterministic exit codes.
- **Opaque cross-ledger references**: Task-ledger task, plan, file, and link references remain opaque strings. Taskledger does not interpret ledgercore global refs, archledger IDs, or other external system identifiers.

The canonical workflow is:

```text
task -> plan -> approval -> implement -> validate -> done
```

This workflow is the product contract, not decoration. Deviations from this flow require explicit user decisions or repair commands.

## Requirements Overview

| Title                                         | Priority | Source | Stakeholders | Quality goals |
| --------------------------------------------- | -------- | ------ | ------------ | ------------- |
| Durable task lifecycle state                  | must     |        |              |               |
| Explicit lifecycle gates with user approval   | must     |        |              |               |
| Fresh-context handoffs for agent continuation | must     |        |              |               |

## Quality Goals

<!-- archledger: no accepted records for this section yet -->

## Stakeholders

| Title            | Contact | Expectations                                                                                                                 |
| ---------------- | ------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Coding agents    |         | deterministic exit codes, stable json envelope, fresh context handoff continuation, task first workflow, human approval gate |
| Human developers |         | human approval workflow, concise human rendering, plan review and acceptance, acceptance criterion waivers, monitor overview |

# Architecture Constraints

Taskledger operates under several fixed constraints that shape its architecture:

- **Python 3.10+ with minimal dependencies**: The runtime depends only on `typer`, `click`, `PyYAML`, `tomli` (Python <3.11), and `ledgercore` for atomic I/O, JSON I/O, YAML I/O, front matter parsing, and cross-ledger ref parsing. No database, no network server, no external service is required.
- **File-system canonical storage**: All durable state lives in the project Ledgercore mounts configured by `.ledger/ledger.toml`, as Markdown files with YAML front matter. This makes state inspectable, diffable, and version-controllable alongside source code.
- **CLI-first with machine-readable JSON output**: The primary interface is the `taskledger` CLI command. Every command supports `--json` for structured output. The JSON envelope shape and exit codes are part of the public contract.
- **Skills outside the package**: Agent skill files (for example `skills/taskledger/SKILL.md`) live outside the Python package and are never packaged as Python package data. The package provides the CLI and library; skill distribution is separate.
- **Project-local configuration**: Each project has its Ledgercore manifest at `.ledger/ledger.toml` and ledger-specific configuration under `.ledger/`. There is no global state or central server.
- **Source-first architecture records**: Arc42 architecture records are stored in `.ledger/archledger/data` and are the source of truth for `docs/architecture.md`. `docs/architecture_taskledger_split.md` is a concise human-maintained summary. Skills stay outside both the Python package and the archledger build output.

- **Python 3.10+ with minimal ledgercore-backed dependencies**
  - Impact: Runtime stays independent of repository verification tools; dev and CI validate contracts without changing runtime dependencies or user-only workflow gates.
  - Notes: Runtime support remains Python 3.10+ with minimal Ledgercore-backed runtime dependencies. ContractLedger is repository-development tooling, supplied through the optional `dev` extra; production Taskledger modules do not import or depend on it. Public behavioral contracts live in Python docstrings and are checked with a package-scoped managed baseline. Intentional contract changes within an approved Taskledger task may synchronize this repository's baseline without a second human approval. CI runs scan, check, and baseline-diff commands without synchronizing. `Effects:` declarations are descriptive metadata, and CrossHair remains optional for pure, trusted targets only. Managed baseline synchronization does not change Taskledger's user-only plan approval gate.
- **File-system canonical storage with sidecar summary index**
  - Impact: State is file-based; query performance depends on index rebuilds.
  - Notes: Canonical task state is stored as Markdown records with YAML front matter in the Ledgercore-resolved Taskledger `data` mount, organized by the Taskledger ledger and task-bundle layout. This keeps state human-readable and diffable without tying the architecture to a checkout-local storage path. Rebuildable task and sidecar indexes live in the resolved cache `indexes` mount and can be reconstructed from canonical records. Query performance therefore depends on file scanning and derived-index rebuilding rather than a database engine.
- **CLI-first with machine-readable JSON output**
  - Impact: JSON envelope shape and exit codes are public API contracts; breaking changes require version bumps.
  - Notes: The CLI is the primary interface. Every command supports `--json` for machine-readable output with a stable envelope shape (`ok`, `command`, `result_type`, `result`, `events`, `warnings`) and deterministic exit codes. This enables agent harnesses and CI pipelines to consume output programmatically without parsing human text.
- **Skills must stay outside the Python package**
  - Impact: Skill distribution is separate from package distribution; skill installation is a distinct step.
  - Notes: Agent skill files (e.g., `skills/taskledger/SKILL.md`) live outside the `taskledger` Python package. They are not packaged as package data, not loaded via `importlib.resources`, and not distributed via PyPI. This separates the concerns of tool functionality (the package) from agent integration instructions (the skill).

# Context and Scope

Taskledger operates within a software development project registered by Ledgercore. The canonical project manifest is `.ledger/ledger.toml`, with Taskledger configuration at `.ledger/taskledger/config.toml`; Ledgercore resolves the Taskledger `data`, `runtime`, `logs`, and `indexes` mounts. These logical mounts, rather than a checkout-local directory boundary, identify Taskledger-owned state. Root `taskledger.toml` and `.taskledger/` are legacy migration inputs only. Taskledger does not depend on external services, databases, or network endpoints. It manages task state and opaque references, and does not provide source search or symbol-analysis operations.

## Business Context

<!-- archledger: no accepted records for this section yet -->

## Technical Context

<!-- archledger: no accepted records for this section yet -->

# Solution Strategy

Taskledger uses a layered architecture with clear dependency direction: upper layers depend on lower layers, never the reverse.

1. **CLI Layer** (`taskledger/cli*.py`) — Typer commands that parse arguments, resolve task references, call service functions, and render output (human text or JSON).
2. **API Layer** (`taskledger/api/*.py`) — Stable public wrappers that mirror the CLI surface for programmatic use.
3. **Services Layer** (`taskledger/services/*.py`) — Orchestration logic: lifecycle flows (planning, implementation, validation), handoff rendering, doctor checks, plan input validation, plan review, snapshot capture, dashboard assembly, and navigation.
4. **Domain Layer** (`taskledger/domain/*.py`) — Pure data models, state enums, normalization, and policy decisions. No I/O, no file system access.
5. **Storage Layer** (`taskledger/storage/*.py`) — File system operations: front matter read/write, atomic writes, lock files, sidecar index rebuilds, migrations. Storage delegates low-level primitives to `ledgercore`.

Key architectural choices:

- **Markdown and YAML front matter as canonical format** — Each record (task, plan, run, lock, handoff, code review, etc.) is stored as a `.md` file with YAML front matter metadata and a Markdown body. This makes state human-readable and Git-friendly.
- **UUID-backed task bundles with numeric aliases** — Canonical task bundles live in UUIDv7-named directories under the Ledgercore data mount. UUIDs anchor storage identity and cross-task relationships; `task-####` remains the user-facing alias derived from the identity inventory.
- **Sidecar indexes as derived caches** — The `task_sidecars.json` summary index lives in the configured rebuildable indexes mount and is rebuilt from canonical Markdown records. Per-task sidecar writes update the index in place.
- **Policy-based gate decisions** — All lifecycle transitions go through functions in `taskledger/domain/policies.py` that return `Decision` objects with `allowed`, `code`, `message`, and `exit_code`. This keeps gate logic testable and separate from I/O.
- **Atomic file writes** — All writes use `atomic_write_text` (write to temp, fsync, `os.replace`) from `ledgercore`.
- **Editable plan input with preflight** — `taskledger plan check` parses editable plan input through `taskledger/services/plan_input.py`, applies worker-pipeline validation, and returns indexed issues before any plan upsert.
- **Implementation workspace snapshots** — `taskledger/services/workspace_snapshot.py` captures Git and content snapshots when an implementation run finishes, and `validate start` blocks when the workspace diverges. `implement snapshot refresh --reason ...` records new snapshots with an audit trail.
- **Opaque cross-ledger references** — Task refs, plan versions, file links, and external handoff targets are stored as opaque strings. Taskledger does not interpret ledgercore global refs, archledger IDs, or other external system identifiers.
- **Read-model reuse** — `view`, `status`, `tree`, and `monitor` consume service-level read models. These presentations are read-only and do not bypass lifecycle services.

## Maintenance

`docs/architecture.md` is generated from Archledger source records. Do not edit it directly.

- **Edit**: `.ledger/archledger/data/profiles/arc42/sections/*.md` for section content and `.ledger/archledger/data/records/**/*.md` for individual records.
- **Regenerate**: Run `archledger build` to regenerate `docs/architecture.md`.
- **Verify**: Run `archledger check` and `pytest -q tests/test_docs_and_skill.py tests/test_service_boundaries.py` after changes.
- **Authoritative source**: The Archledger records under `.ledger/archledger/data` are the single source of truth for architecture documentation. `docs/architecture_taskledger_split.md` is a concise human-maintained summary.

## Strategy Items

## Layered architecture: CLI → Services → Domain → Storage

**Drivers:** decoupled layers, testable services, fast agent integration
**Constraints:** no domain I/O, storage uses ledgercore primitives, bounded CLI filesystem use
**Related ADRs:** adr-0046, adr-0047, adr-0048, adr-0049, adr-0050, adr-0051

## Strategy

The codebase is organized into five layers with target dependency direction: CLI (`taskledger/cli*.py`) -> API (`taskledger/api/`) -> Services (`taskledger/services/`) -> Domain (`taskledger/domain/`) + Storage (`taskledger/storage/`). The Domain layer has no I/O dependencies. Storage owns canonical Taskledger persistence and atomic record I/O, delegating low-level primitives (atomic writes, JSON I/O, YAML I/O, front matter parsing, cross-ledger ref parsing) to `ledgercore`. Other layers may perform bounded filesystem operations for external inputs and outputs such as reports, Git sync, and CLI file arguments. CLI should prefer API wrappers for public workflows, but current sanctioned exceptions are tracked in `tests/test_service_boundaries.py`.

## Trade-offs

- Clear separation of concerns enables focused testing per layer.
- Service modules can grow large since they orchestrate across domain and storage.
- No formal dependency injection; layer boundaries are enforced by convention and the `test_service_boundaries.py` test.

## Markdown/YAML front matter as canonical records

**Drivers:** human readable state, git diffable records, no database dependency
**Constraints:** strict front matter validation, ledgercore front matter parsing, storage layout 6
**Related ADRs:** adr-0046, adr-0050

## Strategy

Each persistent record (task, plan, run, lock, handoff, event, etc.) is stored as a `.md` file with YAML front matter for structured metadata and a Markdown body for free-form content. This format is human-readable, Git-diffable, and editable without taskledger. The front matter serialization is handled by `taskledger/storage/frontmatter.py`.

## Trade-offs

- Slower to parse than JSON or SQLite for large datasets.
- State is transparent and version-controllable — a core design goal.
- Schema evolution requires careful front matter validation (`_require_contract`, `_string_value`, etc.).

## JSON indexes as rebuildable derived caches

**Drivers:** fast list and query operations, canonical records remain source of truth
**Constraints:** summary index rebuildable on miss, reindex after out of band changes
**Related ADRs:** adr-0047

## Strategy

The task sidecar summary index is a derived cache stored in the configured rebuildable indexes mount, not alongside canonical task data. It is keyed by stable UUID identity and rebuilt from canonical Markdown records by `taskledger reindex`; human-readable task aliases remain available in the read models. Per-task sidecar writes update the summary through `update_sidecar_summary` in `taskledger/storage/sidecar_index.py`. `taskledger doctor indexes` checks for staleness.

## Trade-offs

- Avoids the complexity of a query engine on front matter files.
- Indexes can become stale if writes bypass taskledger (for example manual edits). `taskledger doctor` and `reindex` address this.
- The summary index is a JSON document with a schema version and an `object_type` field; it is rebuildable from canonical records.

## Policy-based lifecycle gate decisions

**Drivers:** testable gate logic, user only actions enforced
**Constraints:** PolicyContext is gathered explicitly, no I/O in policy functions
**Related ADRs:** adr-0048

## Strategy

All lifecycle transitions are validated through pure functions in `taskledger/domain/policies.py` that return `Decision` objects (`allowed`, `code`, `message`, `exit_code`). Policies have no I/O — they receive `PolicyContext` (task, lock, run) and return a decision. This makes gate logic fully testable without file system setup.

## Trade-offs

- Policy functions must receive all context explicitly (no lazy loading from storage).
- Very testable: `test_domain_policies.py` and `test_lifecycle_policies.py` cover the full decision surface.
- Services must gather the right context before calling policies.

## Atomic file writes for durability

**Drivers:** durability of canonical records, no partial writes
**Constraints:** ledgercore atomic primitives, fsync overhead, TASKLEDGER_TEST_FAST_IO escape hatch
**Related ADRs:** adr-0046

## Strategy

All file writes go through the `ledgercore` atomic primitives used by `taskledger/storage/atomic.py`: write to a temp file in the target directory, flush plus fsync, then `os.replace` for atomic rename. Directory fsync follows. Lock creation uses `atomic_create_text` with `O_CREAT | O_EXCL` for exclusive creation. These patterns prevent partial or corrupt writes on crash.

## Trade-offs

- Slightly slower than direct writes due to temp file plus fsync overhead.
- Can be disabled for testing via the `TASKLEDGER_TEST_FAST_IO` environment variable.
- Guarantees that readers always see complete, valid files.

# Building Block View

The top-level building block is the **taskledger system**, decomposed into five black-box components:

1. **CLI Layer** — Handles command parsing, task reference resolution, and output rendering. Command families cover the canonical lifecycle plus `review`, `config`, task archive operations, transfer and sync, diagnostics, the `monitor` observer, and the `pipeline` overlay.
2. **API Layer** — Provides stable Python function wrappers around service operations.
3. **Services Layer** — Orchestrates lifecycle flows, plan input validation, plan review, handoffs, snapshot capture, navigation, doctor checks, worker pipelines, archival, code-review evidence, event logging, exports, dashboard assembly, and ready-work inspection.
4. **Domain Layer** — Defines models, state machines, and policy decisions.
5. **Storage Layer** — Manages file system persistence and layout. Low-level primitives (atomic writes, JSON, YAML, front matter, refs) are delegated to `ledgercore`.

Data flows strictly downward: CLI -> Services -> Domain + Storage. The API layer calls Services directly. The Domain layer has no dependencies on Storage or Services.

Each task is stored as a **task bundle directory** at `<data-root>/ledgers/<ledger_ref>/tasks/<uuidv7>/`, containing `task.md` and its sidecar collections. The UUIDv7 is the stable storage identity; `task-####` remains the derived user-facing task alias. Mutations append immutable `TaskEvent` records to the ledger-level `events/` directory. Action and event logging is enabled by default; set the project event-logging configuration to disable new event records. Existing records remain readable regardless. Task and sidecar indexes are derived caches in the configured rebuildable indexes mount.

## Whitebox taskledger system

## Motivation

Taskledger decomposes into core layers with downward dependency flow. This isolates persistence, business rules, orchestration, and public interfaces. Low-level persistence primitives are delegated to `ledgercore`, but the layer boundary above it stays in `taskledger/storage/`.

## Contained building blocks

1. **CLI Layer** (`block-0030`) — Typer commands, argument parsing, output rendering
2. **API Layer** (`block-0031`) — Stable Python function wrappers
3. **Services Layer** (`block-0032`) — Lifecycle orchestration, handoffs, plan input, plan review, snapshots, inspection
4. **Domain Layer** (`block-0033`) — Models, state machines, policies (no I/O)
5. **Storage Layer** (`block-0034`) — File system persistence, atomic writes, sidecar index, layout

## Important interfaces

- CLI -> Services: function calls with `workspace_root` plus task references
- Services -> Domain: policy functions take `PolicyContext`, return `Decision`
- Services -> Storage: record CRUD operations through `task_store.py` functions and the sidecar index
- API -> Services: direct function calls mirroring CLI behavior
- Storage -> ledgercore: atomic I/O, JSON I/O, YAML I/O, front matter parsing, cross-ledger ref parsing

### Level 1

#### CLI Layer

**Parent:** block-0029
**Interfaces:** Typer command groups and stable human/JSON output envelopes
**Location:** taskledger/cli\*.py, taskledger/cli_common.py, taskledger/command_inventory.py

Handles command parsing via Typer, task reference resolution (`--task` option, active task default), and output rendering (human text or JSON envelope via `cli_common.py`). Command families include the canonical lifecycle plus `review`, `config`, task archive operations, transfer and sync, diagnostics, the `monitor` observer, the `pipeline` overlay, and `ref` cross-ledger helpers.

Source refs: `taskledger/cli.py`, `taskledger/cli_common.py`, `taskledger/command_inventory.py`, and the focused `taskledger/cli_*.py` registration modules.

#### API Layer

**Parent:** block-0029
**Interfaces:** Explicit Python function wrappers returning structured values
**Location:** taskledger/api/

Stable Python function wrappers under `taskledger/api/` expose the explicitly supported public API for programmatic task management. API modules provide task, planning, question, run, review, lock, handoff, introduction, release-boundary, storage, configuration, sync, repair, and maintenance operations. Their functions accept workspace paths and return structured Python values corresponding to the public API contracts. The API layer calls Services directly; removed source-intelligence operations are not part of the current API.

#### Services Layer

**Parent:** block-0029
**Interfaces:** Typed lifecycle, coordination, recovery, and read-model functions
**Location:** taskledger/services/

The service layer coordinates domain policies and canonical records through focused lifecycle, recovery, read-model, and diagnostic owners. Planning uses `planning_flow.py` with dedicated plan input, review, lint, and materialization modules; implementation and validation use `implementation_flow.py`, `validation_flow.py`, and `workspace_snapshot.py`. Task lifecycle operations are split across `task_lifecycle.py`, `task_collections.py`, `task_queries.py`, `task_views.py`, and `run_store.py`; the former `services/tasks.py` facade has been removed. Handoffs, navigation, task capability checks, report rendering, worker-pipeline overlays, event logging, archive/export, and dashboards have dedicated service modules. `doctor.py` is a thin facade over focused `doctor_checks/` modules. `taskledger.api.*` defines the supported Python API boundary, while CLI modules register command groups and translate arguments into API or service calls.

#### Domain Layer

**Parent:** block-0029
**Interfaces:** Domain records, state transitions, and permission-policy decisions
**Location:** taskledger/domain/

Data models, state enums, normalization, and policy decisions without storage I/O. Besides lifecycle and sidecar records, the domain defines append-only code-review records. State transitions remain in `states.py`; policy decisions in `policies.py` return structured `Decision` objects. The canonical storage layout version is `TASKLEDGER_STORAGE_LAYOUT_VERSION` in `taskledger/domain/states.py`.

#### Storage Layer

**Parent:** block-0029
**Interfaces:** Canonical record persistence and Ledgercore-backed storage operations
**Location:** taskledger/storage/, taskledger/ledgercore_adapter/

File system persistence for canonical records. Each task lives in the current Ledgercore data mount at `ledgers/<ledger_ref>/tasks/<uuidv7>/`, with `task.md` and independently addressable sidecars including plans, runs, locks, todos, questions, changes, checks, handoffs, links, and code reviews. UUIDv7 is the stable storage identity; `task-####` is a derived user-facing alias resolved through the identity inventory. Layout-5 numeric bundles migrate deterministically to layout 6 before mutation; read-only access does not migrate. Ledger-level collections hold events, introductions, releases, and other shared records. Task and sidecar indexes are derived caches in the configured rebuildable indexes mount. Atomic write primitives, YAML I/O, front matter parsing, and ref parsing are delegated to `ledgercore`. Project configuration edits use structured TOML handling rather than ad hoc text replacement.

# Runtime View

The runtime view traces the main operational scenarios through the system:

1. **Task lifecycle** — A task is created in `draft`, moves to `planning` (lock acquired, run started), then `plan_review` after a plan is proposed. The user approves -> `approved`. Implementation starts -> `implementing`, finishes -> `implemented`. Validation starts -> `validating`, passes -> `done`.
2. **Plan input flow** — `taskledger plan start` opens planning. `plan guidance` reports the active project planning profile. `plan template` writes a fresh plan skeleton; `plan check --file plan.md` runs the preflight parser in `taskledger/services/plan_input.py` without mutating state. `plan upsert --file plan.md` (or `--from-answers`) persists the plan; `plan lint --version N` surfaces blocking issues; `plan review --version N` produces the approval brief; `plan accept --version N --note ...` records the user-only decision.
3. **Implementation workspace snapshot** — `implement finish` captures a Git and content snapshot in `taskledger/services/workspace_snapshot.py`. `validate start` blocks when the current workspace diverges from the implementation snapshot. `implement snapshot refresh --reason ...` records a new snapshot with an audit trail and is the normal recovery path when validation is blocked by snapshot mismatch.
4. **Lock lifecycle** — Starting a stage (planning, implementation, validation) acquires a lock and creates a run. Locks have lease timers and heartbeats. Stale locks require explicit break flow with audit trail.
5. **Handoff flow** — A worker creates a handoff with generated context (task state, plan, todos, questions, lock info). Another worker claims it, optionally transferring the lock. The handoff is closed when the receiving worker completes.
6. **Doctor checks** — Inspects lock/run consistency, front matter integrity, index staleness, and storage layout version. Reports diagnostics with severity, code, and repair hints.
7. **Validation evidence flow** — Acceptance criteria from the accepted plan are checked during the validation stage. Evidence is recorded per criterion with pass/fail/warn status. Latest-check-wins semantics apply; mandatory criteria gate completion.
8. **Code-review evidence** — A reviewer records append-only review evidence against an implementation run, handoff, worker step, working tree, or commit. This is evidence attached to the task, not a new lifecycle stage.

## Task lifecycle: create through done

**Trigger**: User or agent runs `taskledger task create`.

**Flow**:

1. `task create` → TaskRecord persisted in `draft` stage with `task.created` event
2. `plan start` → Lock acquired, planning run started, stage → `planning`
3. `plan propose` → PlanRecord persisted, todos materialized, stage → `plan_review`
4. `plan accept` (user-only) → Stage → `approved`, lock released, run finished
5. `implement start` → Lock acquired, implementation run started, stage → `implementing`
6. `implement log` / `implement finish` → Changes logged, todos completed, stage → `implemented`
7. `validate start` → Lock acquired, validation run started, stage → `validating`
8. `validate check` / `validate finish` → Criteria checked, stage → `done` (or `failed_validation`)

**Result**: Task reaches `done` with all todos complete and all mandatory criteria passed. Events trail the full history.

**Key policy checks**: `plan_propose_decision`, `plan_approve_decision`, implementation requires accepted plan, validation requires finished implementation run.

## Lock acquisition, heartbeat, and release

**Key source**: `taskledger/services/run_store.py` (`_start_run`), `taskledger/storage/locks.py`, `taskledger/domain/lock.py`.

## Handoff creation and claiming

**Trigger**: Worker runs `taskledger handoff create`.

**Flow**:

1. Generate context body: task state, accepted plan, todos, questions, lock/run status, implementation summary, validation status
2. Create `TaskHandoffRecord` with mode (planning/implementation/validation/review/full), lock policy (none/retain/release/transfer), intended actor and harness
3. Persist handoff record, append `handoff.created` event
4. Another worker runs `handoff claim` → status → `claimed`, optional lock transfer
5. Worker completes work, runs `handoff close` → status → `closed`

**Key source**: `taskledger/services/handoff.py` (context generation), `taskledger/services/handoff_lifecycle.py` (claim/close/transfer), `taskledger/services/worker_context.py` (context assembly).

## Editable plan input preflight

**Trigger**: An agent or user edits a plan file and runs `taskledger plan check` and `taskledger plan upsert`.

**Flow**:

1. `plan check --file plan.md` runs the pure preflight parser in `taskledger/services/plan_input.py`, returning indexed issues and parsed counts without mutating state.
2. For canonical projects, worker-pipeline settings are read from `.ledger/taskledger/config.toml` and validate `worker_step` todo tags when configured. Legacy root configuration is read only through explicit migration compatibility.
3. `plan upsert --file plan.md` (or `--from-answers`) runs the same parser, persists the plan as a `PlanRecord`, and materializes todos.
4. `plan lint --version N` checks plan structure; `plan review --version N` renders the approval brief.

**Result**: A valid plan is persisted without parse errors or stale answers, ready for explicit user approval.

## Doctor integrity check

Doctor checks that each change record references an implementation run belonging to the same task. Missing runs and non-implementation runs are reported with repair hints. A Git-backed change scan is implementation evidence; it does not repair earlier run attribution.

`taskledger repair change-runs` previews records without implementation provenance and returns a fingerprinted plan ID. Applying the reviewed plan requires `--apply`, `--plan-id`, and `--reason`, plus an idle task with no lock or running run and task event logging enabled. If the plan has drifted, apply is refused. The repair preserves the original record bytes in a `repair.change_run_reconciliation` audit event before removing the change sidecars and their task references and rebuilding indexes. It does not infer a replacement run. Legacy planning command records also have a targeted `taskledger repair planning-command-changes` flow.

**Key source**: `taskledger/services/doctor.py`, `taskledger/services/doctor_checks/task_checks.py`, and `taskledger/services/task_repair.py`.

## Branch-scoped ledger selection and fork

This scenario describes legacy branch-scoped ledgers only. It applies to projects without canonical Ledgercore registration and is migration-era behavior, not the current storage model.

**Trigger**: A developer in a legacy project runs `taskledger ledger fork REF` while preparing branch-local task state.

**Flow**:

1. The legacy command records the selected ledger in root `taskledger.toml` and creates branch-scoped state under `.taskledger/ledgers/<ledger_ref>/`.
2. Default legacy commands read and write only the selected branch ledger.
3. Duplicate logical task IDs can exist in separate legacy ledgers.
4. `taskledger ledger adopt` copies a selected task into the current legacy ledger when needed.

**Result**: This legacy layout is an explicit migration input. Canonical projects instead use `.ledger/ledger.toml`, `.ledger/taskledger/config.toml`, and Ledgercore-resolved mounts; they do not create or use the legacy paths.

## Implementation workspace snapshot lifecycle

1. `implement start` checks the accepted plan and dependencies, starts the implementation run, and acquires the stage lock. It does not establish the validation baseline.
2. `implement finish` requires the running implementation and completed mandatory todos. It captures the current Git and worktree content, saves the snapshot manifest, and checks that the baseline is stable before marking the run finished and releasing the lock.
3. `validate start` compares the current workspace against the finished implementation baseline. Content drift blocks validation; staging-only changes do not.
4. To accept an intentional baseline change, use `implement snapshot refresh --reason "..."` or `validate start --refresh-implementation-snapshot --reason "..."`. Refresh records an `implementation.snapshot.refreshed` event.

**Key source**: `taskledger/services/implementation_flow.py`, `taskledger/services/workspace_snapshot.py`, and `taskledger/services/validation_flow.py`.

## Git sync workflow for shared state

**Trigger**: A developer configures Git synchronization for a shared Taskledger state store.

**Flow**:

1. `taskledger sync git init` configures a Git-backed repository for the Ledgercore-resolved Taskledger `data` mount, with an optional explicit repository and project path.
2. `sync git status` and `sync git paths` inspect the resolved data location and repository state.
3. `sync git pull` and `sync git push` exchange the durable data mount through user-controlled Git operations.
4. `runtime`, `logs`, and cache `indexes` are not part of the canonical durable-data sync; indexes are rebuildable from data.

**Result**: Shared task data follows the canonical Ledgercore mount layout. The physical path is resolved by Ledgercore, not by root `taskledger.toml` or a `.taskledger/` directory. Users control Git network operations; Taskledger does not automate push or pull.

## Migration, reindex, and doctor interaction

Use `taskledger migrate inspect` to identify layout changes and blockers before applying a migration. Migration and recovery are explicit operations, not side effects of normal task reads. For interrupted Ledgercore migrations, use the journal status and recovery flow. Without a Ledgercore journal, `taskledger migrate recover` inspects the active ledger for a task-directory recovery plan; apply, resume, and rollback are explicit actions.

Mixed-layout recovery may need a reviewed event-to-source-generation map and an explicit choice to clear or rebind an ambiguous active-task pointer. These inputs are not inferred from task slugs. Keep recovery separate from reindexing: indexes can be rebuilt from canonical records but cannot resolve ambiguous historical ownership. Run doctor again after recovery to verify the resulting state.

**Key source**: `taskledger/cli_migrate.py`, `taskledger/storage/task_directory_migration.py`, `taskledger/storage/mixed_layout_recovery.py`, and `taskledger/storage/event_map.py`.

## Worker pipeline guided handoff

**Trigger**: Agent runs `taskledger next-action` and receives `worker_pipeline.next_step` in the response.

**Flow**:

1. `next-action` → Returns `worker_pipeline.next_step` with `step_id`, `context_command`, and `handoff_command` hints
2. `pipeline show` → Displays the configured worker pipeline steps and their mapping to lifecycle stages
3. `context --worker spec-reviewer` → Renders a worker-specific context for the spec reviewer step
4. `handoff create --worker code-reviewer` → Creates a handoff with mode and context derived from the worker step configuration
5. Plan todos may be tagged with `worker_step` to associate implementation steps with specific pipeline workers
6. `plan template --with-worker-pipeline` → Generates plan template with worker-tagged todo sections

**Result**: Worker pipeline provides an advisory overlay that guides fresh-context handoffs through sequential worker steps (spec-reviewer, implementer, code-reviewer). It does not add new lifecycle gates — the task lifecycle remains the authoritative workflow.

**Key source**: `taskledger/services/worker_pipeline.py`, `taskledger/cli_pipeline.py`, `taskledger/services/handoff.py`.

# Deployment View

Taskledger is a single-node, file-system-based tool. Deployment consists of:

- **Installation**: `pip install taskledger` (PyPI) or local `pip install -e .`
- **Project initialization**: `taskledger init` registers or initializes the Ledgercore project at `.ledger/ledger.toml` and the Taskledger configuration at `.ledger/taskledger/config.toml`; canonical initialization does not create root `taskledger.toml` or `.taskledger/`
- **Runtime**: The CLI runs as a Python process and reads or writes through Ledgercore-resolved Taskledger mounts. There is no daemon or server.
- **CI integration**: Taskledger commands can be run in CI pipelines for status checks, validation, snapshot and export operations, and trace bundles
- **Agent integration**: Agent harnesses invoke Taskledger CLI commands as subprocess calls

## Local development deployment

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

# Cross-cutting Concepts

Cross-cutting concerns that span multiple layers:

- **Actor metadata**: Every mutation carries an `ActorRef` (type: agent/user/system, name, role, session, harness). Decisions distinguish user-only actions (approval, waiver) from agent actions.
- **JSON output envelope**: All CLI commands emit a consistent JSON envelope with `ok`, `command`, `result_type`, `result`, `events`, and `warnings` fields when `--json` is passed. Error envelopes add `code`, `message`, `details`, and `remediation`.
- **YAML front matter serialization**: All canonical records use YAML front matter (`---` delimited) for metadata and Markdown for body. Serialization and deserialization live in `taskledger/storage/frontmatter.py`, backed by `ledgercore`.
- **Atomic file writes**: All file writes go through `ledgercore` atomic primitives (temp file, flush, fsync, `os.replace`, directory fsync) to prevent corruption.
- **Action and event logging (default-on)**: Mutations append immutable `TaskEvent` records to the ledger-level `events/` collection in the Ledgercore-resolved Taskledger `data` mount. Action and event logging is enabled by default; set `[event_logging] enabled = false` in `.ledger/taskledger/config.toml` to disable new records for a canonical project. Existing records remain readable. Source: `taskledger/storage/events.py`, `taskledger/services/task_events.py`, `taskledger/domain/event.py`.
- **Exit code taxonomy**: Errors map to stable exit codes (0=success, 1=generic, 2=bad input, 3=workflow rejection, 4=lock conflict, 5=missing, 6=storage, 7=validation failed).
- **Opaque cross-ledger references**: Task refs, plan versions, file links, and handoff targets remain opaque strings. Taskledger does not interpret ledgercore global refs, Archledger IDs, SpecWeave feature paths, or other external system identifiers.
- **Read-model reuse**: `view`, `status`, `tree`, and `monitor` commands consume service-level read models. These presentations are read-only and do not bypass lifecycle services.
- **Editable plan input**: `taskledger plan check` is a pure preflight parser in `taskledger/services/plan_input.py`. It rejects malformed YAML, normalizes the `description` alias to `text`, and surfaces indexed issues before any plan upsert. `plan lint` runs additional structural checks; `plan review` renders the approval brief.

## Actor metadata and role semantics

Every mutation carries an `ActorRef` (type: agent/user/system, name, role, session ID, harness ID) and optionally a `HarnessRef` (harness identity, kind, capabilities). The system distinguishes user-only actions (plan approval, criterion waivers, dependency waivers) from agent actions. Actor metadata is persisted in locks, runs, events, and handoff records for audit trails. Source: `taskledger/domain/actor.py` (`ActorRef`, `HarnessRef`), `taskledger/domain/states.py` (`ActorType`, `ActorRole`, `HarnessKind`).

## JSON output envelope contract

When `--json` is passed, every CLI command emits a JSON envelope: `{"ok": bool, "command": str, "result_type": str, "result": ..., "events": [...], "warnings": [...]}`. On error, the envelope includes an `error` object with `code`, `message`, `details`, and `remediation` fields. This shape is a public API contract tested by `tests/test_json_contracts.py`. Exit codes map deterministically to error categories and are part of the public contract.

## YAML front matter serialization

All canonical records are `.md` files with YAML front matter (`---` delimited) containing structured metadata and a Markdown body. Read and write are handled by `read_markdown_front_matter` and `write_markdown_front_matter` in `taskledger/storage/frontmatter.py`, backed by `ledgercore.frontmatter`. Models implement `to_dict()` and `from_dict()` for serialization. Schema version and object type fields enforce contract integrity on read.

## Atomic file writes

All file writes go through `atomic_write_text` (temp file, flush, fsync, `os.replace`, directory fsync) or `atomic_create_text` (`O_CREAT | O_EXCL` for lock files). These primitives come from `ledgercore.atomic` and are re-exported by `taskledger/storage/atomic.py`. This prevents partial writes on crash. Test environments can disable fsync via `TASKLEDGER_TEST_FAST_IO=1` for speed.

## Append-only event log

Mutations append immutable `TaskEvent` records to the ledger-level `events/` collection in the Ledgercore-resolved Taskledger `data` mount. Event logging is enabled by default; set `[event_logging] enabled = false` in `.ledger/taskledger/config.toml` to disable new records for a canonical project. Legacy root configuration is migration input only. Existing records remain readable regardless of the setting. Events are never modified or deleted. Each event has a deterministic ID, name (for example, `task.created`, `plan.approved`, `lock.acquired`, `validation.check.logged`, `code_review.recorded`, and `implementation.snapshot.refreshed`), timestamp, and actor metadata. Events support audit trails, monitor activity, handoff context, and `task transcript` output. Duplicate event detection prevents re-appending on retry. Source: `taskledger/storage/events.py`, `taskledger/services/task_events.py`, `taskledger/services/agent_logging.py`, `taskledger/services/agent_transcripts.py`, `taskledger/domain/event.py`.

## Exit code taxonomy

Stable exit codes for CLI and error classification: 0 (success), 1 (generic failure), 2 (bad input), 3 (workflow rejection - invalid transition, approval required, dependency blocked), 4 (lock conflict - stale lock requires break), 5 (not found or no active task), 6 (storage error or data integrity), 7 (validation failed). Defined in `taskledger/domain/states.py` and `taskledger/errors.py`. Agents and CI pipelines rely on specific codes for automation.

## Editable plan input preflight

Editable plan input is a preflight parser in `taskledger/services/plan_input.py`. It accepts YAML front matter with `goal`, `files`, `test_commands`, `expected_outputs`, `acceptance_criteria`, and `todos`, plus optional `generation_reason` and waiver reason fields. Criterion `description` is normalized to `text` as a compatibility alias. For canonical projects, worker-pipeline configuration in `.ledger/taskledger/config.toml` validates `worker_step` todo tags. `taskledger plan check --file plan.md` returns a `plan_input_check` payload with `passed`, `summary`, indexed `issues`, and parsed counts. `plan upsert` consumes the same parser; `plan lint` runs additional structural checks; `plan review` renders the approval brief.

## Implementation workspace snapshot

The finished implementation run owns the validation baseline. `taskledger implement finish` stores Git and content fingerprints and a reference to the `worktree-content:v1` manifest. The manifest tracks per-path status, kind, size, and content hash. Snapshot capture excludes the legacy `.taskledger/` root and Ledgercore-resolved Taskledger data, runtime, logs, and indexes inside the worktree, so writing ledger state does not invalidate the baseline.

Implementation command records capture their own workspace fingerprint. That fingerprint is evidence of what the command ran against, not a substitute for the finish baseline. Validation checks the finish baseline before it starts. An explicit snapshot refresh with a reason records old and new snapshot details and appends an audit event.

## Durable code-review evidence

Code review is durable evidence attached to a task. A record captures result, summary/body, reviewer and harness, implementation run, worker step, handoff, and optional Git working-tree or commit metadata. Review records are append-only and may be recorded after a task reaches `done`. They do not create a lifecycle stage, reopen completed work, replace acceptance criteria, or weaken validation completion rules. Source: `taskledger/domain/review.py`, `taskledger/services/code_review.py`. Test coverage: `tests/test_code_reviews.py`.

# Architecture Decisions

Key architecture decisions documented as ADR records:

- **ADR-1**: Markdown and YAML front matter as canonical format (not JSON, not SQLite)
- **ADR-2**: Sidecar summary index as derived rebuildable cache (not authoritative)
- **ADR-3**: Explicit lifecycle gates with policy decisions (not free-form state)
- **ADR-4**: Typer CLI framework (not argparse, not Click directly)
- **ADR-5**: Task bundle directory layout (not single-file index)
- **ADR-6**: External skill packaging (skills outside the Python package)

## Markdown/YAML front matter as canonical format

**Document version:** 15

## Context

Need a storage format for task state that is durable, human-readable, and version-controllable. Agents and humans need to inspect state without running taskledger.

## Decision

Store all records as Markdown files with YAML front matter (`---` delimited). Metadata (ID, type, status, dates) goes in YAML; free-form content goes in Markdown body.

## Consequences

- Positive: State is Git-diffable, human-readable, and editable in any text editor.
- Positive: No database dependency.
- Negative: Parsing is slower than binary formats for large datasets.
- Negative: Schema evolution requires careful validation on read.

## Alternatives considered

- SQLite: Faster queries but opaque binary format, harder to version-control and inspect.
- Pure JSON: Easier parsing but not human-friendly for long-form content (plan bodies, handoff contexts).
- Single JSON index file: Rejected due to merge conflicts and scalability concerns.

## Sidecar summary index as derived rebuildable cache

**Document version:** 15

## Context

Listing tasks, locks, and dependencies requires scanning many front matter files. A rebuildable index can speed queries without adding a database.

## Decision

Maintain JSON index files in the Ledgercore-resolved Taskledger `indexes` mount as derived caches. They are rebuilt from canonical records by `taskledger reindex` and checked by `doctor indexes`. They are never the source of truth. The physical cache path is resolved by Ledgercore.

## Consequences

- Positive: Fast list/query operations without parsing all front matter files.
- Positive: Indexes can always be rebuilt from canonical source.
- Negative: Indexes can become stale after manual edits or crashes.
- Negative: `reindex` must be run after out-of-band changes.

## Alternatives considered

- No indexes (always scan files): Simpler but too slow for large projects.
- SQLite index: More robust but adds complexity and dependency.
- In-memory cache: Lost on process restart, not durable.

## Explicit lifecycle gates with policy decisions

**Document version:** 15

## Context

Without lifecycle gates, agents could skip review and implement without approval. Need enforceable transitions between task stages.

## Decision

Implement lifecycle gates as pure policy functions in `taskledger/domain/policies.py`. Each gate function takes a `PolicyContext` (task, lock, run) and returns a `Decision` (allowed, code, message, exit_code). The state machine in `states.py` defines `ALLOWED_STAGE_TRANSITIONS`. Services call policies before mutating state.

## Consequences

- Positive: Gate logic is fully testable without I/O setup.
- Positive: User-only actions (approval, waivers) are enforced at the policy level.
- Negative: Services must gather full context before calling policies.

## Alternatives considered

- Free-form state changes: Rejected — agents could bypass review.
- Database triggers: Rejected — adds database dependency and complexity.
- CLI-only validation: Rejected — API and programmatic users would bypass gates.

## Typer CLI framework

**Document version:** 15

## Context

Need a CLI framework that supports subcommand groups, type-annotated parameters, and integrates with Click ecosystem extensions.

## Decision

Use Typer (built on Click) for the CLI. Typer provides type-annotated parameters, subcommand groups, and automatic help generation. The root app in `cli.py` registers nested Typer apps for each command family: `task`, `plan`, `question`, `implement`, `validate`, `todo`, `intro`, `file`, `link`, `require`, `lock`, `handoff`, `release`, `storage`, `sync`, `doctor`, `repair`, `migrate`, `actor`, `harness`, `ledger`, `pipeline`, `review`, `config`, and `ref`.

## Consequences

- Positive: Clean type-annotated parameter definitions with `Annotated` types.
- Positive: Click ecosystem compatibility (middleware, testing).
- Negative: Typer and Click are both runtime dependencies.

## Alternatives considered

- Pure Click: More verbose parameter definitions, no type annotation inference.
- Argparse: Standard library but lacks subcommand ergonomics and type inference.
- Docopt: Declarative but harder to compose nested subcommands.

## Task bundle directory layout

**Document version:** 15

## Context

Tasks need individually addressable Markdown records and sidecar collections for plans, runs, locks, todos, questions, changes, checks, handoffs, links, reviews, artifacts, and audit data. Task directories are canonical storage keys, while task references and relationships must survive branches, imports, and changing display numbers.

## Decision

Use a UUIDv7 directory for each task bundle under the current Ledgercore data mount: `<data-root>/ledgers/<ledger_ref>/tasks/<uuidv7>/`. Each bundle contains `task.md` and its task-local sidecar collections. UUID is the immutable storage identity and the authoritative cross-task reference.

Keep `task-####` as the user-facing CLI reference and display alias. Derive aliases from UUID order across live identities, tombstones, and reserved or incomplete allocations; aliases can change after a merge or import. Tombstones remain in the inventory so deleting or quarantining a task does not collapse later aliases. JSON task, dependency, sidecar, and lock indexes are derived caches and can be rebuilt from canonical records.

Storage layout 6 migrates layout-5 numeric task bundles to deterministic UUIDv7 directories before the first mutation. Read-only commands do not migrate. Migration preserves legacy ordering and reservations, is recoverable, and blocks mixed layouts or unresolved repository conflicts rather than guessing.

## Consequences

- Positive: Independent branch task creation uses distinct filesystem paths and avoids numeric-directory merge conflicts.
- Positive: Task relationships retain stable UUID identity while commands continue accepting numeric aliases.
- Positive: Sidecar records remain independently addressable and indexes remain rebuildable.
- Negative: Numeric display aliases are derived and can change after merge or import.
- Negative: Layout migration requires preflight and recovery handling.

## Alternatives considered

- Keep numeric task directory names: Independent branches can create colliding paths.
- Use UUIDs as the user-facing CLI IDs: Stable, but unnecessarily discards the established short numeric task-reference UX.
- Store all task state in one JSON index or a database: Harder to inspect, version-control, and merge.

## External skill packaging

**Document version:** 15

## Context

Agent skill files (SKILL.md) provide integration instructions for coding agents. Need to decide where they live relative to the Python package.

## Decision

Skills live under `skills/taskledger/` in the repository, outside the `taskledger` Python package. They are not packaged as Python package data, not loaded via `importlib.resources`, and not distributed via PyPI as part of the package.

## Consequences

- Positive: Clean separation between tool functionality and agent integration instructions.
- Positive: Skills can be versioned independently and distributed through different channels.
- Negative: Skill installation is a separate step from package installation.

## Alternatives considered

- Package skills as package data: Coupling skill version to package version, harder to update independently.
- Load skills via importlib.resources: Adds packaging complexity and coupling.

# Quality Requirements

Quality requirements that gate architectural decisions:

- **Data integrity**: Atomic writes and strict front matter validation prevent corrupt state. Partial writes are impossible due to `os.replace` semantics.
- **CLI exit code contract**: Exit codes are stable and tested. Agents and CI pipelines rely on specific codes for automation.
- **JSON envelope stability**: The JSON output shape (`ok`, `command`, `result_type`, `result`) is a public API contract. Breaking changes require explicit versioning.
- **Lifecycle gate correctness**: Every stage transition is validated by policy functions with full test coverage of error paths.
- **Export/import round-trip**: Archives preserve all state. Import into a fresh workspace reproduces the original taskledger state exactly.
- **Editable plan input preflight**: `taskledger plan check` returns a structured payload with `passed`, `summary`, indexed `issues`, and parsed counts. Lint and review are gate layers; preflight catches them earlier.
- **Implementation snapshot fidelity**: `validate start` blocks when the current workspace diverges from the implementation snapshot. `implement snapshot refresh --reason ...` is the only sanctioned recovery path and records an audit trail.

## Quality Requirements Overview

| Title                                                     | Category    | Measure | Scenarios |
| --------------------------------------------------------- | ----------- | ------- | --------- |
| Data integrity: atomic writes and front matter validation | reliability |         |           |
| CLI exit code contract stability                          | reliability |         |           |
| JSON envelope output stability                            | reliability |         |           |
| Lifecycle gate correctness                                | reliability |         |           |
| Export/import round-trip fidelity                         | reliability |         |           |

## Quality Scenarios

<!-- archledger: no accepted records for this section yet -->

# Risks and Technical Debt

Known risks and areas of technical debt:

- **Storage scaling with many tasks**: Each task is a directory with multiple sidecar files. Very large projects (hundreds of tasks) may see slowdowns in list and query operations because the `task_sidecars.json` summary index is rebuilt from file scans on miss and updated on writes. The per-task sidecar index keeps the common read path fast but does not eliminate directory overhead.
- **Migration surface between storage versions**: The storage layout is currently v3 (`TASKLEDGER_STORAGE_LAYOUT_VERSION` in `taskledger/domain/states.py`). Migration code in `taskledger/storage/migrations.py` adds complexity. Future format changes must maintain backward compatibility or ship migration steps.
- **Service boundary erosion**: Some service modules (notably `tasks.py` and a few focused modules) have grown large. The service layer has no formal interface contracts; boundaries are enforced by convention and the `tests/test_service_boundaries.py` whitelist in `docs/service_boundary_whitelist.md`.
- **Implementation snapshot drift**: Workspace snapshots are a strong invariant but require explicit refresh after environment changes. `taskledger next-action` and `validate start` surface mismatch diagnostics; the recovery path is `implement snapshot refresh --reason ...`.
- **Editable plan input compatibility**: `description` is accepted as an alias for `text` on acceptance criteria; strict mode promotes unknown-field findings to errors to prevent silent structured-data loss.
- **Growing dependency surface**: The runtime dependency set is small (`typer`, `click`, `PyYAML`, `tomli`, `ledgercore`) but new dependencies must be justified by core features rather than optional presentations.

## Risk Overview

| Title                                      | Severity | Probability | Mitigation                                                                                        | Notes                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ------------------------------------------ | -------- | ----------- | ------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Storage scaling with many tasks            | medium   | medium      | Run reindex after bulk changes; consider task archival for completed work.                        | Each task is a directory with multiple sidecar files. Projects with hundreds of tasks may see slowdowns in list and query operations due to file system scanning. The `task_sidecars.json` summary index is updated in place by per-task sidecar writes and is rebuilt on miss, which keeps the common read path fast. Mitigation: run `taskledger reindex` after bulk changes; consider task archival for completed work; rely on the sidecar summary index for navigation.                                                                                                                                  |
| Migration surface between storage versions | medium   | medium      | Doctor checks detect version mismatches; migration checks flag incompatible records.              | The current storage layout is v6 (`TASKLEDGER_STORAGE_LAYOUT_VERSION` in `taskledger/domain/states.py`). Layout-5-to-6 migration introduces a UUIDv7 identity inventory, deterministic conversion of numeric task bundles, and derived aliases; incomplete or mixed states must remain recoverable and must not reuse identities. Mitigation: migration performs safety preflight and preserves recovery data, read-only access does not migrate, and doctor checks validate layout and identity consistency. Future format changes must maintain backward compatibility or provide explicit migration steps. |
| Service boundary erosion                   | medium   | medium      | test_service_boundaries.py whitelist tracks allowed cross-module imports and fails on violations. | Service boundaries remain convention-based and are enforced by `tests/test_service_boundaries.py`, with temporary exceptions documented in `docs/service_boundary_whitelist.md`. The former monolithic task service has been removed, and doctor inspection has been split into focused checks. Remaining import and size debt is reported by `scripts/check_architecture.py`; whitelist entries require a specific reason and should be removed when their budget or exception no longer applies.                                                                                                            |
| Growing dependency count                   | medium   | medium      | Small dependency set (typer, PyYAML, tomli); each justified by a core feature.                    | The runtime dependency set is small (`typer`, `click`, `PyYAML`, `tomli` on Python <3.11, and `ledgercore` for atomic I/O, JSON I/O, YAML I/O, front matter parsing, and cross-ledger ref parsing). Each dependency is justified by a core feature. Risk is low as long as new dependencies are not introduced without explicit justification, and as long as `ledgercore` remains the boundary for low-level primitives.                                                                                                                                                                                     |

# Glossary

Domain terms used throughout taskledger. The full glossary lives in the per-term `glossary-NNNN` records under `.ledger/archledger/data/records/glossary/`. Each term is stored as a record with `term`, `definition`, and reference metadata rather than in this section body.

| Term                 | Definition                                                                                                    |
| -------------------- | ------------------------------------------------------------------------------------------------------------- |
| Task                 | The primary unit of work with a managed lifecycle through planning, implementation, and validation stages.    |
| Plan                 | A proposed implementation plan with acceptance criteria that gates implementation start.                      |
| Run                  | A record of an active work session (planning, implementation, or validation) paired with a lock.              |
| Lock                 | A concurrency control mechanism preventing simultaneous actors on the same task stage.                        |
| Handoff              | A context transfer record enabling a different actor to continue work from where the previous actor left off. |
| Todo                 | A concrete implementation step materialized from the accepted plan; gates implementation completion.          |
| Acceptance Criterion | A testable condition that gates task completion during validation.                                            |
| Actor                | The entity performing an action, classified as agent, user, or system.                                        |
| Harness              | The execution environment running taskledger (agent harness, manual terminal, or CI).                         |
| Stage                | A position in the task lifecycle state machine (draft, planning, plan_review, approved, etc.).                |
| Sidecar              | A collection of related records (todos, links, plans, etc.) attached to a task.                               |
| Front Matter         | The YAML metadata block at the top of a canonical record file, delimited by ---.                              |
| Worker Pipeline      | An optional advisory overlay that guides fresh-context handoffs through sequential worker steps.              |
