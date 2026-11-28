from __future__ import annotations

from pathlib import Path

from taskledger.errors import LaunchError
from taskledger.storage.artifact_policy import ABSOLUTE_MAX_ARTIFACT_BYTES
from taskledger.storage.common import write_text
from taskledger.storage.meta import StorageMeta, write_storage_meta
from taskledger.storage.paths import (
    CANONICAL_PROJECT_CONFIG_FILENAME,
    ProjectPaths,
    load_project_locator,
    project_paths_for_root,
)
from taskledger.storage.project_identity import (
    ensure_project_uuid,
    new_project_uuid,
    normalize_project_name,
)


def render_legacy_taskledger_toml(
    taskledger_dir: str = ".taskledger",
    config_version: int = 2,
    ledger_ref: str = "main",
    ledger_parent_ref: str = "",
    ledger_next_task_number: int = 1,
    ledger_code: str = "tl",
    ledger_name: str = "taskledger",
    project_uuid: str | None = None,
    project_name: str | None = None,
) -> str:
    normalized_project_name = (
        normalize_project_name(project_name) if project_name is not None else None
    )
    identity_block = ""
    if project_uuid is not None or normalized_project_name is not None:
        identity_lines = [
            "",
            "# Stable project identity. Commit this with your source tree.",
        ]
        if project_uuid is not None:
            identity_lines.append(f'project_uuid = "{project_uuid}"')
        if normalized_project_name is not None:
            identity_lines.append(f'project_name = "{normalized_project_name}"')
        identity_block = "\n".join(identity_lines) + "\n"
    ledger_block = ""
    if config_version >= 2:
        ledger_block = (
            "\n"
            "# Taskledger branch-scoped state."
            " This block is intentionally safe to commit.\n"
            f"ledger_ref = {ledger_ref!r}\n"
            f"ledger_parent_ref = {ledger_parent_ref!r}\n"
            f"ledger_next_task_number = {ledger_next_task_number}\n"
            'ledger_branch_guard = "off"\n'
        )
    ledger_identity_block = (
        "\n"
        "# Cross-ledger identity. Local record IDs stay unchanged; "
        "global refs are derived.\n"
        "[ledger]\n"
        f'code = "{ledger_code}"\n'
        f'name = "{ledger_name}"\n'
    )
    return (
        f"# Project-local taskledger configuration.\n"
        f"# This file lives in the source project root.\n"
        f"config_version = {config_version}\n"
        f"taskledger_dir = {Path(taskledger_dir).as_posix()!r}"
        f"{identity_block}"
        f"{ledger_block}"
        f"{ledger_identity_block}"
        f"\n"
        "# Project-local taskledger overrides.\n"
        "# Project-local taskledger overrides.\n"
        "# Maximum bytes stored in a Taskledger-owned artifact file.\n"
        "# Projects may lower this value but cannot raise the hard ceiling.\n"
        f"# artifact_max_bytes = {ABSOLUTE_MAX_ARTIFACT_BYTES}\n"
        "\n"
        "# Optional project-local planning guidance for agents.\n"
        "# This is advisory and cannot override lifecycle gates.\n"
        "# [prompt_profiles.planning]\n"
        '# profile = "balanced"\n'
        '# question_policy = "ask_when_missing"\n'
        "# max_required_questions = 5\n"
        "# min_acceptance_criteria = 1\n"
        '# todo_granularity = "implementation_steps"\n'
        "# require_files = true\n"
        "# require_test_commands = true\n"
        "# require_expected_outputs = true\n"
        "# require_validation_hints = true\n"
        '# plan_body_detail = "normal"\n'
        '# required_question_topics = ["scope", "tests"]\n'
        '# extra_guidance = "Mention docs and validation evidence in every plan."\n'
        "\n"
        "# Agent command transcript logging (disabled by default).\n"
        "# [agent_logging]\n"
        "# enabled = false\n"
        "# capture_taskledger_cli = true\n"
        "# capture_managed_shell = true\n"
        "# capture_visible_stdout = true\n"
        "# capture_visible_stderr = true\n"
        "# capture_visible_combined = true\n"
        "# capture_payload_metadata = true\n"
        "# max_inline_chars = 4000\n"
        "# store_full_output_artifacts = true\n"
        "# max_artifact_bytes = 2000000\n"
        "# fail_on_logging_error = false\n"
        '# redact_patterns = ["(?i)(api[_-]?key|token|password|secret)=\\\\S+"]\n'
        "# capture_safe_read_only = true\n"
        "# capture_human_oriented = true\n"
        "\n"
        "# Action/event logging for monitor activity (enabled by default).\n"
        "# Set enabled = false to stop writing new action events.\n"
        "# [event_logging]\n"
        "# enabled = true\n"
        "\n"
        "# Optional Git synchronization policy. Canonical projects always use "
        "# the resolved sibling repository and taskledger path.\n"
        "# [sync.git]\n"
        '# remote = "origin"\n'
        '# branch = "main"\n'
        "# allow_active_locks = false\n"
        "# hooks = false\n"
    )


# Legacy initializer is inserted below.
def init_legacy_project_state(
    workspace_root: Path,
    *,
    taskledger_dir: Path | None = None,
    config_filename: str = CANONICAL_PROJECT_CONFIG_FILENAME,
    project_name: str | None = None,
) -> tuple[ProjectPaths, list[str]]:
    """Initialize the explicitly selected legacy Taskledger layout."""
    existing = load_project_locator(workspace_root, config_filename=config_filename)
    requested = load_project_locator(
        workspace_root,
        taskledger_dir_override=taskledger_dir,
        config_filename=config_filename,
    )
    if (
        taskledger_dir is not None
        and existing.config_path.exists()
        and existing.taskledger_dir != requested.taskledger_dir
    ):
        raise LaunchError(
            f"Existing taskledger config points to {existing.taskledger_dir}. "
            f"Refusing to reinitialize with {requested.taskledger_dir}."
        )
    paths = project_paths_for_root(
        requested.workspace_root,
        requested.taskledger_dir,
        config_path=requested.config_path,
    )
    created: list[str] = []
    ledger_dir = paths.taskledger_dir / "ledgers" / "main"
    for directory in (
        paths.taskledger_dir,
        ledger_dir,
        ledger_dir / "intros",
        ledger_dir / "tasks",
        ledger_dir / "events",
        ledger_dir / "indexes",
        ledger_dir / "releases",
    ):
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
            created.append(str(directory))
    if not paths.config_path.exists() and requested.source != "legacy":
        write_text(
            paths.config_path,
            render_legacy_taskledger_toml(
                taskledger_dir=str(taskledger_dir or Path(".taskledger")),
                config_version=2,
                project_uuid=new_project_uuid(),
                project_name=project_name or requested.workspace_root.name,
            ),
        )
        created.append(str(paths.config_path))
    for path in (
        paths.repo_index_path,
        ledger_dir / "indexes" / "active_locks.json",
        ledger_dir / "indexes" / "dependencies.json",
        ledger_dir / "indexes" / "introductions.json",
    ):
        if not path.exists():
            write_text(path, "[]\n")
            created.append(str(path))
    if paths.config_path.exists():
        ensure_project_uuid(paths.config_path)
    storage_path = paths.taskledger_dir / "storage.yaml"
    if not storage_path.exists():
        write_storage_meta(
            paths.workspace_root,
            StorageMeta(created_with_taskledger="legacy"),
        )
        created.append(str(storage_path))
    return paths, created
