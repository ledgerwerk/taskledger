from __future__ import annotations

import importlib
import re
import shlex
from pathlib import Path

from taskledger.command_inventory import COMMAND_METADATA

ROOT = Path(__file__).resolve().parents[1]
DOC_PATHS = [
    ROOT / "README.md",
    ROOT / "API.md",
    ROOT / "AGENTS.md",
    *sorted((ROOT / "docs").glob("*.md")),
    ROOT / "skills" / "taskledger" / "SKILL.md",
]
PUBLIC_API_MODULES = (
    "taskledger.api.project",
    "taskledger.api.tasks",
    "taskledger.api.plans",
    "taskledger.api.questions",
    "taskledger.api.task_runs",
    "taskledger.api.reviews",
    "taskledger.api.introductions",
    "taskledger.api.locks",
    "taskledger.api.handoff",
    "taskledger.api.releases",
    "taskledger.api.storage",
    "taskledger.api.sync",
    "taskledger.api.repair",
    "taskledger.api.maintenance",
)


def test_skill_is_single_file_without_examples_dir() -> None:
    skill_dir = ROOT / "skills" / "taskledger"
    assert (skill_dir / "SKILL.md").exists()
    assert not (skill_dir / "examples").exists()


def test_docs_directory_uses_markdown_only() -> None:
    assert not list((ROOT / "docs").glob("*.rst"))


# specmason: req=REQ-0016 ac=AC-0171
def test_skills_are_not_packaged_resources() -> None:
    assert not (ROOT / "taskledger" / "skills").exists()
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "skills/taskledger" not in pyproject


# specmason: req=REQ-0016 ac=AC-0156
# specmason: req=REQ-0016 ac=AC-0165
def test_public_surface_mentions_core_task_first_command_groups() -> None:
    public_surface = (ROOT / "docs" / "public_surface.md").read_text(encoding="utf-8")
    for name in (
        "task",
        "plan",
        "question",
        "implement",
        "validate",
        "review",
        "todo",
        "intro",
        "link",
        "file",
        "require",
        "release",
        "config",
        "lock",
        "context",
        "handoff",
        "repair",
        "doctor",
    ):
        assert f"`{name}`" in public_surface


# specmason: req=REQ-0016 ac=AC-0163
def test_public_api_docs_match_module_exports() -> None:
    api_entry = (ROOT / "API.md").read_text(encoding="utf-8")
    api_text = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    assert "docs/api.md" in api_entry
    for module_name in PUBLIC_API_MODULES:
        module = importlib.import_module(module_name)
        exported = getattr(module, "__all__", None)
        assert isinstance(exported, list), module_name
        assert all(isinstance(name, str) for name in exported), module_name
        for name in exported:
            assert f"`{name}`" in api_text, f"docs/api.md missing {module_name}.{name}"


# specmason: req=REQ-0016 ac=AC-0165
def test_readme_mentions_root_alias_and_json_envelope() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "--root" in readme
    assert '"ok": true' in readme
    assert '"command": "info"' in readme


# specmason: req=REQ-0016 ac=AC-0168
def test_skill_contains_strict_agent_protocol() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    for heading in (
        "When to use this skill",
        "Never do these things",
        "Fresh context entry protocol",
        "User-requested review protocol",
        "CLI failure protocol",
        "Planning protocol",
        "Implementation protocol",
        "Validation protocol",
        "Required logging",
        "Failure handling",
        "Command examples",
    ):
        assert f"## {heading}" in skill
    assert "Do not implement before" in skill
    assert "taskledger context" in skill
    assert "Do not ask the user to run `taskledger question answer`" in skill
    assert "record the answers yourself" in skill
    assert "Stop issuing mutating taskledger commands" in skill
    assert "taskledger plan template --from-answers --file ./plan.md" in skill
    assert "taskledger question add-many" in skill
    assert "taskledger plan guidance" in skill
    assert "Treat it as advisory" in skill
    assert "taskledger --json release show 0.4.1" in skill
    assert "task dossier" in skill
    assert "## Release boundary protocol" in skill
    assert "Do not create changelog entries or edit" in skill


