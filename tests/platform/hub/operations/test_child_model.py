"""U-HUB-operations (ADR-641 section 2 as amended 2026-12-12): a subagent of a task whose model is chosen never starts
on a device that does not run the model, and a subagent of a parent on such a device is refused.

The scene: the parent's main session works on `device` (OLD: it has not announced `task.model`, it started there before
the owner chose the task's model and keeps running, ADR-791); `other_device` (NEW) announced `task.model` unless a test
says otherwise. Each subagent is requested through the real registration (`POST /v1/device/operations`): while the
parent runs on OLD the request is `denied` with
`model_not_allowed` and no child exists - also while NEW runs the model and has room, because OLD's runner predates the
remote children of ADR-631 section 7 and its decision parser takes a denied answer only with `state`, `replayed` and
`error_code`. A task without a model keeps its child on the parent's device as before, and a parent on a device that
runs the model keeps the rules of ADR-631 section 7.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.operations import placement
from agent_hub.operations.register import CHILD_MODEL_REFUSAL
from agent_hub.scheduler import load
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_runner.operations.extensions import OPERATION_ERROR_CODES
from agent_runner.operations.register import parse_decision
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.operations.support import CHILD_NEED, Ops
from tests.platform.hub.orgs.support import Actor

SUBAGENT = "subagent.request"
OPUS = "claude-opus-4-8"
BUDGET = 65536
ROOT = Path(__file__).resolve().parents[4]
DENIED_FIELDS_641 = frozenset({"state", "replayed", "error_code"})
"""The fields the decision parser of a runner without `task.model` takes in a denied answer: `parse_decision` of
`src/agent_runner/operations/register.py` at the commit of pull request #641 (1b47b4cbe) refuses every other field of
a decision that is not `accepted` or `duplicate`, and every code outside its copy of the closed list."""


def _room(ops: Ops, device: Actor, *, children: float = 3) -> None:
    """The device has the free RAM of `children` children and no capacity warning."""
    ops.desk.set_capacity(
        device, {**CAPACITY, "vm_memory_budget_mib": BUDGET, "memory_free_mib": int(children * CHILD_NEED)}
    )


def _announce(ops: Ops, device: Actor, on: bool = True) -> None:
    found = ["task.model", "capacity.move"] if on else ["capacity.move"]  # every runner of the scene takes moves
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", found, device.id)


def _choose_model(ops: Ops, task: str) -> None:
    """The owner chooses the task's model after its main session started (PUT /v1/tasks/{task}/model)."""
    response = ops.desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": OPUS})
    assert response.status_code == 200, response.text


def _parent_on_old(ops: Ops, *, model: bool = True) -> tuple[str, str]:
    """A task whose main session works on OLD, both devices with room, NEW the busier one; its model chosen
    afterwards."""
    old, new = ops.device, ops.scene.other_device
    _announce(ops, old, on=False)
    _announce(ops, new)
    _room(ops, old)
    _room(ops, new)
    ops.desk.measure(old, 1, 1)
    ops.desk.measure(new, 90, 20)
    task, parent = ops.session()
    ops.occupy(new, 2)  # NEW is also the more occupied one (ADR-1452)
    if model:
        _choose_model(ops, task)
    return task, parent


def _children(ops: Ops, operation: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT device_id::text FROM hub.session WHERE origin_operation_id = %s", operation
    )
    return found


def _assert_refused(ops: Ops, operation: str, answer: dict[str, Any]) -> None:
    """Denied with `model_not_allowed`, no child anywhere, and an answer the parent's older runner reads."""
    assert ops.operation(operation)[:2] == ("denied", CHILD_MODEL_REFUSAL)
    assert (answer["state"], answer["error_code"]) == ("denied", CHILD_MODEL_REFUSAL)
    assert set(answer) <= DENIED_FIELDS_641
    parse_decision(answer)  # today's parser as well
    assert _children(ops, operation) == []


def test_a_subagent_of_a_parent_on_an_outdated_device_is_refused(ops: Ops) -> None:
    """The parent works on OLD; NEW runs the model, has room and is the only other device: the request is refused, no
    child is created - neither on OLD nor on NEW (OLD's runner would never learn of a child placed elsewhere)."""
    _task, parent = _parent_on_old(ops)
    operation, answer = ops.decide(parent, SUBAGENT)
    _assert_refused(ops, operation, answer)
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE parent_session_id IS NOT NULL") == [(0,)]
    # without a device that runs the model, or without room there, the same
    _announce(ops, ops.scene.other_device, on=False)
    again, answer = ops.decide(parent, SUBAGENT)
    _assert_refused(ops, again, answer)
    _announce(ops, ops.scene.other_device)
    _room(ops, ops.scene.other_device, children=0.5)
    third, answer = ops.decide(parent, SUBAGENT)
    _assert_refused(ops, third, answer)


