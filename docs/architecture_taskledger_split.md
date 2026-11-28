# Taskledger architecture

`taskledger` is a task-first CLI and Python package for staged coding work. Its
canonical workflow is:

```text
task -> plan -> approval -> implement -> validate -> done
```

## Owning layers

- `taskledger/domain/` owns lifecycle policies, states, and persisted record
  models.
- `taskledger/storage/` owns canonical task bundles, locks, and derived indexes.
  Project identity and named mounts come from Ledgercore. The historical
  `.taskledger/` layout and root `taskledger.toml` are migration inputs only.
- `taskledger/services/` owns lifecycle orchestration and focused read models.
  Task operations are split across `task_lifecycle.py`, `task_collections.py`,
  `task_queries.py`, `task_views.py`, and `run_store.py`. Doctor inspection is
  split across `doctor_checks/`, with `doctor.py` kept as a thin facade.
  Capability decisions and Markdown report rendering live in
  `task_capabilities.py` and `task_report_rendering.py`.
- `taskledger/api/` defines the supported Python API boundary.
- `taskledger/cli_*.py` registers command groups and translates CLI input to API
  or service calls.

## Storage model

Markdown records are canonical. Task bundles use UUIDv7 directory identity;
indexes are derived caches and may be rebuilt. Ledgercore resolves the durable
`data`, checkout-local `runtime`, diagnostic `logs`, and rebuildable `indexes`
mounts. Local machine overrides live in `.ledger/ledger.local.toml`.

## Lifecycle flow

`plan start` opens planning. `plan guidance`, `plan template`, and `plan check`
help prepare input; `plan upsert` persists the proposal, and `plan accept`
records the user-only approval decision. Implementation and validation use
matching runs and locks, preserve workspace snapshot checks, and require todo
and acceptance-criterion evidence before completion. Code-review records extend
traceability without creating a lifecycle stage.

## Command surface

The registered CLI inventory is authoritative in
`taskledger/command_inventory.py`. Use `docs/command_contract.md` for grammar,
options, migration and journal workflows, and `docs/public_surface.md` for the
supported surface and agent path. Removed beta source-intelligence commands are
not part of the supported CLI.

## Architecture records

Arc42 records live under `.ledger/archledger/data/` and generate
`docs/architecture.md`. This focused architecture note and
`skills/taskledger/SKILL.md` are maintained separately from the Archledger
build output.
