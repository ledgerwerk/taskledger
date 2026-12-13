from __future__ import annotations

import json

from taskledger.domain.models import PlanRecord
from taskledger.storage.common import content_hash as lc_content_hash


def approved_plan_content_hash(plan: PlanRecord) -> str:
    """Hash the approved plan content using canonical JSON encoding.

    Effects:
    pure
    """
    payload = {
        "body": plan.body,
        "goal": plan.goal,
        "files": list(plan.files),
        "test_commands": list(plan.test_commands),
        "expected_outputs": list(plan.expected_outputs),
        "criteria": [item.to_dict() for item in plan.criteria],
        "todos": [item.to_dict() for item in plan.todos],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))

    result = lc_content_hash(canonical)
    assert result is not None
    return result


__all__ = ["approved_plan_content_hash"]
