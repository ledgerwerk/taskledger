"""Tests for actor/harness storage, resolution priority, and CLI commands."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from taskledger import cli_actor
from taskledger.cli import app
from taskledger.domain.models import ActiveActorState, ActiveHarnessState
from taskledger.errors import LaunchError
from taskledger.services.actors import resolve_actor, resolve_harness
from taskledger.storage.task_store import (
    clear_actor_state,
    clear_harness_state,
    load_actor_state,
    load_harness_state,
    resolve_taskledger_paths,
    save_actor_state,
    save_harness_state,
)

pytestmark = [pytest.mark.cli, pytest.mark.integration, pytest.mark.slow]


def _make_runner() -> CliRunner:
    try:
        return CliRunner(mix_stderr=False)
    except TypeError:
        return CliRunner()


runner = _make_runner()


@pytest.fixture(autouse=True)
def _clear_provider_harness_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests independent of the harness running the test process."""
    for variable in (
        "TASKLEDGER_HARNESS",
        "TASKLEDGER_SESSION_ID",
        "PI_VERSION",
        "PI_SESSION_ID",
        "CODEX_VERSION",
        "OPENCODE_VERSION",
        "GITHUB_ACTIONS",
        "GITHUB_RUN_ID",
    ):
        monkeypatch.delenv(variable, raising=False)


