from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# specmason: req=REQ-0066 ac=AC-0749
def test_services_tasks_facade_has_been_removed() -> None:
    path = ROOT / "taskledger" / "services" / "tasks.py"
    assert not path.exists()
