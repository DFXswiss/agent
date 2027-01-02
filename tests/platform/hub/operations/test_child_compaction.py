"""U-HUB-operations (ADR-5798): the earlier compaction of a subagent. It follows the choice of its task unless its order
names its own, also below an orchestrator; the registration answer names the number only to a runner that asked for it,
and the device state names the same one afterwards."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.sessions.compaction import EARLY_COMPACTION_WINDOW
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_child_retry import _announce, _attempts, _refuse, _room
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.sessions.test_device_state import state

SUBAGENT = "subagent.request"
ROWS = [
    # the choice of the task, the order, and the number its program is given
    (True, "task", EARLY_COMPACTION_WINDOW, None),
    (False, "task", None, None),
    (True, "off", None, False),
    (False, "on", EARLY_COMPACTION_WINDOW, True),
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
    assert listed[parent] == (EARLY_COMPACTION_WINDOW if chosen and handling == "session" else None)


def _listed(ops: Ops, device: Actor) -> dict[str, int | None]:
    """`compact_tokens` of each session the device's state lists."""
    return {item["session_id"]: item.get("compact_tokens") for item in state(ops.fleet, device)["sessions"]}


@pytest.mark.parametrize(("chosen", "order", "tokens", "stored"), ROWS)
def test_the_next_attempt_of_a_refused_child_keeps_the_order(
    ops: Ops, *, chosen: bool, order: str, tokens: int | None, stored: bool | None
) -> None:
    """The device refuses the child before it worked, and the hub makes another attempt on another device
    (`agent_hub.sessions.child_retry`): the order of the request holds for it as well."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _room(ops, ops.device, 2)
    task, parent = ops.session()
    ops.occupy(other, 2)  # the parent's device is the less occupied (ADR-1452)
    ops.desk.execute("UPDATE hub.task SET early_compaction = %s WHERE id = %s", chosen, task)
    body = {**ops.request(parent, SUBAGENT), "child_compaction": order}
    answer = ops.register(body).json()
    child = str(answer["child_session_id"])
    assert answer.get("child_compact_tokens") == tokens
    ops.scene.sessions[child] = (task, ops.desk.wg)
    _refuse(ops, child)
    [(attempt, _state, device, _reason, _hold)] = _attempts(ops, child)
    assert device == other.id
    assert ops.desk.rows("SELECT early_compaction FROM hub.session WHERE id = %s", attempt) == [(stored,)]
    assert _listed(ops, other)[attempt] == tokens


@pytest.mark.parametrize(("chosen", "order", "tokens", "stored"), ROWS)
def test_a_child_on_another_device_gets_its_number_there(
    ops: Ops, *, chosen: bool, order: str, tokens: int | None, stored: bool | None
) -> None:
    """The requesting device starts nothing, so its answer names no number; the state of the child's device does."""
    other = ops.scene.other_device
    _room(ops, other, 3)
    _room(ops, ops.device, 0)
    task, parent = ops.session()
    ops.desk.execute("UPDATE hub.task SET early_compaction = %s WHERE id = %s", chosen, task)
    body = {**ops.request(parent, SUBAGENT), "child_compaction": order}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["child_elsewhere"] is True
    assert "child_compact_tokens" not in answer
    child, kept = _child(ops, body["operation_id"])
    assert kept == stored
    assert _listed(ops, other)[child] == tokens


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
