from __future__ import annotations


def _append_spec_review(lines: list[str]) -> None:
    lines.extend(
        [
            "## Spec Compliance Review",
            "",
            "- Check every acceptance criterion against the focused run evidence.",
            "- Call out deviations_from_plan.",
            "- Mark unclear items when evidence is missing.",
            "",
        ]
    )


def _append_code_quality_review(lines: list[str]) -> None:
    lines.extend(
        [
            "## Code Quality Review",
            "",
            "- Check correctness and maintainability risks.",
            "- Call out unsafe or brittle changes.",
            "- Check test coverage gaps.",
            "",
        ]
    )
