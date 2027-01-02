"""U-HUB-operations (ADR-3028): a child goes into a running session VM of its workgroup and program first - its parent's
when it stays on the parent's device -, and only one that needs a new VM is booked on its device."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.operations import placement
from agent_hub.scheduler import jobs
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_child_retry import SUBAGENT, _announce, _attempts, _refuse, _room
from tests.platform.hub.operations.test_remote_children import _strained
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.scheduler.test_sessionvms import MIB, measure, sample


@pytest.fixture(params=["child_anywhere_on", "child_anywhere_off"])
def either(request: pytest.FixtureRequest) -> str:
    """Both decisions of a child's device: with the switch `child_anywhere` on and off."""
    if request.param == "child_anywhere_off":
        request.getfixturevalue("child_anywhere_off")
    return str(request.param)


def _vm(ops: Ops, device: Actor, *, free_mib: int = 6000) -> str:
    """A session VM without a session that runs for an hour and has `free_mib` available by its newest sample."""
    vm = str(ops.desk.full_vm(device))
    measure(ops.desk, device, vm, free_mib)
    return vm


def _parent(ops: Ops, *, free_mib: int = 6000) -> tuple[str, str]:
    """A working parent on `device` in a session VM with `free_mib` available: the parent and its VM."""
    _task, parent = ops.session()
    vm = _vm(ops, ops.device, free_mib=free_mib)
    ops.desk.execute(
        "UPDATE hub.session SET vm_id = %s, join_vm_id = NULL, placed_at = %s WHERE id = %s",
        vm,
        ops.hub.clock() - timedelta(hours=1),
        parent,
    )
    sample(ops.desk, ops.device, "session", parent, mem_used_bytes=400 * MIB)
    return parent, vm


def _row(ops: Ops, child: str) -> tuple[Any, ...]:
    """`(device, vm_id, join_vm_id)` of the child."""
    [row] = ops.desk.rows("SELECT device_id::text, vm_id, join_vm_id FROM hub.session WHERE id = %s", child)
    return tuple(row)


def _name(ops: Ops, child: str) -> str | None:
    """The VM the hub named for the child (`hub.session.named_vm_id`, rule E-113)."""
    [(found,)] = ops.desk.rows("SELECT named_vm_id FROM hub.session WHERE id = %s", child)
    return None if found is None else str(found)


def _booked(ops: Ops, device: Actor) -> int:
    with ops.hub.pool.connection() as connection:
        return placement.booked_mib(connection, device.id)


@pytest.mark.usefixtures("either")
def test_children_join_their_parents_vm_on_a_device_with_4_gib_free(ops: Ops) -> None:
    """The finding: the device's free RAM holds half a session VM. Every child joins the parent's VM as long as that one
    has room, although the other device could make a new one, and books nothing."""
    parent, vm = _parent(ops)
    _room(ops, ops.device, 0.5)
    _room(ops, ops.scene.other_device, 5)
    for _ in range(3):
        answer = ops.decide(parent, SUBAGENT)[1]
        assert "child_elsewhere" not in answer
        assert _row(ops, answer["child_session_id"]) == (ops.device.id, vm, vm)
    assert _booked(ops, ops.device) == 0


@pytest.mark.usefixtures("either")
def test_a_strained_parent_device_keeps_the_child_that_joins_a_vm_there(ops: Ops) -> None:
    """Work VMs wait in the queue of the parent's device, the other one is idle with room for a new VM. The child joins
    the parent's VM all the same; once that VM is full the strain sends it away as before."""
    parent, vm = _parent(ops)
    _strained(ops, ops.device, queued=2)
    _room(ops, ops.scene.other_device, 5)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert "child_elsewhere" not in answer
    assert _row(ops, answer["child_session_id"]) == (ops.device.id, vm, vm)
    measure(ops.desk, ops.device, vm, 2000)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert answer.get("child_elsewhere") is True
    assert _row(ops, answer["child_session_id"]) == (ops.scene.other_device.id, None, None)


@pytest.mark.usefixtures("either")
def test_a_child_joins_a_vm_elsewhere_before_a_new_one_beside_its_parent(ops: Ops) -> None:
    """The parent's VM is full: the running VM of the other device, which has 4 GiB free, comes before a new VM on the
    parent's device. Without room there as well the child gets a new VM where one fits, and that one is booked."""
    parent, _full = _parent(ops, free_mib=2100)
    other = ops.scene.other_device
    vm = _vm(ops, other)
    _room(ops, ops.device, 5)
    _room(ops, other, 0.5)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert answer.get("child_elsewhere") is True
    assert _row(ops, answer["child_session_id"]) == (other.id, None, vm)
    assert _booked(ops, other) == 0
    measure(ops.desk, other, vm, 2000)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert "child_elsewhere" not in answer
    assert _row(ops, answer["child_session_id"]) == (ops.device.id, None, None)
    assert _booked(ops, ops.device) == placement.CHILD_MIB


def test_an_attempt_after_a_refusal_joins_a_running_vm(ops: Ops) -> None:
    """`child_retry.start`: the attempt is named the VM it joins; the VM the refused child was named takes none now."""
    parent, vm = _parent(ops)
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, ops.device, 0.5)
    _room(ops, other, 0.5)
    child = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert _row(ops, child) == (ops.device.id, vm, vm)
    there = _vm(ops, other)
    _refuse(ops, child)
    [(attempt, _state, device, _reason, _hold)] = _attempts(ops, child)
    assert device == other.id
    assert _row(ops, attempt) == (other.id, None, there)
    assert _name(ops, attempt) == there
    assert _booked(ops, other) == 0


def test_a_waiting_child_is_placed_into_a_vm_that_has_room_again(ops: Ops) -> None:
    """The sweep (`child_retry.place`): no device has room for a new VM and no VM for a child, so it waits; once a
    running VM has room the child joins it."""
    parent, _full = _parent(ops, free_mib=2100)
    other = ops.scene.other_device
    vm = _vm(ops, other, free_mib=2000)
    _room(ops, ops.device, 0.5)
    _room(ops, other, 0.5)
    child = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert _row(ops, child) == (None, None, None)
    jobs.sweep(ops.hub.app.state.hub)
    assert _row(ops, child) == (None, None, None)
    assert _name(ops, child) is None  # a waiting child has no device and so no VM
    measure(ops.desk, other, vm, 6000)
    jobs.sweep(ops.hub.app.state.hub)
    assert _row(ops, child) == (other.id, None, vm)
    assert _name(ops, child) == vm
    assert _booked(ops, other) == 0


def test_an_attempt_and_a_placed_waiting_child_are_named_the_new_vm_they_need(ops: Ops) -> None:
    """Without a running VM to join, `child_retry.start` and `child_retry.place` store the ID of a new one."""
    parent, vm = _parent(ops)
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, ops.device, 0.5)
    _room(ops, other, 5)
    child = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    _refuse(ops, child)
    [(attempt, _state, device, _reason, _hold)] = _attempts(ops, child)
    assert (device, _row(ops, attempt)) == (other.id, (other.id, None, None))
    assert _name(ops, attempt) not in (None, vm)
    _room(ops, other, 0.5)
    measure(ops.desk, ops.device, vm, 2000)
    waiting = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert (_row(ops, waiting), _name(ops, waiting)) == ((None, None, None), None)
    _room(ops, ops.device, 5)
    jobs.sweep(ops.hub.app.state.hub)
    assert _row(ops, waiting) == (ops.device.id, None, None)
    assert _name(ops, waiting) not in (None, vm, _name(ops, attempt))
