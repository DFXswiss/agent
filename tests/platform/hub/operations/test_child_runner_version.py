"""U-HUB-operations (KONZEPT E-89, ADR-1299): no child of a `subagent.request` starts on a parent device whose runner is
below the minimum runner version.

The scene of `test_child_model`: the parent's main session works on `device` (OLD), `other_device` (NEW) has room.
After the parent started, OLD's runner falls below the minimum (its version is unknown, a runner older than the rule).
When OLD's runner has not announced `capacity.move` (ADR-1284 decision 6) the child cannot go elsewhere and the request
is denied with `workvm_unavailable`; when it has, the child goes to NEW while NEW has room, and without room it waits
without a device (rule E-92: no full device is named); a child bound to its parent is denied as well; once OLD's runner
meets the minimum the child starts on OLD again."""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.device import runner_version
from agent_hub.failover import outdated
from agent_hub.failover import sweep as failover_sweep
from agent_hub.operations import placement
from agent_hub.operations.register import CHILD_VERSION_REFUSAL
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_runner.operations.extensions import OPERATION_ERROR_CODES
from agent_runner.operations.register import parse_decision
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_child_model import (
    DENIED_FIELDS_641,
    SUBAGENT,
    _children,
    _parent_on_old,
    _room,
)
from tests.platform.hub.operations.test_remote_children import _older, _remote_child, _route, _state


@pytest.fixture(params=[False, True], ids=["parent-without-capacity-move", "parent-with-capacity-move"])
def moving(request: pytest.FixtureRequest) -> bool:
    """OLD's runner without and with `capacity.move` (ADR-1284 decision 6), set by `_old`."""
    return bool(request.param)


def _old(ops: Ops, version: int | None = None, *, moving: bool = True) -> None:
    ops.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, ops.device.id)
    if not moving:
        _older(ops, ops.device)


def _assert_denied(ops: Ops, operation: str, answer: dict[str, Any]) -> None:
    """Denied with `workvm_unavailable`, no child anywhere, an answer an older runner reads."""
    assert ops.operation(operation)[:2] == ("denied", CHILD_VERSION_REFUSAL)
    assert (answer["state"], answer["error_code"]) == ("denied", CHILD_VERSION_REFUSAL)
    assert set(answer) <= DENIED_FIELDS_641
    parse_decision(answer)
    assert _children(ops, operation) == []


def test_the_refusal_is_a_code_every_runner_reads() -> None:
    assert CHILD_VERSION_REFUSAL in OPERATION_ERROR_CODES


def test_no_child_on_a_parent_device_below_the_minimum(ops: Ops, moving: bool) -> None:
    _task, parent = _parent_on_old(ops, model=False)
    _old(ops, moving=moving)
    operation, answer = ops.decide(parent, SUBAGENT)
    if moving:
        # a parent's runner of `capacity.move` takes `child_elsewhere`: the child goes to the compliant device with room
        assert ops.state(operation) == "accepted"
        assert _children(ops, operation) == [(ops.scene.other_device.id,)]
        # without room there (rule E-92) the child waits without a device, never on OLD nor on the full NEW
        _room(ops, ops.scene.other_device, children=0.5)
        ops.unawaited()
        operation, answer = ops.decide(parent, SUBAGENT)
        assert ops.state(operation) == "accepted"
        assert _children(ops, operation) == [(None,)]
    else:
        _assert_denied(ops, operation, answer)
    # once OLD's runner meets the minimum, the child starts there again
    _old(ops, runner_version.MINIMUM, moving=moving)
    _room(ops, ops.scene.other_device)
    updated, _answer = ops.decide(parent, SUBAGENT)
    assert ops.state(updated) == "accepted"
    assert _children(ops, updated) == [(ops.device.id,)]


def test_a_child_bound_to_a_parent_below_the_minimum_is_refused(ops: Ops, moving: bool) -> None:
    """A child of a test workgroup never leaves its parent's device (ADR-112): below the minimum it is refused."""
    _task, parent = _parent_on_old(ops, model=False)
    _old(ops, moving=moving)
    ops.desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, now())",
        ops.desk.wg,
        ops.desk.scene.admin.id,
    )
    operation, answer = ops.decide(parent, SUBAGENT)
    _assert_denied(ops, operation, answer)


