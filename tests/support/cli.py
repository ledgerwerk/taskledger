from __future__ import annotations

from typing import Any, cast

from click import unstyle
from typer.testing import CliRunner


def normalize_help_output(text: str) -> str:
    return " ".join(unstyle(text).split())


def make_runner() -> CliRunner:
    factory = cast(Any, CliRunner)
    try:
        return cast(CliRunner, factory(mix_stderr=False))
    except TypeError:
        return CliRunner()
