"""U-HUB-operations (ADR-641 section 2 as amended 2026-12-12): a subagent of a task whose model is chosen never starts
on a device that does not run the model.

The scene: the parent's main session works on `device` (OLD: it has not announced `task.model`, it started there before
the owner chose the task's model and keeps running, ADR-791); `other_device` (NEW) announced `task.model` unless a test
says otherwise. Each subagent is requested through the real registration (`POST /v1/device/operations`), with the hub
switch `AGENT_HUB_CAPACITY_MOVE` off and on: the child goes to NEW, or - with no device that runs the model and can take
it, or bound to its parent's device - the request is `denied` with `model_not_allowed` and no child exists; a task
without a model keeps its child on the parent's device as before.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from agent_hub.operations import placement
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor

SUBAGENT = "subagent.request"
OPUS = "claude-opus-4-8"
BUDGET = 65536


def _switch(ops: Ops, on: bool) -> None:
    state = ops.hub.app.state
    state.hub = replace(state.hub, config=replace(state.hub.config, capacity_move=on))


@pytest.fixture(params=[False, True], ids=["switch-off", "switch-on"])
def switch(ops: Ops, request: pytest.FixtureRequest) -> Iterator[bool]:
    """`AGENT_HUB_CAPACITY_MOVE` off and on: the model rule holds whatever the switch."""
    original = ops.hub.app.state.hub
    _switch(ops, bool(request.param))
    yield bool(request.param)
    ops.hub.app.state.hub = original


def _room(ops: Ops, device: Actor, *, children: float = 3) -> None:
    """The device has the free RAM of `children` children and no capacity warning."""
    ops.desk.set_capacity(
        device, {**CAPACITY, "vm_memory_budget_mib": BUDGET, "memory_free_mib": int(children * placement.CHILD_MIB)}
    )


def _announce(ops: Ops, device: Actor, on: bool = True) -> None:
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["task.model"] if on else [], device.id)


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
    if model:
        _choose_model(ops, task)
    return task, parent


def _children(ops: Ops, operation: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT device_id::text FROM hub.session WHERE origin_operation_id = %s", operation
    )
    return found


def test_a_child_of_a_task_with_a_model_starts_on_the_device_that_runs_it(ops: Ops, switch: bool) -> None:
    """The parent works on OLD; the child goes to NEW, never to OLD, with the switch off as well."""
    _task, parent = _parent_on_old(ops)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    assert _children(ops, operation) == [(ops.scene.other_device.id,)]
    assert answer.get("child_elsewhere") is True


def test_without_a_device_that_runs_the_model_the_request_is_denied(ops: Ops, switch: bool) -> None:
    """No device that runs the model can take the child: `denied` with `model_not_allowed`, no child, none on OLD."""
    _task, parent = _parent_on_old(ops)
    _announce(ops, ops.scene.other_device, on=False)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.operation(operation)[:2] == ("denied", "model_not_allowed")
    assert answer["state"] == "denied"
    assert "child_session_id" not in answer or answer["child_session_id"] is None
    assert _children(ops, operation) == []
    # NEW runs it but has no room: denied as well
    _announce(ops, ops.scene.other_device)
    _room(ops, ops.scene.other_device, children=0.5)
    again, _answer = ops.decide(parent, SUBAGENT)
    assert ops.operation(again)[:2] == ("denied", "model_not_allowed")
    assert _children(ops, again) == []


def test_a_child_bound_to_its_parent_is_denied(ops: Ops, switch: bool) -> None:
    """A child of a test workgroup shares its parent's VM and never leaves its device (ADR-112): with the task's model
    and the parent on OLD, the request is denied although NEW runs the model."""
    task, parent = _parent_on_old(ops)
    ops.desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, now())",
        ops.desk.wg,
        ops.desk.scene.admin.id,
    )
    operation, _answer = ops.decide(parent, SUBAGENT)
    assert ops.operation(operation)[:2] == ("denied", "model_not_allowed")
    assert _children(ops, operation) == []
    assert task


def test_a_child_of_a_task_without_a_model_stays_with_its_parent(ops: Ops) -> None:
    """Without a chosen model nothing changes: with the switch off the child starts on its parent's device, OLD."""
    _task, parent = _parent_on_old(ops, model=False)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    assert _children(ops, operation) == [(ops.device.id,)]
    assert "child_elsewhere" not in answer


def test_a_child_of_a_parent_on_a_device_that_runs_the_model_stays_there(ops: Ops) -> None:
    """The parent's device runs the model: with the switch off the child starts there as before."""
    task, parent = ops.session()
    _announce(ops, ops.device)
    _choose_model(ops, task)
    operation, _answer = ops.decide(parent, SUBAGENT)
    assert _children(ops, operation) == [(ops.device.id,)]


def test_with_the_switch_on_a_full_parent_device_sends_the_child_to_the_device_with_the_model(ops: Ops) -> None:
    """ADR-631 section 7 with the task's model: the parent's device runs the model but is full; of the two devices with
    room the idler one does not run the model, so the child goes to the one that does (`operations.placement.device_for`
    with `load.for_model`)."""
    original = ops.hub.app.state.hub
    _switch(ops, True)
    try:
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
        operation, _answer = ops.decide(parent, SUBAGENT)
        assert _children(ops, operation) == [(ops.scene.other_device.id,)]
    finally:
        ops.hub.app.state.hub = original