def test_a_subagent_of_a_parent_on_an_outdated_device_is_refused_until_it_is_updated(ops: Ops) -> None:
    """The refusal lasts while OLD has not announced `task.model`: once it is updated the child starts there again,
    and once the model is cleared as well."""
    task, parent = _parent_on_old(ops)
    refused, answer = ops.decide(parent, SUBAGENT)
    _assert_refused(ops, refused, answer)
    _announce(ops, ops.device)
    updated, _answer = ops.decide(parent, SUBAGENT)
    assert ops.state(updated) == "accepted"
    assert _children(ops, updated) == [(ops.device.id,)]
    _announce(ops, ops.device, on=False)
    response = ops.desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": None})
    assert response.status_code == 200, response.text
    cleared, _answer = ops.decide(parent, SUBAGENT)
    assert ops.state(cleared) == "accepted"
    assert _children(ops, cleared) == [(ops.device.id,)]


def test_a_child_bound_to_its_parent_is_refused(ops: Ops) -> None:
    """A child of a test workgroup shares its parent's VM and never leaves its device (ADR-112): with the task's model
    and the parent on OLD, the request is refused as well."""
    _task, parent = _parent_on_old(ops)
    ops.desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, now())",
        ops.desk.wg,
        ops.desk.scene.admin.id,
    )
    operation, answer = ops.decide(parent, SUBAGENT)
    _assert_refused(ops, operation, answer)


@pytest.mark.parametrize("anywhere", [True, False], ids=["on", "off"])
def test_the_placement_answers_no_device_for_an_outdated_parent(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """`placement.device_for` answers None whenever the parent's device does not run the task's model, also for a
    child bound to its parent and while another device runs the model and has room; it never places such a child -
    with the hub switch `child_anywhere` on (`placement._by_order`) and off (`placement._beside_parent`)."""
    monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
    task, _parent = _parent_on_old(ops)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        assert placement.outdated_parent(connection, row, UUID(ops.device.id))
        assert placement.device_for(connection, row, UUID(ops.device.id), now, 30) is None
        connection.execute(
            "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, now())",
            (ops.desk.wg, ops.desk.scene.admin.id),
        )
        assert placement.device_for(connection, row, UUID(ops.device.id), now, 30) is None
        # the parent's device runs the model: a bound child stays with its parent
        assert not placement.outdated_parent(connection, row, UUID(ops.scene.other_device.id))
        other = UUID(ops.scene.other_device.id)
        assert placement.device_for(connection, row, other, now, 30) == other
        connection.rollback()


def test_the_refusal_is_an_answer_the_parents_older_runner_reads() -> None:
    """The denied answer carries `state` and `error_code` alone, with a code of the closed list: the decision parser of
    a runner without `task.model` (#641, `DENIED_FIELDS_641`) reads it, and so does today's."""
    answer = {"state": "denied", "error_code": CHILD_MODEL_REFUSAL}
    assert set(answer) <= DENIED_FIELDS_641
    assert CHILD_MODEL_REFUSAL in OPERATION_ERROR_CODES
    enum = json.loads((ROOT / "contracts" / "enums" / "operation-error-codes.json").read_text(encoding="utf-8"))
    assert CHILD_MODEL_REFUSAL in enum["codes"]
    decision = parse_decision(answer)
    assert (decision.state, decision.error_code) == ("denied", CHILD_MODEL_REFUSAL)
    with pytest.raises(ValueError, match="decision"):
        parse_decision({**answer, "child_elsewhere": True})


def _ended(ops: Ops, session: str) -> tuple[Any, ...]:
    """The session's state and the reason of its newest transition."""
    rows = ops.desk.rows(
        "SELECT s.state, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id ORDER BY t.seq DESC"
        " LIMIT 1) FROM hub.session s WHERE s.id = %s",
        session,
    )
    return tuple(rows[0])


def test_choosing_the_model_ends_a_child_still_waiting_to_start_on_an_outdated_device(ops: Ops) -> None:
    """Two children accepted on OLD before the model is chosen: the one still `requested` is ended `model_outdated` by
    the choice and nothing continues it (no new session), the one that started keeps running, and so does the parent;
    the parent's next subagent is refused by the rule of the registration."""
    task, parent = _parent_on_old(ops, model=False)
    waiting_op, waiting_answer = ops.decide(parent, SUBAGENT)
    started_op, started_answer = ops.decide(parent, SUBAGENT)
    waiting, started = waiting_answer["child_session_id"], started_answer["child_session_id"]
    assert _children(ops, waiting_op) == _children(ops, started_op) == [(ops.device.id,)]
    ops.outbox.ok(ops.outbox.transition(ops.outbox.position() + 1, started, "vm_assigning"))
    before = ops.desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task)
    _choose_model(ops, task)
    assert _ended(ops, waiting) == ("failed", "model_outdated")
    assert _ended(ops, started)[0] == "vm_assigning"
    assert _ended(ops, parent)[0] == "working"
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == before
    refused, answer = ops.decide(parent, SUBAGENT)
    _assert_refused(ops, refused, answer)


