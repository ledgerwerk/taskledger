---
schema_version: 4
id: concept-0044
type: concept
title: Append-only event log
status: proposed
section: cross_cutting_concepts
order: 50
applies_to: []
body_format: markdown
kind: concept
version: 3
---

Mutations append immutable `TaskEvent` records to the ledger-level `events/` collection in the Ledgercore-resolved Taskledger `data` mount. Event logging is enabled by default; set `[event_logging] enabled = false` in `.ledger/taskledger/config.toml` to disable new records for a canonical project. Legacy root configuration is migration input only. Existing records remain readable regardless of the setting. Events are never modified or deleted. Each event has a deterministic ID, name (for example, `task.created`, `plan.approved`, `lock.acquired`, `validation.check.logged`, `code_review.recorded`, and `implementation.snapshot.refreshed`), timestamp, and actor metadata. Events support audit trails, monitor activity, handoff context, and `task transcript` output. Duplicate event detection prevents re-appending on retry. Source: `taskledger/storage/events.py`, `taskledger/services/task_events.py`, `taskledger/services/agent_logging.py`, `taskledger/services/agent_transcripts.py`, `taskledger/domain/event.py`.