def test_an_instruction_to_a_resting_child_on_an_old_device_ends_it_like_a_failed_device(ops: Ops) -> None:
    """`subagent.instruct` to a child placed on another device (ADR-631 section 7) whose runner then falls below the
    minimum: its device state does not list the instruction, and once the device's connection is past the grace of a
    release (`outdated.GRACE`) the failover sweep ends the child like one on a failed device, with the reason
    `runner_not_updated` (the device did not fail; the main session elsewhere may ask for a new subagent)."""
    _task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    assert _route(ops, request, child, "accepted", other) == [(1, "ok", None)]
    ops.desk.walk(child, "vm_assigning", "prompt_delivering", "working", "idle", device=other)
    instruct = ops.decide(parent, "subagent.instruct")[0]
    assert _route(ops, instruct, child)[0][1] == "ok"
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert [item["operation_id"] for item in listed[child]["child_prompts"]] == [instruct]
    # its runner is judged below the minimum now (a runner that names no version)
    ops.desk.execute(
        "UPDATE hub.device SET runner_version = NULL, runner_below_since = %s WHERE id = %s", ops.hub.clock(), other.id
    )
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert "child_prompts" not in listed[child]
    # within the grace of a release the resting child stays on its device
    assert failover_sweep.sweep(ops.hub.app.state.hub) == 0
    assert ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", child) == [("idle",)]
    ops.desk.execute(
        "UPDATE hub.device SET runner_below_since = %s WHERE id = %s", ops.hub.clock() - outdated.GRACE, other.id
    )
    assert failover_sweep.sweep(ops.hub.app.state.hub) == 1
    assert ops.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [
        ("stopped", "runner_not_updated")
    ]
    assert ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", parent) != [("stopped",)]


def test_the_placement_never_falls_back_to_a_parent_below_the_minimum(ops: Ops) -> None:
    """`placement.device_for`: another device with room takes the child; without one nothing is named (`Waits`, rule
    E-92) - never the parent's device, never a full one."""
    task, _parent = _parent_on_old(ops, model=False)
    _old(ops)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        assert placement.below_minimum(connection, UUID(ops.device.id))
        assert placement.device_for(connection, row, UUID(ops.device.id), now, 30) == UUID(ops.scene.other_device.id)
        connection.rollback()
    _room(ops, ops.scene.other_device, children=0.5)
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        assert placement.device_for(connection, row, UUID(ops.device.id), now, 30) == placement.Waits(
            "capacity_exhausted", routable=True
        )
        connection.rollback()
    ops.desk.offline(ops.scene.other_device)
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        found = placement.device_for(connection, row, UUID(ops.device.id), now, 30)
        assert isinstance(found, placement.Waits)
        assert found.routable
        connection.rollback()
    ops.desk.online(ops.scene.other_device)
    # a parent's runner without `capacity.move` cannot follow a child elsewhere: not routable, so denied
    _room(ops, ops.scene.other_device)
    _older(ops, ops.device)
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        found = placement.device_for(connection, row, UUID(ops.device.id), now, 30)
        assert isinstance(found, placement.Waits)
        assert not found.routable
        connection.rollback()


@pytest.mark.usefixtures("child_anywhere_off")
def test_no_child_on_a_parent_device_below_the_minimum_switch_off(ops: Ops, moving: bool) -> None:
    _task, parent = _parent_on_old(ops, model=False)
    _old(ops, moving=moving)
    operation, answer = ops.decide(parent, SUBAGENT)
    if moving:
        # a parent's runner of `capacity.move` takes `child_elsewhere`: the child goes to the compliant device with room
        assert ops.state(operation) == "accepted"
        assert _children(ops, operation) == [(ops.scene.other_device.id,)]
        _room(ops, ops.scene.other_device, children=0.5)
        ops.unawaited()
        operation, answer = ops.decide(parent, SUBAGENT)
    _assert_denied(ops, operation, answer)
    # once OLD's runner meets the minimum, the child starts there again
    _old(ops, runner_version.MINIMUM, moving=moving)
    _room(ops, ops.scene.other_device)
    updated, _answer = ops.decide(parent, SUBAGENT)
    assert ops.state(updated) == "accepted"
    assert _children(ops, updated) == [(ops.device.id,)]


@pytest.mark.usefixtures("child_anywhere_off")
def test_the_placement_never_falls_back_to_a_parent_below_the_minimum_switch_off(ops: Ops) -> None:
    """`placement.device_for`: another device with room takes the child; without one the answer is None, never the
    parent's device."""
    task, _parent = _parent_on_old(ops, model=False)
    _old(ops)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        assert placement.below_minimum(connection, UUID(ops.device.id))
        assert placement.device_for(connection, row, UUID(ops.device.id), now, 30) == UUID(ops.scene.other_device.id)
        connection.rollback()
    _room(ops, ops.scene.other_device, children=0.5)
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        assert placement.device_for(connection, row, UUID(ops.device.id), now, 30) is None
        connection.rollback()
    # a parent's runner without `capacity.move` keeps its child (ADR-1284 decision 6) - but never below the minimum
    _room(ops, ops.scene.other_device)
    _older(ops, ops.device)
    with ops.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, task))
        assert placement.device_for(connection, row, UUID(ops.device.id), now, 30) is None
        connection.rollback()