# specmason: req=REQ-0016 ac=AC-0159
def test_docs_define_agent_golden_path_and_advanced_surfaces() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    public_surface = (ROOT / "docs" / "public_surface.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    normal_plan_path = (
        "plan start -> plan guidance -> plan template -> plan check"
        " -> plan upsert -> plan lint -> plan accept"
    )
    for text in (readme, public_surface, skill):
        assert normal_plan_path in text
        assert "handoff create" in text
        assert "storage" in text
        assert "advanced" in text.lower()

    assert "derives top-level command names" in public_surface
    assert "41 registered command groups" not in public_surface
    assert "ledger fork/switch/adopt" in public_surface
    assert "search`/`grep`/`symbols`/`deps`" not in public_surface
    assert "## Non-goals" in readme
    compatibility = (ROOT / "docs" / "v0.8-compatibility.md").read_text(
        encoding="utf-8"
    )
    assert "COMMAND_DISPOSITIONS" in compatibility
    assert "`search`, `grep`, `symbols`, `deps`" in compatibility


def test_skill_requires_whole_task_continuation() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    assert "Whole-task continuation rule" in skill
    assert "execution.continuation_required" in skill
    assert "taskledger todo start todo-0003" in skill
    assert "not one todo per chat response" in skill


def test_skill_prevents_false_stops_for_active_same_actor_runs() -> None:
    skill = (
        (ROOT / "skills" / "taskledger" / "SKILL.md")
        .read_text(encoding="utf-8")
        .lower()
    )
    for phrase in (
        "active_same_actor",
        "continuation_required",
        "do not call `implement resume`",
        "baseline test",
        "no source changes",
        "continue implementing",
    ):
        assert phrase in skill


def test_skill_has_single_repair_warning() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.count("Do not use repair commands") == 1


