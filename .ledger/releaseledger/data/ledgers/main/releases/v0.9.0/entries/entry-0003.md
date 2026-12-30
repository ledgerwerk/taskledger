---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 2
entry_id: entry-0003
release_version: v0.9.0
kind: changed
summary: Changed supported Python and runtime dependency minimums
status: accepted
audience: null
scopes: []
source_refs:
- git:c76f0503dff66340e4c00bee09328262b6c92dcf
- tl:task-0065
paths:
- pyproject.toml
- taskledger/ledgercore_adapter/storage.py
- taskledger/services/lock_diagnostics.py
- tests/test_ledgercore_dependency.py
issues: []
prs: []
sources: []
contributors:
- '@holgern'
breaking: true
internal: false
order: 3
---
Python 3.11 is now the minimum supported runtime. The stabilization also raises the tested Typer, Click, and Ledgercore floors to 0.19.2, 8.2.0, and 0.6.2 respectively, keeping CLI parsing and storage compatibility aligned.