def test_choosing_the_model_keeps_a_waiting_child_on_a_device_that_runs_it(ops: Ops) -> None:
    """A child still `requested` on a device that announced `task.model` is not ended by the choice. Both devices
    announce it: the order of every candidate decides where the child waits (rule E-92), not its parent's location."""
    task, parent = ops.session()
    _announce(ops, ops.device)
    _announce(ops, ops.scene.other_device)
    _operation, answer = ops.decide(parent, SUBAGENT)
    _choose_model(ops, task)
    assert _ended(ops, answer["child_session_id"])[0] == "requested"


def test_a_child_of_a_task_without_a_model_stays_with_its_parent(ops: Ops) -> None:
    """Without a chosen model nothing changes: the parent's device OLD has room and is not strained, so the child
    starts there."""
    _task, parent = _parent_on_old(ops, model=False)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    assert _children(ops, operation) == [(ops.device.id,)]
    assert "child_elsewhere" not in answer


def test_a_child_of_a_parent_on_a_device_that_runs_the_model_stays_there(ops: Ops) -> None:
    """The parent's device runs the model and has room for a child: the child starts there; the other device does not
    run the model, so it is no candidate. Without room on the parent's device no device is named (rule E-92)."""
    task, parent = ops.session()
    _announce(ops, ops.device)
    _choose_model(ops, task)
    _room(ops, ops.device)
    operation, _answer = ops.decide(parent, SUBAGENT)
    assert _children(ops, operation) == [(ops.device.id,)]
    _room(ops, ops.device, children=0.5)
    ops.unawaited()
    operation, _answer = ops.decide(parent, SUBAGENT)
    assert _children(ops, operation) == [(None,)]


def test_a_full_parent_device_sends_the_child_to_the_device_with_the_model(ops: Ops) -> None:
    """ADR-631 section 7 with the task's model: the parent's device runs the model but is full; of the two devices with
    room the idler one does not run the model, so the child goes to the one that does (`operations.placement.device_for`
    with `load.for_model`; no gate since ADR-1284)."""
    world = ops.desk.scene.world
    third = world.device()
    world.join(ops.desk.scene.draft, third, wgs={ops.desk.wg: "device"})
    ops.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", ops.desk.org, third.id)
    ops.desk.online(third)
    task, parent = ops.session()
    _announce(ops, ops.device)
    _announce(ops, ops.scene.other_device)
    _announce(ops, third, on=False)
    _choose_model(ops, task)
    _room(ops, ops.device, children=0.5)  # full: no room for a child
    _room(ops, ops.scene.other_device)
    _room(ops, third)
    ops.desk.measure(third, 1, 1)  # the idlest, without the model
    ops.desk.measure(ops.scene.other_device, 80, 20)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert _children(ops, operation) == [(ops.scene.other_device.id,)]
    assert answer.get("child_elsewhere") is True


@pytest.mark.parametrize("profile", [None, "development", "review"])
def test_a_subagents_model_outside_the_catalog_is_refused_by_the_hub(ops: Ops, profile: str | None) -> None:
    """Check H4b (ADR-1882 amendment of 2026-12-22): the device judges no subagent's model, so the hub's registration
    refuses, for a task without a pin, a model no access kind of the catalog offers - `model_not_allowed`, under every
    profile, no child created - and accepts a model of the catalog (the pinned task:
    tests/platform/hub/models/test_review_child_runner_path.py)."""
    _task, parent = ops.session()
    for model, outcome in (("vendor/not-in-catalog", ("rejected", "model_not_allowed")), (OPUS, ("accepted", None))):
        body = {**ops.request(parent, SUBAGENT), "child_model": model}
        if profile is not None:
            body["child_profile"] = profile
        registered = ops.register(body)
        assert registered.status_code == 200, registered.text
        assert ops.operation(body["operation_id"])[:2] == outcome, model
        assert len(_children(ops, body["operation_id"])) == (outcome[0] == "accepted")


@pytest.mark.usefixtures("child_anywhere_off")
def test_choosing_the_model_keeps_a_waiting_child_on_a_device_that_runs_it_switch_off(ops: Ops) -> None:
    """A child still `requested` on a device that announced `task.model` is not ended by the choice."""
    task, parent = ops.session()
    _announce(ops, ops.device)
    _operation, answer = ops.decide(parent, SUBAGENT)
    _choose_model(ops, task)
    assert _ended(ops, answer["child_session_id"])[0] == "requested"


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_child_of_a_parent_on_a_device_that_runs_the_model_stays_there_switch_off(ops: Ops) -> None:
    """The parent's device runs the model and no device reports room for a child: the child starts there as before
    (`placement._beside_parent`: no candidate with room, so the parent's device). The parent's device states its free
    RAM below one child, so `Ops.register` gives it no room (`Ops.child_room`); the other device keeps its default."""
    task, parent = ops.session()
    _announce(ops, ops.device)
    _choose_model(ops, task)
    _room(ops, ops.device, children=0.5)
    ops.unawaited()
    operation, _answer = ops.decide(parent, SUBAGENT)
    assert _children(ops, operation) == [(ops.device.id,)]
