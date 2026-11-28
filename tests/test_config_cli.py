from __future__ import annotations

import json
import re
from pathlib import Path

from typer.testing import CliRunner

from taskledger.cli import app
from taskledger.storage.project_config import REMOVED_PROJECT_CONFIG_KEYS


def _make_runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


runner = _make_runner()


def _json(result) -> dict[str, object]:
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def _init_project(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--root", str(tmp_path), "init"])
    assert result.exit_code == 0, result.stdout


# specmason: req=REQ-0014 ac=AC-0130
def test_config_list_and_get_json(tmp_path: Path) -> None:
    _init_project(tmp_path)

    listed = runner.invoke(app, ["--root", str(tmp_path), "--json", "config", "list"])
    assert listed.exit_code == 0, listed.stdout
    listed_payload = _json(listed)
    assert listed_payload["ok"] is True
    assert listed_payload["result_type"] == "project_config"
    result = listed_payload["result"]
    assert result["kind"] == "project_config"
    assert result["config_path"] == str(
        tmp_path / ".ledger" / "taskledger" / "config.toml"
    )
    assert isinstance(result["config"], dict)

    gotten = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "config", "get", "config_version"],
    )
    assert gotten.exit_code == 0, gotten.stdout
    gotten_payload = _json(gotten)
    assert gotten_payload["ok"] is True
    assert gotten_payload["result_type"] == "project_config_value"
    assert gotten_payload["result"]["value"] == 3


def test_config_reads_ignore_invalid_cache_without_repair(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    _init_project(tmp_path)
    from taskledger.storage.project_context import load_project_context

    context = load_project_context(tmp_path)
    indexes_root = context.paths.indexes_root
    (indexes_root / ".ledger-project.toml").unlink()
    (indexes_root / "stale-cache.json").write_text("stale\n", encoding="utf-8")
    before = {
        path.relative_to(indexes_root).as_posix(): path.read_bytes()
        for path in indexes_root.rglob("*")
        if path.is_file()
    }

    listed = runner.invoke(app, ["--root", str(tmp_path), "--json", "config", "list"])
    gotten = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "config", "get", "config_version"],
    )

    assert listed.exit_code == 0, listed.stdout
    assert gotten.exit_code == 0, gotten.stdout
    assert _json(listed)["ok"] is True
    assert _json(gotten)["result"]["value"] == 3
    after = {
        path.relative_to(indexes_root).as_posix(): path.read_bytes()
        for path in indexes_root.rglob("*")
        if path.is_file()
    }
    assert after == before
    assert not list(indexes_root.parent.glob("indexes.quarantine-*"))


# specmason: req=REQ-0014 ac=AC-0129
def test_config_keys_lists_known_paths(tmp_path: Path) -> None:
    _init_project(tmp_path)

    result = runner.invoke(app, ["--root", str(tmp_path), "--json", "config", "keys"])
    assert result.exit_code == 0, result.stdout
    payload = _json(result)
    assert payload["ok"] is True
    assert payload["result_type"] == "project_config_keys"

    keys = payload["result"]["keys"]
    assert isinstance(keys, list)
    key_names = {item["key"] for item in keys if isinstance(item, dict)}
    assert "prompt_profiles.<profile>.plan_body_detail" in key_names
    assert "prompt_profiles.<profile>.question_policy" in key_names
    assert "default_memory_update_mode" not in key_names
    assert key_names.isdisjoint(REMOVED_PROJECT_CONFIG_KEYS)
    assert "artifact_max_bytes" in key_names


# specmason: req=REQ-0014 ac=AC-0126
def test_config_describe_shows_allowed_values_and_current_value(tmp_path: Path) -> None:
    _init_project(tmp_path)

    set_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "set",
            "prompt_profiles.planning.plan_body_detail",
            "normal",
        ],
    )
    assert set_result.exit_code == 0, set_result.stdout

    describe_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "describe",
            "prompt_profiles.planning.plan_body_detail",
        ],
    )
    assert describe_result.exit_code == 0, describe_result.stdout
    payload = _json(describe_result)
    assert payload["ok"] is True
    assert payload["result_type"] == "project_config_key_help"
    result = payload["result"]
    assert result["schema_key"] == "prompt_profiles.<profile>.plan_body_detail"
    assert set(result["allowed_values"]) == {"terse", "normal", "detailed"}
    assert result["value"] == "normal"
    assert result["has_explicit_value"] is True


# specmason: req=REQ-0014 ac=AC-0127
def test_config_describe_unknown_key_returns_error(tmp_path: Path) -> None:
    _init_project(tmp_path)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "config", "describe", "does.not.exist"],
    )
    assert result.exit_code == 1
    payload = _json(result)
    assert payload["ok"] is False
    assert "Config key help not found" in payload["error"]["message"]


