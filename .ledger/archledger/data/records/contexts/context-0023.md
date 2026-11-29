---
schema_version: 4
id: context-0023
type: context_interface
title: Python library consumers
status: accepted
section: context_and_scope
order: 40
context_kind: library
partner: Python import
inputs:
  - taskledger.api.* function calls from host projects
outputs:
  - json_envelopes as_python_dictionaries
channels:
  - in_process_python_imports
body_format: markdown
kind: context
version: 9
---

Python code imports the explicitly supported `taskledger.api.*` modules to manage tasks programmatically. The public API covers task lifecycle, plans, task runs, locks, handoffs, sync, reviews, storage, configuration, introductions, release boundaries, questions, project setup, repair, and maintenance. These wrappers provide in-process access without CLI subprocess overhead, and returned dictionaries follow the documented API contracts. Removed source-intelligence modules are not part of the current API.
