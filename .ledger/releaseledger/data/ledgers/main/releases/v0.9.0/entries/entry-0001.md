---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 3
entry_id: entry-0001
release_version: v0.9.0
kind: changed
summary: Changed historical migration to a non-mutating Ledgermigrate handoff
status: accepted
audience: null
scopes: []
source_refs:
- git:345bb345df5f8c92abc7c950a469a9aba9003a1c
- git:112f3dd363ea8baed614b2159feaf8d74e8f8322
- git:22e2fb323f987e92d187812f782f0aca1d23e26b
- git:7236ad01d7b13e6024c1a4e825e48fc3cf6d353c
paths:
- taskledger/cli_migrate.py
- taskledger/storage/migrations.py
- taskledger/storage/migration_handoff.py
- taskledger/cli_storage.py
- docs/command_contract.md
- README.md
- docs/usage.md
issues: []
prs: []
sources: []
contributors: []
breaking: true
internal: false
order: 1
---
Taskledger detects historical layouts and reports a stable handoff to Ledgermigrate. Taskledger no longer exposes local historical migration or recovery commands. Run ledgermigrate inspect, plan, and apply, then rerun taskledger doctor.