# specmason: req=REQ-0014 ac=AC-0135
def test_config_set_updates_prompt_profile_numbers(tmp_path: Path) -> None:
    _init_project(tmp_path)

    set_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "set",
            "prompt_profiles.planning.max_required_questions",
            "3",
        ],
    )
    assert set_result.exit_code == 0, set_result.stdout
    payload = _json(set_result)
    assert payload["ok"] is True
    assert payload["result_type"] == "project_config_updated"
    assert payload["result"]["value"] == 3

    get_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "get",
            "prompt_profiles.planning.max_required_questions",
        ],
    )
    assert get_result.exit_code == 0, get_result.stdout
    assert _json(get_result)["result"]["value"] == 3


# specmason: req=REQ-0014 ac=AC-0132
def test_config_set_parses_bare_string_value(tmp_path: Path) -> None:
    _init_project(tmp_path)

    set_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "set",
            "prompt_profiles.planning.question_policy",
            "always_before_plan",
        ],
    )
    assert set_result.exit_code == 0, set_result.stdout

    get_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "get",
            "prompt_profiles.planning.question_policy",
        ],
    )
    assert get_result.exit_code == 0, get_result.stdout
    assert _json(get_result)["result"]["value"] == "always_before_plan"


# specmason: req=REQ-0014 ac=AC-0133
def test_config_set_rejects_invalid_values_with_json_error(tmp_path: Path) -> None:
    _init_project(tmp_path)

    first_set = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "config",
            "set",
            "prompt_profiles.planning.max_required_questions",
            "3",
        ],
    )
    assert first_set.exit_code == 0, first_set.stdout

    invalid_set = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "set",
            "prompt_profiles.planning.max_required_questions",
            "0",
        ],
    )
    assert invalid_set.exit_code == 1
    error_payload = _json(invalid_set)
    assert error_payload["ok"] is False
    assert "must be positive" in error_payload["error"]["message"]

    invalid_type_set = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "set",
            "prompt_profiles.planning.require_files",
            "yes",
        ],
    )
    assert invalid_type_set.exit_code == 1
    type_error = _json(invalid_type_set)
    assert type_error["ok"] is False
    assert "must be a boolean" in type_error["error"]["message"]

    get_result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "get",
            "prompt_profiles.planning.max_required_questions",
        ],
    )
    # Rejected writes are atomic; the previously valid value remains readable.
    assert get_result.exit_code == 0, get_result.stdout
    assert _json(get_result)["result"]["value"] == 3


# specmason: req=REQ-0014 ac=AC-0128
def test_config_get_missing_key_returns_error(tmp_path: Path) -> None:
    _init_project(tmp_path)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "config", "get", "does.not.exist"],
    )
    assert result.exit_code == 1
    payload = _json(result)
    assert payload["ok"] is False
    assert "Config key not found" in payload["error"]["message"]


# specmason: req=REQ-0014 ac=AC-0134
def test_config_set_rejects_reserved_keys(tmp_path: Path) -> None:
    _init_project(tmp_path)

    result = runner.invoke(
        app,
        ["--root", str(tmp_path), "--json", "config", "set", "taskledger_dir", "other"],
    )
    assert result.exit_code == 1
    payload = _json(result)
    assert payload["ok"] is False
    assert "taskledger_dir" in payload["error"]["message"]


# specmason: req=REQ-0014 ac=AC-0131
def test_config_set_handles_inline_section_comments(tmp_path: Path) -> None:
    _init_project(tmp_path)
    config_path = tmp_path / ".ledger" / "taskledger" / "config.toml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + "\n[prompt_profiles.planning] # keep note\nmax_required_questions = 5\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "config",
            "set",
            "prompt_profiles.planning.question_policy",
            "always_before_plan",
        ],
    )
    assert result.exit_code == 0, result.stdout

    updated = config_path.read_text(encoding="utf-8")
    assert "[prompt_profiles.planning] # keep note" in updated
    assert (
        len(
            re.findall(
                r"(?m)^\[prompt_profiles\.planning\](?:\s*#.*)?$",
                updated,
            )
        )
        == 1
    )


def test_config_describes_artifact_limit(tmp_path: Path) -> None:
    _init_project(tmp_path)
    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "--json",
            "config",
            "describe",
            "artifact_max_bytes",
        ],
    )
    assert result.exit_code == 0, result.stdout
    payload = _json(result)
    result_data = payload["result"]
    assert isinstance(result_data, dict)
    assert result_data["value_type"] == "integer"
    assert result_data["default_value"] == 20_000_000
    assert "hard ceiling" in result_data["description"]
