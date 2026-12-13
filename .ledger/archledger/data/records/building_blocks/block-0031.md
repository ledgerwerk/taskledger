---
schema_version: 4
id: block-0031
type: black_box
title: API Layer
status: proposed
section: building_block_view
level: 1
parent: block-0029
order: 20
interfaces:
  - Explicit Python function wrappers returning structured values
location:
  - taskledger/api/
fulfilled_requirements: []
risks: []
tags: []
body_format: markdown
kind: block
version: 5
---

Stable Python function wrappers under `taskledger/api/` expose the explicitly supported public API for programmatic task management. API modules provide task, planning, question, run, review, lock, handoff, introduction, release-boundary, storage, configuration, sync, repair, and maintenance operations. Their functions accept workspace paths and return structured Python values corresponding to the public API contracts. The API layer calls Services directly; removed source-intelligence operations are not part of the current API.
