from __future__ import annotations

from typing import Any, cast

from typer.testing import CliRunner


def make_runner() -> CliRunner:
    factory = cast(Any, CliRunner)
    try:
        return cast(CliRunner, factory(mix_stderr=False))
    except TypeError:
        return CliRunner()
