"""U-HUB-operations (ADR-5798): the earlier compaction of a subagent. It follows the choice of its task unless its order
names its own, also below an orchestrator; the registration answer names the number only to a runner that asked for it,
and the device state names the same one afterwards."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents.combinations import RUNTIME_FEATURES
from agent_hub.device.features import CHILD_PROGRAM, MODEL_ACCESS_ORDER
from agent_hub.operations import register
from agent_hub.sessions.compaction import EARLY_COMPACTION_TOKENS, EARLY_COMPACTION_WINDOW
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


def _runs(ops: Ops, owner: psycopg.Connection[Any], task: str, program: str, family: str) -> None:
    """The task is one of the agent program `program`."""
    # the hub changes no task's combination (`task_combination_fixed`), so the database's owner clears it first
    owner.execute("DELETE FROM hub.task_combination WHERE task_id = %s", (task,))
    ops.desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, %s, %s, 'api_key', clock_timestamp())",
        task,
        program,
        family,
    )


def _announces(ops: Ops, program: str, *further: str) -> None:
    """The device runs the program and announces nothing else than `further`."""
    runs = [CHILD_PROGRAM, *filter(None, [RUNTIME_FEATURES.get(program)]), *further]
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", runs, ops.device.id)


def test_a_child_of_the_third_program_is_given_nothing(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """The program has no setting for it. The hub refuses a subagent of it before it has a child (ADR-1027 section 13),
    so the answer of its registration names no number, and the rule of the answer gives such a child none."""
    task, parent = ops.session()
    body = {**ops.request(parent, SUBAGENT), "child_compaction": "on"}
    child = ops.register(body).json()["child_session_id"]
    _runs(ops, owner, task, "antigravity-cli", "google")
    with ops.hub.pool.connection() as connection:
        assert register._child_compaction(connection, UUID(child), None) == {}
    _announces(ops, "antigravity-cli", MODEL_ACCESS_ORDER)
    answer = ops.register({**ops.request(parent, SUBAGENT), "child_compaction": "on"}).json()
    assert (answer["state"], answer["error_code"]) == ("rejected", "combination_unavailable")
    assert "child_compact_tokens" not in answer


@pytest.mark.parametrize("names_model", [True, False], ids=["child_model", "no-child_model"])
@pytest.mark.parametrize(
    ("program", "family", "tokens"),
    [("claude-code", "claude", EARLY_COMPACTION_WINDOW), ("codex-app-server", "openai", EARLY_COMPACTION_TOKENS)],
)
def test_the_answer_names_what_the_program_of_the_child_is_given(
    ops: Ops, owner: psycopg.Connection[Any], *, program: str, family: str, tokens: int, names_model: bool
) -> None:
    """The window for the first program and the trigger point for the second; the same for a runner that obeys no
    access order, whose answer names no `child_model`."""
    _announces(ops, program, *([MODEL_ACCESS_ORDER] * names_model))
    task, parent = ops.session()
    _runs(ops, owner, task, program, family)
    body = {**ops.request(parent, SUBAGENT), "child_compaction": "task"}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert (answer["state"], answer.get("child_elsewhere", False)) == ("accepted", False)
    assert (answer.get("child_program", {}).get("agent_program", "claude-code"), "child_model" in answer) == (
        program,
        names_model,
    )
    assert answer["child_compact_tokens"] == _listed(ops, ops.device)[answer["child_session_id"]] == tokens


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