# specmason: req=REQ-0016 ac=AC-0164
def test_read_report_export_terminology_is_consolidated() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    public_surface = (ROOT / "docs" / "public_surface.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    for text in (readme, usage, public_surface, skill):
        assert "task dossier" in text
        assert "context" in text
        assert "handoff show" in text

    assert "context`: canonical fresh continuation context" in usage
    assert "task export" in public_surface
    assert "task transcript" in public_surface


# specmason: req=REQ-0016 ac=AC-0162
def test_planning_guidance_docs_are_present() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    command_contract = (ROOT / "docs" / "command_contract.md").read_text(
        encoding="utf-8"
    )
    api_md = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")

    assert "prompt_profiles.planning" in readme
    assert "taskledger plan guidance" in usage
    assert "required_question_topics" in usage
    assert "Plan guidance command" in command_contract
    assert "has_project_guidance" in command_contract
    assert 'plan_guidance(Path.cwd(), "task-0001")' in api_md


# specmason: req=REQ-0016 ac=AC-0161
def test_plan_revision_docs_and_skill_rules_are_present() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    command_contract = (ROOT / "docs" / "command_contract.md").read_text(
        encoding="utf-8"
    )
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    assert "taskledger plan export --version latest --file ./plan.revision.md" in readme
    assert "taskledger plan revise\n" not in readme
    assert "taskledger plan revise\n" not in usage
    assert "taskledger plan export --version latest --file ./plan.md" not in readme
    assert "taskledger plan export --version latest --file ./plan.md" not in usage
    assert "taskledger plan upsert --auto-revise --file ./plan.revision.md" in readme
    assert "taskledger plan upsert --auto-revise --file ./plan.md" in usage
    assert "taskledger plan amend" in usage
    assert "taskledger plan review --version" in usage
    assert "Never edit `.taskledger/` files directly." in skill
    assert "taskledger plan review --version N" in skill
    assert "taskledger plan upsert --auto-revise --file ./plan.revision.md" in skill
    assert "From active implementation" in skill
    assert "preserves todo evidence" in skill
    assert "Cancellation requires exactly one selector" in command_contract
    assert "failed_validation" in command_contract
    assert "taskledger plan revise" not in skill
    assert "taskledger plan export --version latest --file ./plan.md" not in skill
    assert "explicit user approval" in skill
    assert "taskledger plan export" in command_contract
    assert "taskledger plan check --file ./plan.revision.md" in command_contract
    assert "taskledger plan review" in command_contract
    assert (
        "taskledger plan upsert [--task TASK_REF] [--file PATH] [--auto-revise]"
        in command_contract
    )


# specmason: req=REQ-0016 ac=AC-0174
def test_worker_pipeline_docs_cover_guided_next_action_and_worker_refs() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    command_contract = (ROOT / "docs" / "command_contract.md").read_text(
        encoding="utf-8"
    )
    api_md = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    assert "test_command_policy" in readme
    assert "taskledger next-action" in readme
    assert "required_output" in usage
    assert "worker_pipeline" in command_contract
    assert "context_command" in command_contract
    assert "worker_step_id" in api_md
    assert "context_command" in skill


# specmason: req=REQ-0016 ac=AC-0173
def test_transfer_docs_cover_project_identity_and_dry_run() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    command_contract = (ROOT / "docs" / "command_contract.md").read_text(
        encoding="utf-8"
    )
    transfer = (ROOT / "docs" / "transfer.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    assert "project_name" in readme
    assert "taskledger-export-{project_slug}-{ledger_ref}-{timestamp}.tar.gz" in readme
    assert "--project-name" in usage
    assert "taskledger import ./taskledger-transfer.tar.gz --dry-run" in usage
    assert "manifest.project.name" in command_contract
    assert "project.uuid" in transfer
    assert "taskledger import --dry-run" in transfer
    assert "taskledger import ./taskledger-transfer.tar.gz --dry-run" in skill


# specmason: req=REQ-0016 ac=AC-0172
def test_sync_docs_promote_git_pull_push_convenience_commands() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    sync_doc = (ROOT / "docs" / "sync.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    for text in (readme, usage, sync_doc, skill):
        assert "taskledger sync git pull" in text
        assert "taskledger sync git push" in text

    assert 'cd "$(taskledger sync git cd)"' in sync_doc


# specmason: req=REQ-0016 ac=AC-0160
def test_docs_do_not_reference_removed_commands() -> None:
    forbidden = [
        "taskledger repo ",
        "taskledger runs ",
        "taskledger context save",
        "taskengine context run",
        "runtildone --harness",
        "handoff-protocol",
        "taskledger todo toggle",
        "taskledger task new",
        "taskledger task clear-active",
        "taskledger implement add-change",
        "taskledger validate add-check",
        "taskledger file unlink",
        "taskledger link link",
        "taskledger link unlink",
        "taskledger actor whoami --json",
    ]
    for path in DOC_PATHS:
        text = path.read_text(encoding="utf-8")
        for needle in forbidden:
            assert needle not in text, f"{path}: {needle}"


# specmason: req=REQ-0016 ac=AC-0161
def test_docs_and_skill_describe_isolated_ledger() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    command_contract = (ROOT / "docs" / "command_contract.md").read_text(
        encoding="utf-8"
    )
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    for text in (readme, usage, command_contract, agents, skill):
        assert "opaque" in text.lower() or "ledgerdeck" in text.lower()

    # BDD commands should not appear in docs or skill
    for text in (readme, usage, command_contract, agents, skill):
        assert "bdd gherkin-export" not in text
        assert "bdd export-json" not in text
        assert "import-bdd-report" not in text
        assert "archledger-candidate" not in text


# specmason: req=REQ-0016 ac=AC-0157
def test_behavior_spec_docs_do_not_promote_bdd_runners() -> None:
    """Verify docs do not reference an external BDD runner or pytest-bdd/behave.

    docs/architecture.md is generated from records; this test catches
    regressions if the source drifts back to the old wording.
    """
    architecture = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")

    for text in (architecture, readme, usage, skill):
        assert "taskledger trace" in text or "trace" in text

    assert "external BDD runner executes" not in architecture
    assert "pytest-bdd" not in architecture.lower()
    assert "behave" not in architecture.lower()


# specmason: req=REQ-0016 ac=AC-0166
def test_readme_links_exist() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", readme):
        if "://" in target or target.startswith("#"):
            continue
        local_target = target.split("#", 1)[0]
        if not local_target:
            continue
        assert (ROOT / local_target).exists(), target


# specmason: req=REQ-0016 ac=AC-0166
def test_readme_skill_path_matches_repository() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "skills/taskledger/SKILL.md" in readme
    assert "taskledger/skills/taskledger/SKILL.md" not in readme


# specmason: req=REQ-0016 ac=AC-0170
def test_skill_uses_only_canonical_handoff_group() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    assert "handoff-protocol" not in skill


# specmason: req=REQ-0016 ac=AC-0158
def test_command_examples_reference_registered_commands() -> None:
    for path in DOC_PATHS:
        for line_number, command_line in _taskledger_example_lines(path):
            tokens = shlex.split(command_line, comments=True)
            command = _command_key(tokens)
            if command is None:
                continue
            assert command in COMMAND_METADATA, f"{path}:{line_number}: {command_line}"


def test_command_examples_use_registered_options() -> None:
    from tests.test_command_example_linter import _unknown_options

    assert _unknown_options(
        "taskledger storage set data user-data --scope local --move",
        "storage set",
    ) == ["--move"]


def _taskledger_example_lines(path: Path) -> list[tuple[int, str]]:
    examples: list[tuple[int, str]] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    for line_number, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("$ "):
            stripped = stripped[2:].strip()
        if not stripped.startswith("taskledger "):
            continue
        if any(marker in stripped for marker in ("...", "<", ">", "QUESTION_ID")):
            continue
        examples.append((line_number, stripped))
    return examples


def _command_key(tokens: list[str]) -> str | None:
    if not tokens or tokens[0] != "taskledger":
        return None
    remaining = tokens[1:]
    while remaining and remaining[0].startswith("-"):
        option = remaining.pop(0)
        if option == "--root" and remaining:
            remaining.pop(0)
    if not remaining:
        return None
    first = remaining[0]
    group_commands = {key.split(" ", 1)[0] for key in COMMAND_METADATA if " " in key}
    if first not in group_commands:
        return first
    if len(remaining) == 1:
        return first
    two_token = f"{first} {remaining[1]}"
    if two_token in COMMAND_METADATA:
        return two_token
    three_token_keys = {
        key for key in COMMAND_METADATA if key.startswith(f"{two_token} ")
    }
    if three_token_keys and len(remaining) >= 3:
        three_token = f"{first} {remaining[1]} {remaining[2]}"
        if three_token in three_token_keys:
            return three_token
    return two_token


# specmason: req=REQ-0016 ac=AC-0167
def test_service_boundary_whitelist_doc_matches_test_constants() -> None:
    """Verify docs/service_boundary_whitelist.md tracks current whitelist entries."""
    from tests.test_service_boundaries import (
        CLI_SERVICES_IMPORT_WHITELIST,
        FUNCTION_LINE_WHITELIST,
        MODULE_LINE_WHITELIST,
    )

    doc = (ROOT / "docs" / "service_boundary_whitelist.md").read_text(encoding="utf-8")

    # Module whitelist entries must appear in the doc
    for module_path in MODULE_LINE_WHITELIST:
        assert module_path in doc, (
            f"Module whitelist entry missing from doc: {module_path}"
        )

    # Function whitelist entries must appear in the doc
    for func_path in FUNCTION_LINE_WHITELIST:
        # Doc uses :: separator same as test keys
        assert func_path in doc, (
            f"Function whitelist entry missing from doc: {func_path}"
        )

    # CLI services import whitelist entries must appear in the doc
    for import_ref in CLI_SERVICES_IMPORT_WHITELIST:
        # import_ref is like "taskledger/cli.py:taskledger.services.dashboard"
        module_ref = import_ref.split(":", 1)[1]
        assert module_ref in doc, f"CLI services import missing from doc: {module_ref}"


# specmason: req=REQ-0016 ac=AC-0167
def test_service_boundary_whitelist_doc_matches_cli_import_whitelist_exactly() -> None:
    """Verify CLI services import refs in doc match test whitelist as exact sets."""
    from tests.test_service_boundaries import CLI_SERVICES_IMPORT_WHITELIST

    doc = (ROOT / "docs" / "service_boundary_whitelist.md").read_text(encoding="utf-8")
    doc_refs = set(
        re.findall(
            r"`(taskledger/cli[^`]+:taskledger\.services\.[^`]+)`",
            doc,
        )
    )

    assert doc_refs == set(CLI_SERVICES_IMPORT_WHITELIST), (
        f"Doc refs != test whitelist. "
        f"Extra in doc: {doc_refs - set(CLI_SERVICES_IMPORT_WHITELIST)}. "
        f"Missing from doc: {set(CLI_SERVICES_IMPORT_WHITELIST) - doc_refs}."
    )


# specmason: req=REQ-0016 ac=AC-0169
def test_skill_requires_user_requested_reviews_to_be_recorded() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    assert "## User-requested review protocol" in skill
    assert "treat the output as durable review evidence" in skill
    assert "taskledger review record --task TASK_ID" in skill
    assert "taskledger review list --task TASK_ID" in skill
    assert (
        "Do not skip `review record` merely because the task is already `done`"
    ) in skill


# specmason: req=REQ-0016 ac=AC-0168
def test_skill_documents_release_boundary_protocol() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    assert "## Release boundary protocol" in skill
    assert 'taskledger release tag VERSION --at-task TASK_ID --note "..."' in skill
    assert "taskledger release list" in skill
    assert "taskledger release show VERSION" in skill
    assert (
        "Do not create changelog entries or edit `CHANGELOG.md` with taskledger"
        in skill
    )


# ── Ledger isolation tests ──────────────────────────────────────

FORBIDDEN_RUNTIME_PATTERNS = (
    "taskledger.api.bdd",
    "taskledger.domain.bdd",
    "bdd_gherkin",
    "bdd_reports",
    "gherkin-export",
    "archledger-candidate",
    "import-bdd-report",
)


def test_taskledger_runtime_has_no_bdd_or_archledger_coupling() -> None:
    runtime_paths = list((ROOT / "taskledger").rglob("*.py"))
    haystack = "\n".join(path.read_text(encoding="utf-8") for path in runtime_paths)
    for pattern in FORBIDDEN_RUNTIME_PATTERNS:
        assert pattern not in haystack, f"Forbidden pattern found in runtime: {pattern}"


# specmason: req=REQ-0016 ac=AC-0168
def test_skill_documents_structured_approval_presentation_protocol() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    assert "### Approval presentation protocol" in skill
    assert "Questions X/Y answered" in skill
    assert "Implementation Changes" in skill
    assert "Assumptions" in skill
    assert "Do not only say that the plan is ready" in skill
    assert "If review output reports blockers, do not ask for approval." in skill
    assert "Bad approval prompt:" in skill
    assert "Good approval prompt:" in skill


def test_skill_distinguishes_probe_failure_from_target_failure() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    assert "probe/setup failure" in skill
    assert "not automatically a failed acceptance criterion" in skill
    assert "normalize" in skill


def test_current_execution_lock_guidance_is_documented() -> None:
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    contract = (ROOT / "docs" / "command_contract.md").read_text(encoding="utf-8")

    for text in (skill, usage, contract):
        assert "active_current_execution" in text
        assert "todo loop" in text
    assert "do not imply `implement resume`" in usage
    assert "changed=false" in contract
    assert "Successful `todo done` renews the active implementation lease" in contract
    assert "Read-only commands and other sessions do not renew it." in skill


def test_identity_recovery_runbook_is_backup_first_and_readio_scoped() -> None:
    runbook = (ROOT / "docs" / "recovery_identity.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "taskledger" / "SKILL.md").read_text(encoding="utf-8")
    contract = (ROOT / "docs" / "command_contract.md").read_text(encoding="utf-8")

    assert (
        "Before any mutation, create and verify a complete backup/snapshot" in runbook
    )
    assert "--reconcile-source-id task-0019 --tombstone-id task-0037" in runbook
    assert "repair allocations --conflicts" in runbook
    assert "--allow-unverifiable" in runbook
    assert "shadow_tombstone_retired" in contract
    assert "repair allocations --conflicts" in skill
    assert (
        "rebuild indexes while canonical identity/schema findings remain unresolved."
        in runbook
    )
    assert (
        "Readio checkout, ledger, backup, or external data mount "
        "was accessed or changed" in runbook
    )
    assert "do not discover, access, or mutate that external ledger" in skill


def test_active_architecture_is_canonical() -> None:
    archledger_root = ROOT / ".ledger" / "archledger" / "data"
    source_paths = [
        *sorted((archledger_root / "profiles" / "arc42" / "sections").glob("*.md")),
        *sorted((archledger_root / "records").rglob("*.md")),
    ]
    active_records: list[str] = []
    for path in source_paths:
        content = path.read_text(encoding="utf-8")
        parts = content.split("---", 2)
        if len(parts) != 3:
            continue
        if re.search(r"(?m)^status:\s*(?:accepted|proposed)\s*$", parts[1]):
            active_records.append(content)

    source_text = "\n".join(active_records)
    architecture = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    combined = f"{source_text}\n{architecture}"
    stale_claims = (
        "The system boundary is the `.taskledger/` directory",
        (
            "All durable state is stored as Markdown files with YAML "
            "front matter in `.taskledger/`"
        ),
        "`taskledger init` creates `taskledger.toml` and `.taskledger/`",
        "search/symbol operations",
        "`taskledger/api/search.py`",
        "full-text search use pure-Python implementations",
        "worker-pipeline configuration in `taskledger.toml`",
        "events/` directory under `.taskledger/ledgers/",
        "JSON index files under `.taskledger/indexes/`",
        (
            "Each long-lived branch has its own isolated task ledger under "
            ".taskledger/ledgers/."
        ),
    )
    for claim in stale_claims:
        assert claim not in combined, claim

    assert "`.ledger/ledger.toml`" in source_text
    assert "`.ledger/taskledger/config.toml`" in source_text
    assert "Ledgercore-resolved" in architecture


def test_documentation_freshness_uses_canonical_documentledger_layout() -> None:
    freshness = (ROOT / "docs" / "documentation_freshness.md").read_text(
        encoding="utf-8"
    )
    assert ".ledger/documentledger/config.toml" in freshness
    assert ".ledger/documentledger/data/" in freshness
    assert "documentledger finish" in freshness
    assert (
        "Root-level `.documentledger.toml` and `.documentledger/` are not "
        "the canonical configuration or state locations"
    ) in freshness


def test_release_checklist_uses_a_version_neutral_package_variable() -> None:
    checklist = (ROOT / "docs" / "release_checklist.md").read_text(encoding="utf-8")
    assert ': "${VERSION:?Set VERSION to the intended package version}"' in checklist
    assert not re.search(r"(?m)^\s*VERSION\s*=\s*(?:v)?\d+\.\d+", checklist)


def test_contractledger_is_development_only_and_ci_checks_are_read_only() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    runtime_config = pyproject.split("[project.optional-dependencies]", 1)[0]
    dev_config = pyproject.split("[project.optional-dependencies]", 1)[1]
    assert "contractledger" not in runtime_config.lower()
    assert '"contractledger>=0.1.3,<0.2"' in dev_config

    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(
        encoding="utf-8"
    )
    contract_checks = workflow.split("name: Check public contracts", 1)[1].split(
        "name: Run tests", 1
    )[0]
    contracts_job = workflow.split("  contracts:\n", 1)[1].split("  run:\n", 1)[0]
    assert 'python-version: "3.13"' in contracts_job
    assert "name: Check public contracts" in contracts_job
    assert "contractledger scan --json" in contract_checks
    assert "contractledger check --json" in contract_checks
    assert "contractledger baseline diff --json" in contract_checks
    assert "contractledger baseline sync" not in workflow

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "does not import" in readme
    assert "does not depend on or import" in usage
    assert "must not import or depend" in agents
    assert "user-only plan approval gate" in readme
    assert "Plan approval remains user-only." in usage
    assert "Taskledger plan approval remains user-only." in agents

    architecture = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    assert "ContractLedger is repository-development tooling" in architecture
