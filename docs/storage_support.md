# Storage layout support

Taskledger creates canonical Ledgercore registrations and layout-6 UUID task
bundles. Older formats are accepted only in the roles listed below. A read or
inspection never migrates storage or treats an index as authoritative.

| Source layout                                                                            | Read                            | Migrate                        | Create             | Retirement         |
| ---------------------------------------------------------------------------------------- | ------------------------------- | ------------------------------ | ------------------ | ------------------ |
| Canonical schema-3 manifest, layout-6 UUID bundles                                       | Normal operations               | Not needed for current layout  | Yes                | Not scheduled      |
| Numeric layout-5 bundles in a canonical project                                          | Read-only access and inspection | Yes, reconcile before mutation | Test fixtures only | No cutoff approved |
| Schema-2 Ledgercore manifest with existing Taskledger registration                       | Migration inspection            | Yes, to schema 3               | Test fixtures only | No cutoff approved |
| Root `taskledger.toml` or `.taskledger.toml`, including external legacy storage pointers | Migration inspection only       | Yes                            | Test fixtures only | No cutoff approved |
| Legacy `.taskledger/` records                                                            | Migration inspection only       | Yes                            | Test fixtures only | No cutoff approved |

Mixed layout and interrupted migration state are recovery cases, not supported
creation formats. Use the [backup-first recovery runbook](recovery_identity.md)
when stored state is ambiguous. Do not copy storage manually to bypass migration.

A future major release may retire a source layout after an explicit product
decision and a documented grace period. Publish the last supported release and
migration path before removal. At that cutoff, remove only the reader, migrator,
recovery branches, and success tests unique to the retired source. Keep a test
that proves the unsupported-layout diagnostic directs operators to the last
supported migration path.
