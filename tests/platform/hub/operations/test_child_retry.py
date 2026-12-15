"""U-HUB-operations (the owner's order of 2026-12-15): a subagent a device refused for lack of capacity gets a next
attempt on another device, and its parent's device learns of it (`agent_hub.sessions.child_retry`).

The scene has two org devices assigned to the workgroup: `device` (the parent's) and `other_device`. A child starts on
its parent's device (the switch `AGENT_HUB_CAPACITY_MOVE` stays off: the retry does not depend on it) and that device
refuses it `capacity_exhausted`. Every device state and hint is checked against the contracts by the test clients.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.device.features import SUBAGENT_RETRY
from agent_hub.operations import placement
from agent_hub.scheduler import jobs, settings
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import hints

SUBAGENT = "subagent.request"
BUDGET = 65536


def _room(ops: Ops, device: Actor, children: float) -> None:
    """The device reports the free RAM of `children` children (`agent_hub.operations.placement.CHILD_MIB` each)."""
    ops.desk.set_capacity(
        device,
        {**CAPACITY, "vm_memory_budget_mib": BUDGET, "memory_free_mib": int(children * placement.CHILD_MIB)},
    )


def _announce(ops: Ops, *devices: Actor) -> None:
    for device in devices:
        ops.desk.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", SUBAGENT_RETRY, device.id
        )


def _child(ops: Ops) -> tuple[str, str, str, str]:
    """A task with a working parent on `device` and its child there: task, parent, request, child."""
    task, parent = ops.session()
    operation, answer = ops.decide(parent, SUBAGENT)
    child = str(answer["child_session_id"])
    ops.scene.sessions[child] = (task, ops.desk.wg)
    return task, parent, operation, child


def _refuse(ops: Ops, child: str, device: Actor | None = None) -> None:
    ops.desk.walk(child, "vm_assigning", device=device)
    ops.desk.transition(child, "failed", "capacity_exhausted", device=device)


def _attempts(ops: Ops, first: str) -> list[tuple[str, str, str | None, str | None, Any]]:
    """`(session, state, device, first transition reason, not_before)` of the attempts of the chain of `first`."""
    return [
        (str(row[0]), row[1], None if row[2] is None else str(row[2]), row[3], row[4])
        for row in ops.desk.rows(
            "SELECT s.id, s.state, s.device_id, (SELECT t.reason FROM hub.session_transition t"
            " WHERE t.session_id = s.id AND t.seq = 1), s.not_before FROM hub.session s WHERE s.retry_of = %s"
            " ORDER BY s.created_at, s.id",
            first,
        )
    ]


def _state(ops: Ops, device: Actor) -> dict[str, Any]:
    response = ops.fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_a_refused_child_gets_an_attempt_on_another_device(ops: Ops, published: MemoryPublisher) -> None:
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, parent, operation, child = _child(ops)
    published.clear()
    _refuse(ops, child)
    found = _attempts(ops, child)
    assert [(state, device, reason, hold) for _id, state, device, reason, hold in found] == [
        ("requested", other.id, "capacity_exhausted", None)
    ]
    attempt = found[0][0]
    assert ops.desk.rows(
        "SELECT parent_session_id::text, origin_operation_id::text, depth FROM hub.session WHERE id = %s", attempt
    ) == [(parent, operation, 1)]
    # the request is the attempt's first instruction, routed through the hub (ADR-631 section 7)
    assert ops.desk.rows("SELECT session_id::text FROM hub.child_prompt WHERE operation_id = %s", operation) == [
        (attempt,)
    ]
    assert hints(published, other, "session.start") == [{"type": "session.start", "session_id": attempt}]
    assert hints(published, ops.device, "reconcile") != []
    # the parent's device sees the attempt with the chain and the request
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert (listed[attempt]["retry_of"], listed[attempt]["operation_id"]) == (child, operation)
    assert listed[attempt]["parent_session_id"] == parent
    # the attempt's device starts it as a child of a parent elsewhere, naming the first child of the chain
    placed = {item["session_id"]: item for item in _state(ops, other)["sessions"]}
    assert placed[attempt]["parent_elsewhere"] is True
    assert placed[attempt]["retry_of"] == child
    assert [entry["operation_id"] for entry in placed[attempt]["child_prompts"]] == [operation]
    # the refused child stays failed with its reason; the audit names the hub's attempt with its reason
    assert ops.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [
        ("failed", "capacity_exhausted")
    ]
    assert ops.desk.rows(
        "SELECT actor_kind, detail->>'reason' FROM hub.audit WHERE action = 'session.requested' AND session_id = %s",
        attempt,
    ) == [("hub", "capacity_exhausted")]


def test_an_older_runner_keeps_the_refusal_as_the_childs_end(ops: Ops) -> None:
    other = ops.scene.other_device
    _announce(ops, other)  # only the parent's device decides
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    assert _attempts(ops, child) == []
    assert "retry_of" not in str(_state(ops, ops.device)["remote_children"])


def test_an_attempt_goes_only_to_a_device_that_follows_the_chain(ops: Ops) -> None:
    other = ops.scene.other_device
    _announce(ops, ops.device)  # the other device runs an older runner
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    assert [(state, device) for _id, state, device, _reason, _hold in _attempts(ops, child)] == [("requested", None)]


def test_without_another_device_the_attempt_waits_and_never_goes_to_the_parents_device(ops: Ops) -> None:
    """The refusing device counts as full until its next heartbeat; the parent's device takes no attempt at all (its
    runner starts only the children it requested itself): the attempt waits, listed to the parent's device with the
    reason, and the sweep places it only on another device."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    ops.desk.offline(other)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    found = _attempts(ops, child)
    assert [(state, device, reason) for _id, state, device, reason, _hold in found] == [
        ("requested", None, "capacity_exhausted")
    ]
    attempt = found[0][0]
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert (listed[attempt]["state"], listed[attempt]["reason"]) == ("requested", "capacity_exhausted")
    ops.hub.clock.advance(1)
    ops.desk.online(ops.device, CAPACITY)  # its next heartbeat: free again, but the parent's device
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", attempt) == [(None,)]
    ops.desk.online(other, CAPACITY)  # another device comes back
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(other.id,)]


def test_attempts_at_the_limit_wait_for_the_hold(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never endlessly fast: from `AGENT_HUB_CAPACITY_REFUSALS` attempts of one chain on, the next attempt waits for
    `AGENT_HUB_REFUSAL_HOLD_SECONDS`, as for a main session."""
    monkeypatch.setattr(settings, "capacity_refusals", lambda: 2)
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    first_attempt = _attempts(ops, child)[0][0]
    ops.scene.sessions[first_attempt] = ops.scene.sessions[child]
    ops.hub.clock.advance(1)
    _refuse(ops, first_attempt, device=other)
    found = _attempts(ops, child)
    assert len(found) == 2
    _id, state, device, reason, hold = found[1]
    assert (state, device, reason) == ("requested", None, "capacity_exhausted")
    assert hold is not None


def test_a_child_that_worked_gets_no_attempt(ops: Ops) -> None:
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    ops.desk.walk(child, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "working")
    ops.desk.transition(child, "failed", "capacity_exhausted")
    assert _attempts(ops, child) == []
