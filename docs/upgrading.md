# Upgrading to Taskledger v0.9.0

## Runtime requirements

Taskledger v0.9 requires Python 3.11 or newer. Compatibility-sensitive runtime floors are `typer>=0.19.2`, `click>=8.2.0`, and `ledgercore>=0.6.2,<0.7.0`. The complete runtime dependency set is declared in `pyproject.toml`.

## Existing canonical projects

Taskledger v0.9 uses a schema-3 Ledgercore manifest and storage layout 7. A valid layout-7 project needs no historical migration. Check its resolved mounts and integrity after upgrading:

```bash
taskledger storage where
taskledger --json doctor
```

Back up both the checkout and its resolved durable data mount before changing software or storage. `storage set` changes mount configuration only; it does not relocate or convert data.

## Historical storage layouts

Taskledger v0.9 detects historical layouts but does not migrate or recover them. If `taskledger doctor` reports `TASKLEDGER_MIGRATION_REQUIRED`, use Ledgermigrate and review every blocker before applying the exact plan:

```bash
ledgermigrate --json inspect --tool taskledger --project .
ledgermigrate --json plan --tool taskledger --project . \
  --output /tmp/taskledger-migration-plan.json
# Review the complete plan and resolve blockers before applying it.
ledgermigrate --json apply --plan /tmp/taskledger-migration-plan.json
ledgermigrate --json verify --tool taskledger --project .
taskledger --json doctor
```

Historical Taskledger `migrate` and migration-recovery commands were removed. Update scripts that called them to use Ledgermigrate. Do not copy task directories, create storage bindings manually, or treat a storage index as authoritative.

## Current-format corruption

A damaged layout-7 project is a current-format repair case, not a historical migration. Run `taskledger doctor` and follow the specific repair guidance it returns. Use Taskledger repair commands only for the diagnosed current-format condition. See the [identity recovery runbook](recovery_identity.md) for identity and allocation corruption. Do not route current-format repair through Ledgermigrate.

## Recovery and rollback limits

Ledgermigrate preserves migration receipts and backups. Keep them until migration verification and Taskledger doctor both pass. If an apply is interrupted or verification fails, inspect the migration journal and use Ledgermigrate's matching recovery workflow. Do not retry blindly, alter receipts, or restore a backup over live data by hand.

Taskledger does not provide a reverse layout-7 migration or an in-place application downgrade path. Restoring a pre-migration backup after layout-7 writes can discard later state. Treat that as a separately reviewed recovery operation, not a routine rollback.
