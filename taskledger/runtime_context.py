"""Shared typing contract for command-scoped runtime context."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class CommandRuntime(Protocol):
    """Minimal runtime context passed through command service entrypoints.

    Effects:
    pure
    """

    workspace_root: Path