def _init_project(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--root", str(tmp_path), "init"])
    assert result.exit_code == 0


# --- Storage layer tests ---


# specmason: req=REQ-0002 ac=AC-0036
def test_save_and_load_actor_state(tmp_path: Path) -> None:
    _init_project(tmp_path)
    state = ActiveActorState(
        actor_type="agent",
        actor_name="test-agent",
        role="implementer",
        tool="test-tool",
        session_id="sess-1",
    )
    save_actor_state(tmp_path, state)

    loaded = load_actor_state(tmp_path)
    assert loaded is not None
    assert loaded.actor_type == "agent"
    assert loaded.actor_name == "test-agent"
    assert loaded.role == "implementer"
    assert loaded.tool == "test-tool"
    assert loaded.session_id == "sess-1"


# specmason: req=REQ-0002 ac=AC-0011
def test_load_actor_state_missing(tmp_path: Path) -> None:
    _init_project(tmp_path)
    assert load_actor_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0011
def test_clear_actor_state(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_actor_state(tmp_path, ActiveActorState(actor_type="user", actor_name="bob"))
    cleared = clear_actor_state(tmp_path)
    assert cleared is not None
    assert cleared.actor_name == "bob"
    assert load_actor_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0011
def test_clear_actor_state_missing(tmp_path: Path) -> None:
    _init_project(tmp_path)
    assert clear_actor_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0037
def test_save_and_load_harness_state(tmp_path: Path) -> None:
    _init_project(tmp_path)
    state = ActiveHarnessState(
        name="test-harness",
        kind="agent_harness",
        session_id="sess-2",
    )
    save_harness_state(tmp_path, state)

    loaded = load_harness_state(tmp_path)
    assert loaded is not None
    assert loaded.name == "test-harness"
    assert loaded.kind == "agent_harness"
    assert loaded.session_id == "sess-2"


# specmason: req=REQ-0002 ac=AC-0012
def test_load_harness_state_missing(tmp_path: Path) -> None:
    _init_project(tmp_path)
    assert load_harness_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0012
def test_clear_harness_state(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_harness_state(tmp_path, ActiveHarnessState(name="my-harness"))
    cleared = clear_harness_state(tmp_path)
    assert cleared is not None
    assert cleared.name == "my-harness"
    assert load_harness_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0012
def test_clear_harness_state_missing(tmp_path: Path) -> None:
    _init_project(tmp_path)
    assert clear_harness_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0010
def test_actor_state_yaml_on_disk(tmp_path: Path) -> None:
    _init_project(tmp_path)
    state = ActiveActorState(actor_type="user", actor_name="alice", role="planner")
    save_actor_state(tmp_path, state)

    paths = resolve_taskledger_paths(tmp_path)
    actor_path = paths.actor_path
    assert actor_path.exists()
    data = yaml.safe_load(actor_path.read_text())
    assert data["object_type"] == "active_actor"
    assert data["actor_type"] == "user"
    assert data["actor_name"] == "alice"


# specmason: req=REQ-0002 ac=AC-0025
def test_harness_state_yaml_on_disk(tmp_path: Path) -> None:
    _init_project(tmp_path)
    state = ActiveHarnessState(name="ci-runner", kind="ci")
    save_harness_state(tmp_path, state)

    paths = resolve_taskledger_paths(tmp_path)
    harness_path = paths.harness_path
    assert harness_path.exists()
    data = yaml.safe_load(harness_path.read_text())
    assert data["object_type"] == "active_harness"
    assert data["name"] == "ci-runner"


# specmason: req=REQ-0002 ac=AC-0009
def test_actor_state_roundtrip(tmp_path: Path) -> None:
    _init_project(tmp_path)
    original = ActiveActorState(
        actor_type="agent",
        actor_name="bot",
        role="validator",
        tool="ci",
        session_id="s-1",
    )
    save_actor_state(tmp_path, original)
    loaded = load_actor_state(tmp_path)
    assert loaded == original


# specmason: req=REQ-0002 ac=AC-0024
def test_harness_state_roundtrip(tmp_path: Path) -> None:
    _init_project(tmp_path)
    original = ActiveHarnessState(
        name="harness-a",
        kind="manual",
        session_id="s-2",
    )
    save_harness_state(tmp_path, original)
    loaded = load_harness_state(tmp_path)
    assert loaded == original


# --- Resolution priority tests ---


# specmason: req=REQ-0002 ac=AC-0031
def test_resolve_actor_uses_stored_when_no_env_vars(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_actor_state(
        tmp_path,
        ActiveActorState(
            actor_type="user",
            actor_name="stored-user",
            role="reviewer",
        ),
    )

    actor = resolve_actor(workspace_root=tmp_path)
    assert actor.actor_name == "stored-user"
    assert actor.role == "reviewer"


# specmason: req=REQ-0002 ac=AC-0029
def test_resolve_actor_env_overrides_stored(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_actor_state(
        tmp_path,
        ActiveActorState(
            actor_type="user",
            actor_name="stored-user",
        ),
    )

    env = {
        "TASKLEDGER_ACTOR_TYPE": "system",
        "TASKLEDGER_ACTOR_NAME": "env-actor",
    }
    with _env_vars(env):
        actor = resolve_actor(workspace_root=tmp_path)
    assert actor.actor_name == "env-actor"
    assert actor.actor_type == "system"


# specmason: req=REQ-0002 ac=AC-0030
def test_resolve_actor_explicit_overrides_all(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_actor_state(
        tmp_path,
        ActiveActorState(
            actor_type="user",
            actor_name="stored-user",
        ),
    )

    env = {
        "TASKLEDGER_ACTOR_TYPE": "system",
        "TASKLEDGER_ACTOR_NAME": "env-actor",
    }
    with _env_vars(env):
        actor = resolve_actor(
            actor_type="agent",
            actor_name="explicit",
            workspace_root=tmp_path,
        )
    assert actor.actor_name == "explicit"
    assert actor.actor_type == "agent"


# specmason: req=REQ-0002 ac=AC-0029
def test_resolve_actor_no_workspace_no_stored() -> None:
    """Without workspace_root, stored state is not checked."""
    actor = resolve_actor()
    # Should not crash, falls through to auto-detect or default
    assert actor.actor_type in ("agent", "user", "system")


# specmason: req=REQ-0002 ac=AC-0035
def test_resolve_harness_uses_stored_when_no_env_vars(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_harness_state(
        tmp_path,
        ActiveHarnessState(
            name="stored-harness",
            kind="ci",
        ),
    )

    harness = resolve_harness(workspace_root=tmp_path)
    assert harness.name == "stored-harness"
    assert harness.kind == "ci"


# specmason: req=REQ-0002 ac=AC-0033
def test_resolve_harness_env_overrides_stored(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_harness_state(tmp_path, ActiveHarnessState(name="stored-harness"))

    env = {"TASKLEDGER_HARNESS": "env-harness"}
    with _env_vars(env):
        harness = resolve_harness(workspace_root=tmp_path)
    assert harness.name == "env-harness"


# specmason: req=REQ-0002 ac=AC-0034
def test_resolve_harness_explicit_overrides_all(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_harness_state(tmp_path, ActiveHarnessState(name="stored-harness"))

    env = {"TASKLEDGER_HARNESS": "env-harness"}
    with _env_vars(env):
        harness = resolve_harness(name="explicit", workspace_root=tmp_path)
    assert harness.name == "explicit"


# specmason: req=REQ-0002 ac=AC-0028
def test_resolve_actor_after_clear(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_actor_state(
        tmp_path,
        ActiveActorState(
            actor_type="user",
            actor_name="to-clear",
        ),
    )
    clear_actor_state(tmp_path)
    actor = resolve_actor(workspace_root=tmp_path)
    assert actor.actor_name != "to-clear"


# specmason: req=REQ-0002 ac=AC-0032
def test_resolve_harness_after_clear(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_harness_state(tmp_path, ActiveHarnessState(name="to-clear"))
    clear_harness_state(tmp_path)
    harness = resolve_harness(workspace_root=tmp_path)
    assert harness.name != "to-clear"


# --- CLI command tests ---


# specmason: req=REQ-0002 ac=AC-0016
# specmason: req=REQ-0002 ac=AC-0017
def test_cli_actor_set(tmp_path: Path) -> None:
    _init_project(tmp_path)
    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "actor",
            "set",
            "--type",
            "agent",
            "--name",
            "cli-agent",
            "--role",
            "implementer",
        ],
    )
    assert result.exit_code == 0
    assert "Actor set: agent:cli-agent" in result.output
    assert "Role: implementer" in result.output

    # Verify persisted
    state = load_actor_state(tmp_path)
    assert state is not None
    assert state.actor_name == "cli-agent"


# specmason: req=REQ-0002 ac=AC-0016
# specmason: req=REQ-0002 ac=AC-0017
def test_cli_actor_set_json(tmp_path: Path) -> None:
    _init_project(tmp_path)
    result = runner.invoke(
        app,
        [
            "--json",
            "--root",
            str(tmp_path),
            "actor",
            "set",
            "--type",
            "user",
            "--name",
            "json-user",
        ],
    )
    assert result.exit_code == 0
    assert '"actor_set"' in result.output
    assert '"json-user"' in result.output


# specmason: req=REQ-0002 ac=AC-0013
# specmason: req=REQ-0002 ac=AC-0014
# specmason: req=REQ-0002 ac=AC-0015
def test_cli_actor_clear(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "actor",
            "set",
            "--type",
            "agent",
            "--name",
            "will-clear",
        ],
    )
    result = runner.invoke(app, ["--root", str(tmp_path), "actor", "clear"])
    assert result.exit_code == 0
    assert "Actor cleared." in result.output
    assert load_actor_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0013
# specmason: req=REQ-0002 ac=AC-0014
def test_cli_actor_clear_empty(tmp_path: Path) -> None:
    _init_project(tmp_path)
    result = runner.invoke(app, ["--root", str(tmp_path), "actor", "clear"])
    assert result.exit_code == 0
    assert "No stored actor to clear." in result.output


# specmason: req=REQ-0002 ac=AC-0013
# specmason: req=REQ-0002 ac=AC-0015
def test_cli_actor_clear_json(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "actor",
            "set",
            "--type",
            "agent",
            "--name",
            "will-clear",
        ],
    )
    result = runner.invoke(
        app,
        [
            "--json",
            "--root",
            str(tmp_path),
            "actor",
            "clear",
        ],
    )
    assert result.exit_code == 0
    assert '"actor_clear"' in result.output


# specmason: req=REQ-0002 ac=AC-0020
# specmason: req=REQ-0002 ac=AC-0021
def test_cli_harness_set(tmp_path: Path) -> None:
    _init_project(tmp_path)
    result = runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "harness",
            "set",
            "--name",
            "cli-harness",
            "--kind",
            "agent_harness",
        ],
    )
    assert result.exit_code == 0
    assert "Harness set: cli-harness (agent_harness)" in result.output

    state = load_harness_state(tmp_path)
    assert state is not None
    assert state.name == "cli-harness"


# specmason: req=REQ-0002 ac=AC-0020
# specmason: req=REQ-0002 ac=AC-0021
def test_cli_harness_set_json(tmp_path: Path) -> None:
    _init_project(tmp_path)
    result = runner.invoke(
        app,
        [
            "--json",
            "--root",
            str(tmp_path),
            "harness",
            "set",
            "--name",
            "json-harness",
        ],
    )
    assert result.exit_code == 0
    assert '"harness_set"' in result.output
    assert '"json-harness"' in result.output


# specmason: req=REQ-0002 ac=AC-0018
# specmason: req=REQ-0002 ac=AC-0019
def test_cli_harness_clear(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "harness",
            "set",
            "--name",
            "will-clear",
        ],
    )
    result = runner.invoke(app, ["--root", str(tmp_path), "harness", "clear"])
    assert result.exit_code == 0
    assert "Harness cleared." in result.output
    assert load_harness_state(tmp_path) is None


# specmason: req=REQ-0002 ac=AC-0018
# specmason: req=REQ-0002 ac=AC-0019
def test_cli_harness_clear_empty(tmp_path: Path) -> None:
    _init_project(tmp_path)
    result = runner.invoke(app, ["--root", str(tmp_path), "harness", "clear"])
    assert result.exit_code == 0
    assert "No stored harness to clear." in result.output


# specmason: req=REQ-0002 ac=AC-0023
def test_cli_whoami_uses_stored(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "actor",
            "set",
            "--type",
            "agent",
            "--name",
            "stored-whoami",
        ],
    )
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "harness",
            "set",
            "--name",
            "stored-harness-whoami",
        ],
    )

    result = runner.invoke(app, ["--root", str(tmp_path), "actor", "whoami"])
    assert result.exit_code == 0
    assert "stored-whoami" in result.output
    assert "stored-harness-whoami" in result.output


# specmason: req=REQ-0002 ac=AC-0022
def test_cli_whoami_json_uses_stored(tmp_path: Path) -> None:
    _init_project(tmp_path)
    runner.invoke(
        app,
        [
            "--root",
            str(tmp_path),
            "actor",
            "set",
            "--type",
            "agent",
            "--name",
            "json-whoami",
        ],
    )

    result = runner.invoke(
        app,
        [
            "--json",
            "--root",
            str(tmp_path),
            "actor",
            "whoami",
        ],
    )
    assert result.exit_code == 0
    assert '"json-whoami"' in result.output


# --- Model serialization tests ---


# specmason: req=REQ-0002 ac=AC-0009
# specmason: req=REQ-0002 ac=AC-0026
# specmason: req=REQ-0002 ac=AC-0027
def test_active_actor_state_from_dict_rejects_bad_type() -> None:
    import pytest

    with pytest.raises(LaunchError):
        ActiveActorState.from_dict({"object_type": "wrong", "schema_version": 1})


# specmason: req=REQ-0002 ac=AC-0024
def test_active_harness_state_from_dict_rejects_bad_type() -> None:
    import pytest

    with pytest.raises(LaunchError):
        ActiveHarnessState.from_dict({"object_type": "wrong", "schema_version": 1})


# --- Helpers ---


class _env_vars:
    """Context manager to temporarily set environment variables."""

    def __init__(self, env: dict[str, str]) -> None:
        self.env = env
        self._old: dict[str, str | None] = {}

    def __enter__(self) -> None:
        for k, v in self.env.items():
            self._old[k] = os.environ.get(k)
            os.environ[k] = v

    def __exit__(self, *args: object) -> None:
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_resolve_harness_detects_pi_session(tmp_path: Path) -> None:
    _init_project(tmp_path)
    with _env_vars({"PI_VERSION": "0.1", "PI_SESSION_ID": "pi-session"}):
        harness = resolve_harness(workspace_root=tmp_path, cwd=tmp_path)
    assert harness.name == "pi"
    assert harness.kind == "agent_harness"
    assert harness.session_id == "pi-session"


def test_detected_codex_does_not_inherit_stale_pi_state(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_actor_state(
        tmp_path,
        ActiveActorState(
            actor_type="agent", actor_name="pi-reviewer", tool="pi", session_id="pi-a"
        ),
    )
    save_harness_state(
        tmp_path,
        ActiveHarnessState(name="pi", kind="agent_harness", session_id="pi-a"),
    )
    with _env_vars({"CODEX_VERSION": "1", "TASKLEDGER_SESSION_ID": "codex-b"}):
        actor = resolve_actor(workspace_root=tmp_path)
        harness = resolve_harness(workspace_root=tmp_path, cwd=tmp_path)
    assert actor.actor_name == "codex"
    assert actor.session_id == "codex-b"
    assert harness.name == "codex"
    assert harness.session_id == "codex-b"


def test_stored_pi_state_is_used_when_no_live_harness(tmp_path: Path) -> None:
    _init_project(tmp_path)
    save_harness_state(
        tmp_path,
        ActiveHarnessState(name="pi", kind="agent_harness", session_id="pi-a"),
    )
    with _env_vars({"PI_VERSION": "", "CODEX_VERSION": "", "OPENCODE_VERSION": ""}):
        harness = resolve_harness(workspace_root=tmp_path, cwd=tmp_path)
    assert harness.name == "pi"
    assert harness.session_id == "pi-a"


def test_resolve_harness_detects_github_actions(tmp_path: Path) -> None:
    _init_project(tmp_path)
    with _env_vars({"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "run-123"}):
        harness = resolve_harness(workspace_root=tmp_path, cwd=tmp_path)
    assert harness.name == "github-actions"
    assert harness.kind == "ci"
    assert harness.session_id == "run-123"


@pytest.mark.parametrize(
    ("command", "storage_function"),
    [
        (("actor", "set", "--type", "agent", "--name", "broken"), "save_actor_state"),
        (("actor", "clear"), "clear_actor_state"),
        (("harness", "set", "--name", "broken"), "save_harness_state"),
        (("harness", "clear"), "clear_harness_state"),
    ],
)
def test_cli_identity_mutation_launch_errors_use_standard_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: tuple[str, ...],
    storage_function: str,
) -> None:
    _init_project(tmp_path)

    def fail_storage(*_args: object, **_kwargs: object) -> None:
        raise LaunchError(
            "TASKLEDGER_STORAGE_BINDING_INVALID: cache is unavailable",
            remediation=["Run `taskledger init`."],
        )

    monkeypatch.setattr(cli_actor, storage_function, fail_storage)
    result = runner.invoke(
        app,
        ["--json", "--root", str(tmp_path), *command],
    )

    assert result.exit_code == 4
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "TASKLEDGER_STORAGE_BINDING_INVALID"
    assert "Run `taskledger init`." in payload["error"]["remediation"]
    assert "Traceback" not in result.output


def test_cli_unsafe_local_state_error_is_structured_without_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    _init_project(tmp_path)
    from taskledger.storage.project_context import load_project_context

    context = load_project_context(tmp_path)
    marker = context.paths.logs_root / ".ledger-project.toml"
    marker.unlink()
    unknown = context.paths.logs_root / "unknown.txt"
    unknown.write_text("preserve me\n", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "--json",
            "--root",
            str(tmp_path),
            "harness",
            "set",
            "--name",
            "pi",
        ],
    )

    assert result.exit_code == 4
    assert "Traceback" not in result.output
    payload = json.loads(result.output)
    error = payload["error"]
    assert error["code"] == "TASKLEDGER_LOCAL_STATE_RECOVERY_UNSAFE"
    assert error["details"]["mount"] == "logs"
    assert error["details"]["reason"] == "non_empty_unbound"
    assert error["remediation"]
    assert unknown.read_text(encoding="utf-8") == "preserve me\n"
    assert not marker.exists()
