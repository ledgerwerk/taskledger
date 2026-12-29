from __future__ import annotations

import tomllib
from pathlib import Path

from taskledger.ids import next_project_id, slugify_project_ref
from taskledger.ledgercore_adapter.runtime import LEDGERCORE_REQUIREMENT


def test_ledgercore_requirement_matches_pyproject() -> None:
    pyproject = tomllib.loads(
        (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    dependencies = pyproject["project"]["dependencies"]
    assert f"ledgercore{LEDGERCORE_REQUIREMENT}" in dependencies


def test_taskledger_uses_ledgercore_id_facade() -> None:
    assert next_project_id("todo", ["todo-0001"]) == "todo-0002"
    assert slugify_project_ref("My Project!") == "my-project"
