"""U-HUB-operations (ADR-5798): the earlier compaction of a subagent. It follows the choice of its task unless its order
names its own, also below an orchestrator; the registration answer names the number only to a runner that asked for it,
and the device state names the same one afterwards."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.sessions.compaction import EARLY_COMPACTION_TOKENS
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.sessions.test_device_state import state

SUBAGENT = "subagent.request"
ROWS = [
    # the choice of the task, the order, and at how many tokens the child compacts
    (True, "task", EARLY_COMPACTION_TOKENS, None),
    (False, "task", None, None),
    (True, "off", None, False),
    (False, "on", EARLY_COMPACTION_TOKENS, True),
]


def _child(ops: Ops, operation: str) -> tuple[Any, ...]:
    [row] = ops.desk.rows(
        "SELECT id::text, early_compaction FROM hub.session WHERE origin_operation_id = %s", operation
    )
    return tuple(row)


@pytest.mark.parametrize("handling", ["session", "orchestrator"])
@pytest.mark.parametrize(("chosen", "order", "tokens", "stored"), ROWS)
def test_a_subagent_follows_its_task_unless_its_order_names_its_own(
    ops: Ops, *, handling: str, chosen: bool, order: str, tokens: int | None, stored: bool | None
) -> None:
    task, parent = ops.session()
    ops.desk.execute("UPDATE hub.task SET early_compaction = %s, handling = %s WHERE id = %s", chosen, handling, task)
    body = {**ops.request(parent, SUBAGENT), "child_compaction": order}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["state"] == "accepted"
    child, kept = _child(ops, body["operation_id"])
    assert (kept, answer.get("child_compact_tokens")) == (stored, tokens)
    assert answer.get("child_compact_tokens", 0) is not None  # left out, never null
    listed = {item["session_id"]: item.get("compact_tokens") for item in state(ops.fleet, ops.device)["sessions"]}
    assert listed[child] == tokens
    # the main session of the orchestrator stays late, whatever its task chose
    assert listed[parent] == (EARLY_COMPACTION_TOKENS if chosen and handling == "session" else None)


def test_an_older_runner_gets_no_field_it_would_refuse(ops: Ops) -> None:
    _task, parent = ops.session()
    operation, answer = ops.decide(parent, SUBAGENT)
    assert answer["state"] == "accepted"
    assert "child_compact_tokens" not in answer
    assert _child(ops, operation)[1] is None


def test_only_a_subagent_is_asked_about(ops: Ops) -> None:
    _task, parent = ops.session()
    body = {**ops.request(parent, "task.set_title"), "child_compaction": "task"}
    response = ops.register(body, extensions={"contract": False})
    assert "child_compact_tokens" not in response.json()
