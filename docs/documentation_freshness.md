# Documentation freshness

Taskledger uses Documentledger to connect sections under `docs/` to the Python source units they describe. Ledgercore owns project identity and mount resolution through `.ledger/ledger.toml`. Documentledger's canonical configuration is `.ledger/documentledger/config.toml`; its authoritative records and scan state are stored under the Ledgercore-resolved Documentledger `data` mount, which is `.ledger/documentledger/data/` in this checkout. The config defines source roots, documentation roots, and validation commands.

Root-level `.documentledger.toml` and `.documentledger/` are not the canonical configuration or state locations. Do not edit `.ledger/documentledger/data/` records directly. Use the `documentledger` CLI so validation and record versioning remain intact.

## Check capabilities and ledger health

Use the installed CLI capability handshake before relying on optional workflows. This repository requires `review.v1`, `finish.v1`, and `validation.v1`:

```bash
documentledger --json capabilities
documentledger --json status
documentledger --json doctor
```

Require `ok: true` in JSON results and inspect reported health, bindings, missing sections, and mapping state. Stop and resolve ledger corruption or broken section links before treating scan or freshness output as complete. Do not infer that a clean scan means documentation is complete.

## Detect documentation affected by code changes

Run the workflow from the repository root:

```bash
documentledger --json scan
documentledger --json document affected
documentledger document build-context --affected --out -
```

Inspect each affected section and its linked changed source units before editing. The context also reports changed source files that have no documentation links. Review those files explicitly rather than treating an empty affected-section list as proof that no documentation work is needed. Update only affected sections unless the changed contract requires a broader consistency correction.

## Maintain section links

Prefer links from a documentation section to the smallest source unit that owns the documented behavior. A CLI section should normally link to its command callback or owning CLI module. API reference sections should link to the corresponding public API module. Lifecycle and storage explanations may link to the owning service, policy, model, or storage module.

For a single edge, use `documentledger link add-section` with a source unit returned by `documentledger source list` or `documentledger source show`:

```bash
documentledger link add-section \
  --doc docs/usage.md \
  --section planning-guidance-profiles \
  --source-unit py:module:taskledger/services/workflow_guidance.py \
  --coverage workflow \
  --impact behavior \
  --reason "Documents project planning guidance behavior."
```

For a reviewed set of links, write a `documentledger.mapping_proposal.v1` YAML file outside `.ledger/documentledger/`, validate it, and then apply it:

```bash
documentledger link import-map --file /tmp/taskledger-doc-map.yaml --validate
documentledger link import-map --file /tmp/taskledger-doc-map.yaml --apply
documentledger --json link audit
```

Use broad file fallback links only when a precise Python unit is not meaningful. Do not add speculative links merely to eliminate unlinked-source output.

## Review, validate, and finish

After updating documentation, review the changed source and affected sections. The configured validation commands are authoritative for this documentation set:

```bash
documentledger review --doc docs/documentation_freshness.md
pytest tests/test_docs_and_skill.py tests/test_command_example_linter.py
sphinx-build -W -b html docs docs/_build/html
documentledger --json link audit
documentledger finish
```

`documentledger finish` runs the configured validation and freshness gates, audits links, and records freshness dispositions only after the checks pass. Do not mark a section fresh manually when `finish.v1` is available. If review identifies an affected section that remains accurate, provide `--reviewed-no-change DOC#SECTION=REASON` to `finish` only after checking it. Use `--generated-verified DOC#SECTION=REASON` only after verifying the generated reference.

Do not treat test-only changes as product documentation requirements by default. Explicit links to test sources remain meaningful for affectedness.

## Review boundaries

Documentledger reports evidence, not documentation policy. Internal implementation units do not need links when a change cannot affect user, integrator, operator, or contributor documentation. Conversely, public CLI grammar, JSON contracts, lifecycle gates, public Python APIs, persisted storage behavior, transfer semantics, and operational recovery rules should have an owning documentation section and source link.
