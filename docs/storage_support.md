# Storage layout support

Taskledger v0.9 uses a canonical Ledgercore schema-3 manifest and Taskledger storage layout 7. Historical formats are detected, but Taskledger does not perform historical migration or recovery. A rebuildable index is never authoritative.

| Source layout                                                    | Taskledger behavior                                             | Upgrade owner                   |
| ---------------------------------------------------------------- | --------------------------------------------------------------- | ------------------------------- |
| Canonical schema-3 manifest, layout 7                            | Normal reads and writes                                         | Taskledger                      |
| Canonical layout 6, including v0.8.x projects                    | Reports `TASKLEDGER_MIGRATION_REQUIRED`; no historical mutation | Ledgermigrate                   |
| Layout 5, older Ledgercore manifests, or legacy Taskledger roots | Detects and hands off; no local migration commands              | Ledgermigrate                   |
| Mixed or interrupted historical migration                        | Stop and preserve receipts, journals, and backups               | Ledgermigrate recovery workflow |

For an existing project, follow the [v0.9 upgrade guide](upgrading.md). Historical migration requires a reviewed Ledgermigrate plan. Do not copy task directories, create bindings by hand, or run removed `taskledger migrate` commands.

Current-format layout-7 corruption is a Taskledger repair case, not a historical migration. Run `taskledger doctor` and follow its specific repair guidance. The [identity recovery runbook](recovery_identity.md) covers backup-first recovery for identity and allocation corruption. Do not use Ledgermigrate to repair current-format records.

No historical-layout retirement date is set here. Any future retirement requires a product decision, a documented supported path, and tests for the unsupported-layout diagnostic.
