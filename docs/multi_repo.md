# Multi-repository task context

Taskledger does not orchestrate repository checkouts or provide workspace-wide source
search, symbol indexing, or dependency inspection. Use a code-intelligence tool for
those operations. Taskledger records task-specific file and external-resource links
and renders continuation context across the stages of a coding task.

## Common workflow

Create or activate the task first:

```bash
taskledger init
taskledger task create "Fix sale customization" --description "Repair sale order behavior."
```

Attach relevant files from the current workspace or neighboring checkouts:

```bash
taskledger file add --path ../odoo/addons/sale/models/sale_order.py --kind code --label "Upstream sale order reference"
taskledger file add --path custom_sale/models/sale_order.py --kind code --label "Custom sale implementation" --required-for-validation
taskledger link add --url https://example.invalid/ticket/123 --label "Support ticket"
```

Then render fresh context for the next stage:

```bash
taskledger context --for implementer --format markdown
taskledger handoff create --mode implementation --intended-actor agent --intended-harness codex
```

## Mental model

- `file add` records task-specific source and implementation files.
- `link add` records issue trackers, design notes, pull requests, and other external references.
- The active task remains explicit. Without an active task, task-scoped commands require `--task` or a positional task reference where supported.
- Taskledger stores references and task state, not repository checkout or source-index semantics.
