from __future__ import annotations

from taskledger import api
from taskledger.command_inventory import COMMAND_DISPOSITIONS, COMMAND_METADATA


def test_beta_source_intelligence_surface_is_removed() -> None:
    removed = {"search", "grep", "symbols", "deps"}

    assert removed.isdisjoint(COMMAND_METADATA)
    assert all(COMMAND_DISPOSITIONS[name].action == "REMOVE" for name in removed)
    assert "search" not in api.__all__
