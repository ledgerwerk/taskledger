from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from check_architecture import ROOT, analyze


def inventory(root: Path, *, cycles: bool = False) -> dict[str, object]:
    report: dict[str, object] = {}
    for directory in ("taskledger", "tests"):
        files = {
            path.relative_to(root).as_posix(): len(
                path.read_text(encoding="utf-8").splitlines()
            )
            for path in sorted((root / directory).rglob("*.py"))
        }
        groups: Counter[str] = Counter()
        for path, lines in files.items():
            parts = path.split("/")
            groups[parts[1] if len(parts) > 2 else "(root)"] += lines
        report[directory] = {
            "files": len(files),
            "lines": sum(files.values()),
            "lines_by_top_level_group": dict(groups),
            "over_500_lines": {p: n for p, n in files.items() if n > 500},
            "over_1000_lines": {p: n for p, n in files.items() if n > 1000},
        }
    if cycles:
        architecture = analyze(root)
        report.update(
            (key, architecture[key])
            for key in ("multi_module_sccs", "eager_multi_module_sccs")
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report Taskledger Python source size."
    )
    parser.add_argument("--cycles", action="store_true", help="Include import SCCs.")
    args = parser.parse_args()
    print(json.dumps(inventory(ROOT, cycles=args.cycles), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
