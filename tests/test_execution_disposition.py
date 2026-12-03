import pytest

from taskledger.services.navigation import _finalize_next_action_payload


@pytest.mark.parametrize(
    ("action", "status", "expected"),
    [
        ("todo-work", "implementing", (True, False, False, False)),
        ("implement-finish", "implementing", (True, False, False, False)),
        ("validate", "implemented", (True, False, False, False)),
        ("validate-finish", "validating", (True, False, False, False)),
        ("plan-approve", "plan_review", (False, False, True, False)),
        ("question-answer", "planning", (False, False, True, False)),
        ("none", "done", (False, True, False, False)),
        ("none", "cancelled", (False, True, False, False)),
        ("archived", "done", (False, True, False, False)),
        ("repair-lock", "implementing", (False, False, False, True)),
    ],
)
def test_execution_disposition(action, status, expected):
    payload = _finalize_next_action_payload({"action": action, "status_stage": status})
    execution = payload["execution"]
    assert (
        tuple(
            execution[key]
            for key in (
                "continuation_required",
                "terminal",
                "requires_user_input",
                "blocked_external",
            )
        )
        == expected
    )


def test_foreign_lock_blocks_todo_work():
    payload = _finalize_next_action_payload(
        {
            "action": "todo-work",
            "status_stage": "implementing",
            "lock_status": {"classification": "active_other_actor"},
        }
    )
    assert payload["execution"]["blocked_external"] is True
    assert payload["execution"]["continuation_required"] is False


def test_validation_check_needs_actionable_item():
    payload = {"action": "validate-check", "status_stage": "validating"}
    assert (
        _finalize_next_action_payload(payload)["execution"]["blocked_external"] is True
    )
    payload["next_item"] = {"kind": "criterion"}
    assert (
        _finalize_next_action_payload(payload)["execution"]["continuation_required"]
        is True
    )


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"action": "todo-work", "status_stage": "implementing"}, "continue"),
        ({"action": "plan-approve", "status_stage": "plan_review"}, "user_input"),
        (
            {
                "action": "todo-work",
                "status_stage": "implementing",
                "lock_status": {"classification": "active_other_actor"},
            },
            "blocked",
        ),
        ({"action": "none", "status_stage": "done"}, "terminal"),
    ],
)
def test_execution_disposition_has_stable_enum(payload, expected):
    finalized = _finalize_next_action_payload(payload)
    assert finalized["execution"]["disposition"] == expected
