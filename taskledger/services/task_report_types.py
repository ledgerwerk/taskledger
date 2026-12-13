from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ReportFormat = Literal["markdown", "json"]
ReportPreset = Literal[
    "summary", "planning", "implementation", "validation", "full", "archive"
]


@dataclass(frozen=True)
class TaskReportOptions:
    """Selection and rendering options for a task report.

    Effects:
    pure
    """

    preset: ReportPreset = "full"
    sections: tuple[str, ...] = ()
    include_sections: tuple[str, ...] = ()
    exclude_sections: tuple[str, ...] = ()
    events_limit: int = 50
    command_log_limit: int = 100
    include_command_output: bool = False
    include_empty: bool = True
