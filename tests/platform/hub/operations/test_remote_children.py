"""U-HUB-operations (ADR-631 section 7, implementation step 4): a new subagent on a device with room.

The scene has two org devices assigned to the workgroup, `device` (the parent's) and `other_device`. Their capacity
and VM start queue decide where a child starts (always, the former switch `AGENT_HUB_CAPACITY_MOVE` is gone, ADR-1284):
`short` makes a device short (its capacity warning on with a work start waiting longer than a minute), `room` gives
it the free RAM of `children` children (`agent_hub.operations.placement.CHILD_MIB` each). Every device state and hint
is checked against the contracts by the test clients.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import config
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import marks
from agent_hub.capacity import room as capacity_room
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.features import (
    AGENT_CODEX,
    CAPACITY_MOVE,
    MODEL_ACCESS_ORDER,
    PROGRAM_RECORDS,
    SUBAGENT_RETRY,
)
from agent_hub.operations import placement, remote
from agent_hub.operations.register import CHILD_VERSION_REFUSAL, DEVICE_WAITING_REFUSAL, TASK_LIVE_REFUSAL
from agent_hub.outbox import parts, process
from agent_hub.scheduler import delivery, diskroom, jobs, load
from agent_hub.scheduler import reschedule as scheduler_reschedule
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.core import Candidate, Capacity
from agent_hub.sessions import child_retry, finished
from agent_hub.sessions.taskstate import lock_task
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision.rules import DELIVERY_BOUND
from agent_hub.usage import binding
from agent_runner.subagents import remote as runner_remote
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item
from tests.platform.hub.sessions.test_finished import _child, _moved
from tests.platform.hub.sessions.test_routing_indexes import _nodes, _own_indexes, _reads
from tests.platform.hub.tasks.support import hints

SUBAGENT = "subagent.request"
BUDGET = 65536


LOW_BUDGET = 16 * BUDGET
"""A RAM above the reserve so large that the capacity warning is on even with the free RAM of twelve children."""


def _capacity(ops: Ops, device: Actor, *, children: float, low: bool = False) -> None:
    """The device reports the free RAM of `children` children; `low`: its capacity warning is on whatever that RAM
    (without it the warning is on below the RAM of one child, a tenth of `BUDGET`)."""
    capacity: dict[str, int] = {
        **CAPACITY,
        "vm_memory_budget_mib": LOW_BUDGET if low else BUDGET,
        "memory_free_mib": int(children * placement.CHILD_MIB),
        "memory_measured_free_mib": int(children * placement.CHILD_MIB),
    }
    ops.desk.set_capacity(device, capacity)


def _queue(ops: Ops, device: Actor, *, waited: float, kind: str = "work") -> None:
    now = ops.hub.clock()
    entry = {
        "kind": kind,
        "task_id": new_id(),
        "memory_mib": 8192,
        "since": format_time(now - timedelta(seconds=waited)),
        "reason": "memory",
    }
    ops.desk.execute(
        "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, '{}'::jsonb, %s::jsonb)"
        " ON CONFLICT (device_id) DO UPDATE SET ts = EXCLUDED.ts, entries = EXCLUDED.entries",
        device.id,
        now,
        json.dumps([entry]),
    )


def _settled(ops: Ops) -> None:
    """The sessions placed so far wait longer for their VM than its reservation holds (`diskroom.PENDING`), as if the
    device's report held it: what the scene names as free RAM is free."""
    ops.desk.execute(
        "UPDATE hub.session SET placed_at = %s WHERE vm_id IS NULL AND device_id IS NOT NULL",
        ops.hub.clock() - diskroom.PENDING - timedelta(seconds=1),
    )


def _short(ops: Ops, device: Actor) -> None:
    _capacity(ops, device, children=0.5, low=True)
    _queue(ops, device, waited=capacity_room.SLOW_QUEUE_SECONDS + 5)


def reconciled(published: MemoryPublisher) -> list[str]:
    """The devices that got the hint `reconcile`."""
    return [
        str(found.audience.id)
        for found in published.items()
        if found.audience.kind == "device" and found.frame == remote.RECONCILE_HINT
    ]


def _device_of(ops: Ops, session: str) -> str:
    return str(ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)[0][0])


def _state(ops: Ops, device: Actor) -> dict[str, Any]:
    response = ops.fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _remote_child(ops: Ops) -> tuple[str, str, str, str]:
    """A task whose parent's device is short and whose child went to `other_device`: task, parent, request, child."""
    task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert answer.get("child_elsewhere") is True
    child = str(answer["child_session_id"])
    ops.scene.sessions[child] = (task, ops.desk.wg)
    return task, parent, operation, child


def _route(ops: Ops, operation: str, child: str, step: str = "routed", device: Actor | None = None) -> list[Any]:
    seq = ops.outbox.position(device) + 1
    body = {"operation_id": operation, "session_id": child, "step": step, "at": ops.outbox.now(-0.01)}
    return ops.outbox.statuses(item(seq, "child_prompt", body), device=device)


# --- placement ---------------------------------------------------------------------------------------------------


def test_a_child_of_a_short_parent_device_always_starts_where_there_is_room(ops: Ops) -> None:
    """No switch (ADR-1284, the owner's rule of 2026-12-15): a child of a parent on a short device starts on the device
    with room, with the hub's default configuration."""
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert answer.get("child_elsewhere") is True
    assert _device_of(ops, answer["child_session_id"]) == ops.scene.other_device.id


def _strained(ops: Ops, device: Actor, *, queued: int, children: float = 3) -> None:
    """The device has the RAM of `children` children and its capacity warning off, but `queued` work VMs of 1 GiB wait
    in its queue: strained by `queue` (`agent_hub.scheduler.core.Capacity.strain`), not short."""
    ops.desk.set_capacity(
        device,
        {
            **CAPACITY,
            "vm_memory_budget_mib": BUDGET,
            "memory_free_mib": int(children * placement.CHILD_MIB),
            "memory_measured_free_mib": int(children * placement.CHILD_MIB),
            "vms_queued": queued,
            "memory_queued_mib": queued * 1024,
        },
    )


def _third(ops: Ops) -> Actor:
    """A third org device of the workgroup, online (with the features of a current runner)."""
    world = ops.desk.scene.world
    third: Actor = world.device()
    world.join(ops.desk.scene.draft, third, wgs={ops.desk.wg: "device"})
    ops.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", ops.desk.org, third.id)
    ops.desk.online(third)
    return third


def _older(ops: Ops, device: Actor) -> None:
    """The device's runner has not announced `capacity.move` (ADR-1284 decision 6)."""
    older = ["log.trust", "log.agents_alongside"]
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", older, device.id)


def test_a_child_leaves_a_strained_parent_device_that_is_not_short(ops: Ops) -> None:
    """ADR-1284 on the database: the parent's device has RAM and its warning off, but work VMs wait in its queue, so
    the child's work would wait there: the child goes to the device that is not strained."""
    _task, parent = ops.session()
    _strained(ops, ops.device, queued=2)
    _capacity(ops, ops.scene.other_device, children=3)
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert answer.get("child_elsewhere") is True
    assert _device_of(ops, answer["child_session_id"]) == ops.scene.other_device.id


@pytest.fixture
def late() -> Iterator[Callable[[Ops, list[Actor]], None]]:
    """Too many prompts wait on the devices: their runners are delayed (`agent_hub.scheduler.delivery`)."""

    def mark(ops: Ops, devices: list[Actor]) -> None:
        waits = delivery.Waits(delivery.DELAYED_THRESHOLD, 60.0)
        delivery.STATE.keep(delivery.Measured(ops.hub.clock(), {device.id: waits for device in devices}))

    delivery.STATE.keep(None)
    yield mark
    delivery.STATE.keep(None)


@pytest.mark.parametrize("parent_too", [False, True])
def test_a_strained_parent_device_keeps_the_child_while_the_only_other_one_is_delayed(
    ops: Ops, late: Callable[[Ops, list[Actor]], None], parent_too: bool
) -> None:
    """Review 2 of #3095: a delayed device takes work last, also after a strained one. The strain of the parent's device
    sent the child to the delayed one all the same; when both are delayed, the strain decides as before."""
    _task, parent = ops.session()
    other = ops.scene.other_device
    _strained(ops, ops.device, queued=2)
    _capacity(ops, other, children=3)
    late(ops, [ops.device, other] if parent_too else [other])
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert _device_of(ops, answer["child_session_id"]) == (other.id if parent_too else ops.device.id)
    assert bool(answer.get("child_elsewhere")) is parent_too


def test_the_least_strained_device_takes_the_child_whatever_the_scores(ops: Ops) -> None:
    """ADR-1284: of two devices with room, the one that is not strained takes the child before one with queued work
    VMs, although its load score is higher."""
    third = _third(ops)
    _task, parent = ops.session()
    _short(ops, ops.device)
    _strained(ops, ops.scene.other_device, queued=4)
    _capacity(ops, third, children=3)
    ops.desk.measure(ops.scene.other_device, 1, 1)  # the lowest score: chosen by the score alone
    ops.desk.measure(third, 90, 60)
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert answer.get("child_elsewhere") is True
    assert _device_of(ops, answer["child_session_id"]) == third.id


def _retrying(ops: Ops, *devices: Actor) -> None:
    """The devices announce `subagent.retry`, so the parent's device state lists the `reason` a child waits for."""
    for device in devices:
        ops.desk.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", SUBAGENT_RETRY, device.id
        )


def _waiting(ops: Ops, child: str) -> tuple[Any, ...]:
    """`(device, state, reason of the first transition, placed_at is set)` of the child."""
    rows = ops.desk.rows(
        "SELECT s.device_id::text, s.state, t.reason, s.placed_at IS NOT NULL FROM hub.session s"
        " JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1 WHERE s.id = %s",
        child,
    )
    return tuple(rows[0])


def test_without_room_anywhere_the_child_waits_and_starts_once_a_device_has_room(
    ops: Ops, published: MemoryPublisher
) -> None:
    """Rule E-92 (ADR-1774 gap V5): no device has room. No full device is named and the parent's device is no fallback:
    the child is accepted without a device (`child_elsewhere`, its device is not its parent's), with its typed reason,
    listed `requested` to the parent's device, and no device is told to start it. Recovery: once a device has room the
    sweep places it there with the request as its first instruction - never on the parent's device, even when that one
    has room first (its runner starts only a child it requested itself, gap V5 (a))."""
    _retrying(ops, ops.device, ops.scene.other_device)
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5, low=True)
    published.clear()
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    assert answer.get("child_elsewhere") is True
    child = str(answer["child_session_id"])
    assert _waiting(ops, child) == (None, "requested", "capacity_exhausted", False)
    assert hints(published, ops.device, "session.start") == []
    assert hints(published, ops.scene.other_device, "session.start") == []
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert (listed[child]["state"], listed[child]["reason"]) == ("requested", "capacity_exhausted")
    assert "retry_of" not in listed[child]
    # the parent's device gets room first: still no placement there (protocol, not order)
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    _capacity(ops, ops.device, children=5)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, child)[0] is None
    # another device gets room: the sweep places the child there, with its request
    published.clear()
    _capacity(ops, ops.scene.other_device, children=3)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, child) == (ops.scene.other_device.id, "requested", "capacity_exhausted", True)
    assert hints(published, ops.scene.other_device, "session.start") == [{"type": "session.start", "session_id": child}]
    placed = {item["session_id"]: item for item in _state(ops, ops.scene.other_device)["sessions"]}
    assert placed[child]["parent_elsewhere"] is True
    assert [entry["operation_id"] for entry in placed[child]["child_prompts"]] == [operation]
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(1,)]


def test_a_waiting_child_whose_request_ended_is_never_started_and_ends(ops: Ops) -> None:
    """No start without its request: a first child that waits is placed only while its `subagent.request` lives; once
    the request ended the sweep ends the child `stopped`, so it no longer keeps its parent's task busy, and the
    parent's device sees its end."""
    task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5, low=True)
    operation, answer = ops.decide(parent, SUBAGENT)
    child = str(answer["child_session_id"])
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) == "remote_child"
    ops.desk.execute("UPDATE hub.operation SET state = 'failed', finished_at = now() WHERE id = %s", operation)
    _capacity(ops, ops.scene.other_device, children=3)
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT state, device_id FROM hub.session WHERE id = %s", child) == [("stopped", None)]
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) is None
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert listed[child]["state"] == "stopped"
    assert ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", parent) == [("working",)]


def test_a_waiting_child_ends_with_its_parent(ops: Ops, published: MemoryPublisher) -> None:
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5, low=True)
    child = str(ops.decide(parent, SUBAGENT)[1]["child_session_id"])
    ops.desk.walk(parent, "stopping", "stopped")
    assert ops.desk.rows("SELECT state, device_id FROM hub.session WHERE id = %s", child) == [("stopped", None)]


def test_an_older_parent_without_room_is_denied_not_started_on_a_full_device(ops: Ops) -> None:
    """A parent whose runner has not announced `capacity.move` cannot follow a child elsewhere: with its own device
    full the request is denied with the existing code `workvm_unavailable`, no child exists; with room there it starts
    on its own device."""
    _task, parent = ops.session()
    _older(ops, ops.device)
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert (answer["state"], answer["error_code"]) == ("denied", "workvm_unavailable")
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    _capacity(ops, ops.device, children=3)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert "child_elsewhere" not in answer
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


def test_a_parent_on_an_older_runner_gets_no_child_elsewhere_and_no_capacity_move(ops: Ops) -> None:
    """ADR-1284 decision 6, protocol compatibility: a runner that has not announced `capacity.move` refuses the answer
    `child_elsewhere`, so its child can only start on its own device - which is short, so the request is denied
    (`workvm_unavailable`, rule E-92: no start on a full device) although another device has room - and its device
    state carries no `capacity_move`, as before; a current runner gets both."""
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _older(ops, ops.device)
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert (answer["state"], answer["error_code"]) == ("denied", "workvm_unavailable")
    assert "capacity_move" not in _state(ops, ops.device)
    assert _state(ops, ops.scene.other_device)["capacity_move"] == {"api": 1}


def test_a_child_never_goes_to_an_older_runner(ops: Ops) -> None:
    """The only device with room has not announced `capacity.move` (it would not take a remote child): the child is
    not placed there and not on its parent's short device (rule E-92), and since no device could ever start it, it
    does not wait either - the request is denied `workvm_unavailable` (Review 2 of #1845)."""
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _older(ops, ops.scene.other_device)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert (answer["state"], answer["error_code"]) == ("denied", "workvm_unavailable")
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]


def _denied(ops: Ops, parent: str, code: str = "workvm_unavailable") -> None:
    """A `subagent.request` of `parent` is denied with `code` and makes no child."""
    operation, answer = ops.decide(parent, SUBAGENT)
    assert (answer["state"], answer["error_code"]) == ("denied", code)
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]


def _waits(ops: Ops, parent: str) -> None:
    """A `subagent.request` of `parent` is accepted with a first child that waits without a device."""
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    assert answer.get("child_elsewhere") is True
    assert _waiting(ops, str(answer["child_session_id"]))[:2] == (None, "requested")


def test_a_child_whose_other_device_offers_no_session_vm_of_its_workgroup_is_denied_not_waiting(ops: Ops) -> None:
    """Review 2 of #2046 at 99402563, finding 1: the workgroup's session VM has 12 cores, which only class M6 offers
    (`contracts/vm/packages.json`); the parent's M6 device is full, and the other device, of class M5, announced
    `capacity.move` and has room. The scheduler's candidates never hold the M5 (`load.structural_sql`), so a waiting
    child could never start there: the request is denied `workvm_unavailable` and no child exists. The same device of
    class M6 is a candidate: while it is full the child waits for it."""
    _task, parent = ops.session()
    other = ops.scene.other_device
    ops.desk.execute("UPDATE hub.wg SET session_vm_cpus = 12 WHERE id = %s", ops.desk.wg)
    ops.desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", ops.device.id)
    ops.desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", other.id)
    _short(ops, ops.device)
    _capacity(ops, other, children=3)
    _denied(ops, parent)
    ops.desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", other.id)
    _capacity(ops, other, children=0.5, low=True)
    _waits(ops, parent)


def test_a_child_whose_other_device_holds_a_central_certificate_is_denied_not_waiting(ops: Ops) -> None:
    """Review 2 of #2046 at 99402563, finding 1: the other device announced `capacity.move` and has room, but a central
    certificate names it (ADR-538 section 1: it runs no session VM), so the scheduler's candidates never hold it
    (`load.structural_sql`) and a waiting child could never start: the request is denied `workvm_unavailable`, no child
    exists, while the parent's device is full."""
    _task, parent = ops.session()
    other = ops.scene.other_device
    ops.desk.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
        other.id,
        bytes(64),
        ops.hub.clock(),
    )
    _short(ops, ops.device)
    _capacity(ops, other, children=3)
    _denied(ops, parent)


@pytest.mark.parametrize("absent", ["full", "offline"])
def test_a_child_waits_for_a_compatible_other_device_that_is_full_or_offline_now(ops: Ops, absent: str) -> None:
    """Review 2 of #2046 at 99402563, finding 1: a device the conditions of a candidate that do not depend on the moment
    let through (`load.other_structural`) counts for a waiting child whatever its state now - full, or offline: the
    child waits without a device, and the sweep places it there once it is back with room."""
    _task, parent = ops.session()
    other = ops.scene.other_device
    _short(ops, ops.device)
    if absent == "full":
        _capacity(ops, other, children=0.5, low=True)
    else:
        _capacity(ops, other, children=3)
        ops.desk.offline(other)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    child = str(answer["child_session_id"])
    assert _waiting(ops, child)[:2] == (None, "requested")
    ops.desk.online(other)
    _capacity(ops, other, children=3)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, child)[0] == other.id


def test_the_routability_of_a_waiting_child_reads_the_assignments_of_its_workgroup_by_their_key(ops: Ops) -> None:
    """ADR-1191: the one statement of `placement.other_mover` (`load.other_structural_sql`) reads `hub.wg_device` by its
    primary key and examines at most the assignments of the workgroup, and answers as the scene's devices are: True
    for the parent's device (the other one qualifies), False once that one has a class without the workgroup's session
    VM size."""
    with ops.hub.pool.connection() as connection:
        assert placement.other_mover(connection, UUID(ops.desk.wg), UUID(ops.device.id)) is True
    [(assigned,)] = ops.desk.rows("SELECT count(*) FROM hub.wg_device WHERE wg_id = %s", ops.desk.wg)
    params = {"wg": ops.desk.wg, "device": ops.device.id, "features": [CAPACITY_MOVE]}
    indexes, examined = _examined(ops, load.other_structural_sql(), params, table="wg_device")
    assert "wg_device_pkey" in indexes, indexes
    assert examined <= int(assigned), (examined, assigned)
    ops.desk.execute("UPDATE hub.wg SET session_vm_cpus = 12 WHERE id = %s", ops.desk.wg)
    ops.desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", ops.scene.other_device.id)
    with ops.hub.pool.connection() as connection:
        assert placement.other_mover(connection, UUID(ops.desk.wg), UUID(ops.device.id)) is False


def _runs_codex(ops: Ops, device: Actor) -> None:
    """The device announces the runtime of the program `codex-app-server` (`AGENT_CODEX`)."""
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", AGENT_CODEX, device.id
    )


def test_the_routability_of_a_child_of_its_own_program_asks_for_that_program(ops: Ops) -> None:
    """ADR-1882, amendment of 2026-12-26: `placement.other_mover` counts another device for a child of its own program
    only when that one announced the program's runtime and what the child's access needs - whatever its state now:
    offline and closed for new sessions, it still counts."""
    other = ops.scene.other_device
    wg, parent = UUID(ops.desk.wg), UUID(ops.device.id)

    def answers() -> list[bool]:
        """For the program alone, and for an access that needs a further feature of the device as well."""
        with ops.hub.pool.connection() as connection:
            return [
                placement.other_mover(connection, wg, parent, runtime=AGENT_CODEX, needs=needs)
                for needs in (None, PROGRAM_RECORDS)
            ]

    _runs_codex(ops, ops.device)  # the parent's device never counts
    assert answers() == [False, False]
    _runs_codex(ops, other)
    assert answers() == [True, False]
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", PROGRAM_RECORDS, other.id
    )
    _close(ops, other)
    ops.desk.offline(other)
    assert answers() == [True, True]
    with ops.hub.pool.connection() as connection:  # and only one of the devices that open its access
        for devices, could in ((frozenset({other.id}), True), (frozenset({ops.device.id}), False)):
            assert placement.other_mover(connection, wg, parent, runtime=AGENT_CODEX, devices=devices) is could


def _pinned(ops: Ops, task: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The task is pinned to the program `codex-app-server` (ADR-1027): `load.runtime_of` names `AGENT_CODEX` for it,
    as with the switch `multi_agent` on and that pin, for every caller (the registration, `placement.other_mover`, the
    sweep); the parent's device runs the program."""
    monkeypatch.setattr(
        load, "runtime_of", lambda _connection, task_id, _session=None: AGENT_CODEX if str(task_id) == task else None
    )
    _runs_codex(ops, ops.device)


def test_a_child_of_a_pinned_task_whose_other_device_does_not_run_its_program_is_denied_not_waiting(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2046 at 76f27565, finding 1: the task is pinned to a program its parent's device runs; that device
    is full, and the other device announced `capacity.move` and has room but does not run the program. The scheduler
    never places a session of the task there (`load.with_runtime`), so a waiting child could never start: the request
    is denied `workvm_unavailable` and no child exists."""
    task, parent = ops.session()
    _pinned(ops, task, monkeypatch)
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _denied(ops, parent)


@pytest.mark.parametrize("absent", ["full", "offline"])
def test_a_child_of_a_pinned_task_waits_for_another_device_that_runs_its_program(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, absent: str
) -> None:
    """Review 2 of #2046 at 76f27565, finding 1: as above, but the other device runs the task's program too and is
    full or offline now: the child waits without a device, and the sweep places it there once it is back with room."""
    task, parent = ops.session()
    other = ops.scene.other_device
    _pinned(ops, task, monkeypatch)
    _runs_codex(ops, other)
    _short(ops, ops.device)
    if absent == "full":
        _capacity(ops, other, children=0.5, low=True)
    else:
        _capacity(ops, other, children=3)
        ops.desk.offline(other)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    child = str(answer["child_session_id"])
    assert _waiting(ops, child)[:2] == (None, "requested")
    ops.desk.online(other)
    _capacity(ops, other, children=3)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, child)[0] == other.id


def test_a_workgroup_of_one_full_device_denies_the_request_instead_of_waiting_for_good(ops: Ops) -> None:
    """Review 2 of #1845, defect 1: the parent's device is the only device of the workgroup and it is full. A waiting
    child could never start (the parent's device takes no child placed later), so the request is denied with the
    existing code `workvm_unavailable` and no child exists; with room there the child starts on that device; below the
    minimum runner version the denial names the version (`CHILD_VERSION_REFUSAL`, the same code)."""
    _task, parent = ops.session()
    ops.desk.execute(
        "UPDATE hub.wg_device SET unassigned_seq = 1 WHERE device_id = %s AND wg_id = %s",
        ops.scene.other_device.id,
        ops.desk.wg,
    )
    _short(ops, ops.device)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert (answer["state"], answer["error_code"]) == ("denied", "workvm_unavailable")
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]
    # below the minimum runner version: denied as well, with the version's code (the same `workvm_unavailable`)
    ((version,),) = ops.desk.rows("SELECT runner_version FROM hub.device WHERE id = %s", ops.device.id)
    ops.desk.execute("UPDATE hub.device SET runner_version = NULL WHERE id = %s", ops.device.id)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert (answer["state"], answer["error_code"]) == ("denied", CHILD_VERSION_REFUSAL)
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]
    ops.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, ops.device.id)
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    _capacity(ops, ops.device, children=3)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert "child_elsewhere" not in answer
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


def test_the_sweep_keeps_a_waiting_child_off_a_runner_that_takes_no_remote_child(ops: Ops) -> None:
    """Review 2 of #1845 at c0c2b3d, defect 1: the parent's device is full, an older runner (no `capacity.move`) has
    room, a third device with `capacity.move` has none. The child waits (the third could start it), the sweep never
    places it on the older runner, and it is placed on the third once that one has room (`child_retry.fitting` with
    `attempt` False, `following` with `capacity.move`)."""
    third = _third(ops)
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _older(ops, ops.scene.other_device)
    _capacity(ops, third, children=0.5, low=True)
    operation, answer = ops.decide(parent, SUBAGENT)
    assert ops.state(operation) == "accepted"
    assert answer.get("child_elsewhere") is True
    child = str(answer["child_session_id"])
    assert _waiting(ops, child)[:2] == (None, "requested")
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, child)[0] is None  # not on the older runner, which has room
    _capacity(ops, third, children=3)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, child)[0] == third.id


def test_a_child_stays_on_its_parents_device_while_it_has_room(ops: Ops) -> None:
    _task, parent = ops.session()
    vm = ops.desk.vm(ops.device, "running")
    ops.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, parent)
    _capacity(ops, ops.device, children=2)
    _capacity(ops, ops.scene.other_device, children=5)
    _queue(ops, ops.device, waited=capacity_room.SLOW_QUEUE_SECONDS + 5)  # a waiting start alone is no shortage
    ops.occupy(ops.scene.other_device, 2)  # as occupied as the parent's device or more (ADR-1452)
    _operation, answer = ops.decide(parent, SUBAGENT)
    child = answer["child_session_id"]
    assert "child_elsewhere" not in answer
    assert ops.desk.rows("SELECT device_id::text, vm_id FROM hub.session WHERE id = %s", child) == [(ops.device.id, vm)]
    assert ops.desk.rows("SELECT count(*) FROM hub.child_prompt") == [(0,)]


def test_a_child_goes_to_a_device_with_room_when_its_parents_device_is_short(
    ops: Ops, published: MemoryPublisher
) -> None:
    task, parent = ops.session()
    vm = ops.desk.full_vm(ops.device)  # its own VM has no room for the child either (ADR-3028)
    ops.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, parent)
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    published.clear()
    body = ops.request(parent, SUBAGENT)
    operation, answer = str(body["operation_id"]), ops.register(body).json()
    child = answer["child_session_id"]
    assert answer == {"state": "accepted", "child_session_id": child, "child_elsewhere": True}
    assert ops.desk.rows("SELECT device_id::text, vm_id, depth FROM hub.session WHERE id = %s", child) == [
        (ops.scene.other_device.id, None, 1)
    ]
    # the audit row names the device that reported the request
    assert ops.desk.rows(
        "SELECT device_id::text FROM hub.audit WHERE session_id = %s AND action = 'session.requested'", child
    ) == [(ops.device.id,)]
    assert hints(published, ops.scene.other_device, "session.start") == [{"type": "session.start", "session_id": child}]
    assert hints(published, ops.device, "session.start") == []
    # the parent's device reads its state once: the registration decided the child's access as well
    assert reconciled(published) == [ops.device.id]
    # the child's device starts it with the request as its first instruction
    listed = {entry["session_id"]: entry for entry in _state(ops, ops.scene.other_device)["sessions"]}
    params = ops.desk.rows("SELECT params_event_id::text FROM hub.operation WHERE id = %s", operation)[0][0]
    assert listed[child]["parent_elsewhere"] is True
    assert listed[child]["child_prompts"] == [
        {"operation_id": operation, "params_event_id": params, "triggered_by": None}
    ]
    # the parent's device lists it as its remote child and no longer as a session of its own
    state = _state(ops, ops.device)
    assert state["remote_children"] == [{"session_id": child, "parent_session_id": parent, "state": "requested"}]
    assert child not in {entry["session_id"] for entry in state["sessions"]}
    # a repeated registration answers the same
    assert ops.register(body).json() == {**answer, "replayed": True}
    assert task in {row[0] for row in ops.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", child)}


def test_a_child_on_the_subagent_setting_goes_only_to_a_device_that_starts_it_on_that_model(ops: Ops) -> None:
    """ADR-1032 section 6, the rule of the task's model (ADR-641, amendment 2026-12-12) for the subagent setting: a
    child that takes the setting is placed on another device only when that device announced `model.access_order`;
    a device that did not is not eligible, so the child waits without a device (the parent's device is short, and
    rule E-92 names no full device); once the other device announced the feature, it is placed there."""
    task, parent = ops.session()
    [(owner,)] = ops.desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    ops.desk.execute(
        "INSERT INTO hub.user_settings (user_id, updated_at, subagent_model_id) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET subagent_model_id = EXCLUDED.subagent_model_id",
        owner,
        ops.hub.clock(),
        "claude-sonnet-5-5",
    )
    ops.desk.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, CAPACITY_MOVE], ops.device.id
    )
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [CAPACITY_MOVE], ops.scene.other_device.id)
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _operation, kept = ops.decide(parent, SUBAGENT)
    assert kept["state"] == "accepted"
    assert kept.get("child_elsewhere") is True
    assert _waiting(ops, kept["child_session_id"])[0] is None
    # once the other device announced the feature, the waiting child is placed there and the next child goes there
    other = ops.scene.other_device.id
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, CAPACITY_MOVE], other)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, kept["child_session_id"])[0] == other
    ops.unawaited()
    _operation, moved = ops.decide(parent, SUBAGENT)
    assert moved.get("child_elsewhere") is True
    assert _device_of(ops, moved["child_session_id"]) == other
    assert ops.desk.rows("SELECT subagent_setting_model FROM hub.session WHERE id = %s", moved["child_session_id"]) == [
        ("claude-sonnet-5-5",)
    ]


def test_a_failed_remote_child_on_the_subagent_settings_model_is_listed_with_that_failure(ops: Ops) -> None:
    """ADR-1032 section 3: a child on another device that failed at its start because no model access serves the
    model it took from its owner's setting for subagents is listed to the parent's device with `setting_failure`
    (the model and the reason), so that device fails the request with the sentence that names the setting. Every
    other failed child is listed as before."""
    _task, parent, _operation, child = _remote_child(ops)

    def listed(setting: str | None, state: str, reason: str | None) -> dict[str, Any]:
        ops.desk.execute(
            "UPDATE hub.session SET subagent_setting_model = %s, state = %s, state_reason = %s WHERE id = %s",
            setting,
            state,
            reason,
            child,
        )
        [entry] = _state(ops, ops.device)["remote_children"]
        return dict(entry)

    plain = {"session_id": child, "parent_session_id": parent, "state": "failed"}
    model = "claude-sonnet-5-5"
    for reason in sorted(remote.SETTING_REASONS):
        assert listed(model, "failed", reason) == {**plain, "setting_failure": {"model_id": model, "reason": reason}}
    # another reason, a child that took no setting, a child that has not failed
    assert listed(model, "failed", "agent_start_failed") == plain
    assert listed(None, "failed", "model_access_unavailable") == plain
    assert listed(model, "requested", None) == {**plain, "state": "requested"}


def test_a_child_on_another_device_runs_on_its_parents_model_unless_its_task_has_one(ops: Ops) -> None:
    """ADR-631 section 7 item 2, as a local child (`agent_runner.subagents.controller.child_desired`): without a model
    of its task the child's device lists it with the model its parent runs on, not required; with one, the task's
    model, required; with neither the owner's default. A `model_id` of the request wins on the child's device
    (`tests/platform/runner/subagents/test_remote.py`)."""
    task, parent, _operation, child = _remote_child(ops)
    owner = ops.desk.rows("SELECT owner_id FROM hub.session WHERE id = %s", parent)[0][0]
    ops.desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'platform', 'deepseek/deepseek-v4.1-flash-1017', 'en', now())"
        " ON CONFLICT (user_id) DO UPDATE SET model_id = EXCLUDED.model_id",
        owner,
    )

    def entry() -> dict[str, Any]:
        listed = {item["session_id"]: item for item in _state(ops, ops.scene.other_device)["sessions"]}
        return {key: listed[child].get(key) for key in ("model_id_pref", "model_required")}

    # the parent has reported no model yet: the owner's default
    assert entry() == {"model_id_pref": "deepseek/deepseek-v4.1-flash-1017", "model_required": None}
    ops.desk.execute("UPDATE hub.session SET model_id = 'deepseek/deepseek-v4-pro' WHERE id = %s", parent)
    assert entry() == {"model_id_pref": "deepseek/deepseek-v4-pro", "model_required": None}
    ops.desk.execute("UPDATE hub.task SET model_id = 'claude-opus-5-5' WHERE id = %s", task)
    assert entry() == {"model_id_pref": "claude-opus-5-5", "model_required": True}
    # a child on its parent's device is listed as before (its device starts it with its parent's model itself)
    ops.desk.execute("UPDATE hub.task SET model_id = NULL WHERE id = %s", task)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, child)
    local = {item["session_id"]: item for item in _state(ops, ops.device)["sessions"]}
    assert local[child]["model_id_pref"] == "deepseek/deepseek-v4.1-flash-1017"
    assert "parent_elsewhere" not in local[child]


def test_a_child_on_another_device_takes_its_parents_binding_unless_its_task_has_a_model(ops: Ops) -> None:
    """ADR-791 section 2, as the hub binds a local child (`agent_hub.models.access.BOUND_FAMILY`): the child's device
    lists a child placed there without a binding of its own with its parent's binding - the parent's own, else that of
    the session the parent continues -, not with a model of its task or of its request (a model a person chose,
    `requested_model`, ADR-818 section 5) and not on its parent's device. The child's device also drops a listed
    binding for a child whose request named a model (`tests/platform/runner/subagents/test_remote.py`)."""
    task, parent, _operation, child = _remote_child(ops)
    _other_task, earlier = ops.session()

    def binding(device: Actor | None = None) -> Any:
        listed = {item["session_id"]: item for item in _state(ops, device or ops.scene.other_device)["sessions"]}
        return listed[child].get("binding")

    def bind(session: str, model: str) -> None:
        ops.desk.execute(
            "UPDATE hub.session SET bound_family = 'openrouter', bound_model_id = %s WHERE id = %s", model, session
        )

    assert binding() is None  # nothing bound
    bind(earlier, "deepseek/deepseek-v4.1-flash-1017")
    ops.desk.execute("UPDATE hub.session SET failover_of = %s WHERE id = %s", earlier, parent)
    assert binding() == {"family": "openrouter", "model_id": "deepseek/deepseek-v4.1-flash-1017"}
    bind(parent, "deepseek/deepseek-v4-pro")
    assert binding() == {"family": "openrouter", "model_id": "deepseek/deepseek-v4-pro"}
    ops.desk.execute("UPDATE hub.task SET model_id = 'claude-opus-5-5' WHERE id = %s", task)
    assert binding() is None  # the task's model: the child binds itself to its family
    ops.desk.execute("UPDATE hub.task SET model_id = NULL WHERE id = %s", task)
    ops.desk.execute("UPDATE hub.session SET requested_model = 'claude-opus-5-5' WHERE id = %s", child)
    assert binding() is None  # the model its request named: the hub decides and binds it for that model
    ops.desk.execute("UPDATE hub.session SET requested_model = NULL WHERE id = %s", child)
    # on its parent's device the child is listed with its own binding only
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, child)
    assert binding(ops.device) is None
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.scene.other_device.id, child)
    # its own binding wins over its parent's
    bind(child, "deepseek/deepseek-v4.1-flash-1017")
    assert binding() == {"family": "openrouter", "model_id": "deepseek/deepseek-v4.1-flash-1017"}


def test_a_child_leaves_a_parents_device_without_room_even_when_it_is_not_short(ops: Ops) -> None:
    _task, parent = ops.session()
    _capacity(ops, ops.device, children=0.5)
    _capacity(ops, ops.scene.other_device, children=2)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert _device_of(ops, answer["child_session_id"]) == ops.scene.other_device.id


def test_with_no_eligible_device_at_all_the_child_waits_with_the_schedulers_reason(ops: Ops) -> None:
    """Zero eligibility (rule E-92): the other device is offline and the parent's device has no load score - neither
    is eligible. Nothing is named, the reason is the scheduler's own (`load_unknown`), and once the other device comes
    back with room the sweep places the child there."""
    _retrying(ops, ops.device, ops.scene.other_device)
    _task, parent = ops.session()
    ops.desk.offline(ops.scene.other_device)
    ops.desk.execute("UPDATE hub.device SET load_score = NULL, load_measured_at = NULL WHERE id = %s", ops.device.id)
    answer = ops.decide(parent, SUBAGENT)[1]
    child = str(answer["child_session_id"])
    assert answer.get("child_elsewhere") is True
    assert _waiting(ops, child)[:3] == (None, "requested", "load_unknown")
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert listed[child]["reason"] == "load_unknown"
    ops.desk.online(ops.scene.other_device)
    _capacity(ops, ops.scene.other_device, children=3)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, child)[0] == ops.scene.other_device.id


def _close(ops: Ops, device: Actor) -> None:
    """A platform operator closed the device for new sessions (ADR-075 addendum 11)."""
    ops.desk.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        ops.hub.clock(),
        ops.scene.writer.id,
        device.id,
    )


def test_a_closed_parent_device_has_no_room_for_a_new_child(ops: Ops) -> None:
    """Review 1 of #675 at f0e999ac (ADR-075 addendum 11 as changed by ADR-631 section 7): a closed
    parent device counts as offline among the scheduler's candidates, so a new child goes to a device with room - and
    with none it waits without a device, never on the closed parent's device (rule E-92: the parent's device is no
    fallback)."""
    _task, parent = ops.session()
    _capacity(ops, ops.device, children=5)
    _capacity(ops, ops.scene.other_device, children=2)
    _close(ops, ops.device)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert answer.get("child_elsewhere") is True
    assert _device_of(ops, answer["child_session_id"]) == ops.scene.other_device.id
    ops.unawaited()
    _capacity(ops, ops.scene.other_device, children=0.5)  # no room elsewhere any more
    answer = ops.decide(parent, SUBAGENT)[1]
    assert answer.get("child_elsewhere") is True
    assert _waiting(ops, answer["child_session_id"])[0] is None


def test_a_child_in_a_dedicated_vm_stays_with_its_parent(ops: Ops) -> None:
    """ADR-112: a test workgroup runs a task in a VM of its own, which its children share."""
    _task, parent = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, now())",
        ops.desk.wg,
        ops.scene.writer.id,
    )
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


def test_a_device_without_the_workgroup_key_is_never_chosen(ops: Ops) -> None:
    """A device assigned through the organization only that holds no wrap of the workgroup's key cannot open the
    task (the scheduler's key check)."""
    _task, parent = ops.session()
    other = ops.scene.other_device
    ops.desk.execute(
        "INSERT INTO hub.org_device (org_id, device_id, assigned_seq) VALUES (%s, %s, 1)", ops.desk.org, other.id
    )
    ops.desk.execute("DELETE FROM hub.key_wrap WHERE recipient_id = %s AND scope = 'wg'", other.id)
    _short(ops, ops.device)
    _capacity(ops, other, children=3)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert _waiting(ops, answer["child_session_id"])[0] is None  # not there, and not on the short parent (E-92)
    jobs.sweep(ops.hub.app.state.hub)
    assert _waiting(ops, answer["child_session_id"])[0] is None


def test_a_task_with_a_dedicated_mac_keeps_its_children_on_its_device(ops: Ops) -> None:
    """ADR-325: the Mac is in the stock of the parent's device and steered by its runner; after `mac.release` the
    children may go elsewhere again."""
    task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    mac = ops.decide(parent, "mac.request")[0]
    ops.finish(mac)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id
    ops.hub.clock.advance(1)
    release = ops.decide(parent, "mac.release")[0]
    ops.finish(release)
    ops.unawaited()
    answer = ops.decide(parent, SUBAGENT)[1]
    assert _device_of(ops, answer["child_session_id"]) == ops.scene.other_device.id
    assert task == ops.scene.sessions[parent][0]


def test_a_device_chosen_for_the_task_binds_no_child(ops: Ops) -> None:
    """Rule E-78 point 6: a child of a task an operator placed by hand goes where there is room, like any child."""
    task, parent = ops.session()
    ops.desk.execute("UPDATE hub.task SET placement_device_id = %s WHERE id = %s", ops.device.id, task)
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert _device_of(ops, answer["child_session_id"]) == ops.scene.other_device.id


def test_short_and_room_are_the_terms_of_the_really_free_ram(ops: Ops) -> None:
    """Short and `room` on their own (ADR-631 section 1 as ADR-2928 amended it): short is a really free RAM below a
    tenth while a work start waits long; room is the really free RAM for a child beyond the bookings, whatever the
    warning. The load score is part of neither: it decides who is eligible and the order
    (`agent_hub.capacity.room.eligible`)."""
    budget = {**CAPACITY, "vm_memory_budget_mib": BUDGET}
    fits = {**budget, "memory_free_mib": BUDGET, "memory_measured_free_mib": 2 * placement.CHILD_MIB}
    warned = {**budget, "memory_free_mib": 1024, "memory_measured_free_mib": 1024}
    other = ops.scene.other_device
    now = ops.hub.clock()

    def short(capacity: dict[str, int], *, waited: float | None) -> bool:
        ops.desk.set_capacity(other, capacity)
        ops.desk.execute("DELETE FROM hub.device_vm_queue WHERE device_id = %s", other.id)
        if waited is not None:
            _queue(ops, other, waited=waited)
        with ops.hub.pool.connection() as connection:
            return capacity_room.is_short(capacity_room.device(connection, other.id, now))

    def candidate(capacity: dict[str, int]) -> Candidate:
        return Candidate(other.id, True, Capacity.of(capacity))

    slow = capacity_room.SLOW_QUEUE_SECONDS + 5
    assert short(warned, waited=slow) is True
    assert short(warned, waited=None) is False  # its RAM is short, but no work start waits
    assert short(warned, waited=capacity_room.SLOW_QUEUE_SECONDS - 5) is False  # nor long enough
    assert short(fits, waited=slow) is False  # a waiting start alone
    with ops.hub.pool.connection() as connection:
        assert placement.room(connection, candidate(fits), now) is True
        assert placement.room(connection, candidate(warned), now) is False
        tight = {**fits, "memory_measured_free_mib": placement.CHILD_MIB - 1}
        assert placement.room(connection, candidate(tight), now) is False


def _sent(ops: Ops, call: Callable[[Any], Any]) -> tuple[list[str], Any]:
    """The statements `call` sends on a connection of the hub's pool, counted at the connection, and its result."""
    found: list[str] = []
    with ops.hub.pool.connection() as connection:
        execute = connection.execute

        def counted(query: Any, *args: Any, **kwargs: Any) -> Any:
            found.append(str(query))
            return execute(query, *args, **kwargs)

        connection.execute = counted
        try:
            return found, call(connection)
        finally:
            del connection.execute


@pytest.mark.parametrize("setting", [False, True], ids=["task_model", "subagent_setting"])
def test_the_bookings_of_a_childs_candidates_are_read_at_once(ops: Ops, setting: bool) -> None:
    """ADR-1191: the room of a child's candidates (`placement.with_room`, which the first placement and
    `child_retry.fitting` use) reads the bookings of all of them at once (`capacity_room.booked_many`), so one candidate
    and 300 cost the same statements, and so do one task and six that a move books there (`capacity_room.need_many`);
    the outcome and its order are those of `capacity_room.booked_mib` per candidate, and a move booked on the scene's
    other device still leaves it no room."""
    budget = {**CAPACITY, "vm_memory_budget_mib": BUDGET}
    fits = Capacity.of({**budget, "memory_free_mib": 2 * placement.CHILD_MIB})
    warned = Capacity.of({**budget, "memory_free_mib": 1024})
    other = ops.scene.other_device
    _moving_task, moving_session = ops.session()
    # a move booked on the other device: it leaves no room there for a child (`capacity_room.booked_mib`)
    ops.desk.execute(
        "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_cut = false,"
        " release_need_mib = %s WHERE id = %s",
        other.id,
        ops.hub.clock(),
        2 * placement.CHILD_MIB,
        moving_session,
    )
    many = [Candidate(other.id, True, fits), Candidate(ops.device.id, True, fits)] + [
        Candidate(new_id(), True, warned if index % 3 == 0 else fits) for index in range(298)
    ]
    now = ops.hub.clock()

    def sent(call: Callable[[Any], Any]) -> tuple[list[str], Any]:
        return _sent(ops, call)

    # one candidate - the one with the booked move, so both read its task's need - against all 300
    one, _ = sent(lambda connection: placement.with_room(connection, many[:1], now))
    alls, chosen = sent(lambda connection: placement.with_room(connection, many, now))
    assert len(alls) == len(one), (one, alls)
    with ops.hub.pool.connection() as connection:
        each = [
            item
            for item in many
            if capacity_room.has_room(
                item, placement.CHILD_MIB, capacity_room.booked_mib(connection, item.device_id, now)
            )
        ]
    found = [item.device_id for item in chosen]
    assert found == [item.device_id for item in each]
    assert other.id not in found, found
    assert ops.device.id in found, found
    assert len(found) == 1 + 2 * 298 // 3, len(found)
    # the filter of a child placed later reads every condition for all candidates at once as well; whether the parent's
    # device takes one is one read more, whatever their number (`child_retry.taking`), and devices the hub does not know
    # announced nothing it would leave out
    fitting = child_retry.fitting
    one, _ = sent(lambda connection: fitting(connection, many[1:3], ops.device.id, now, setting=setting, attempt=False))
    alls, _ = sent(lambda connection: fitting(connection, many[1:], ops.device.id, now, setting=setting, attempt=False))
    assert len(alls) == len(one), (one, alls)
    # five more tasks a move books on the other device: their needs are read in one batch (`capacity_room.need_many`),
    # so the placement sends the same statements as with one moving task, with the same outcome
    single, _ = sent(lambda connection: placement.with_room(connection, many, now))
    for _index in range(5):
        _task, session = ops.session()
        ops.desk.execute(
            "UPDATE hub.session SET release_target = %s, release_requested_at = %s, release_cut = false,"
            " release_need_mib = %s WHERE id = %s",
            other.id,
            now,
            placement.CHILD_MIB,
            session,
        )
    moving, again = sent(lambda connection: placement.with_room(connection, many, now))
    assert len(moving) == len(single), (single, moving)
    assert [item.device_id for item in again] == found


def test_a_move_booked_on_a_device_leaves_a_child_no_room_there(ops: Ops) -> None:
    """The bookings of the moves count for a child placement (`agent_hub.capacity.room.booked_mib`, ADR-631 section
    1): an open release mark whose target is `other_device` books the moving task's need there, so the child goes to
    the next device of the order with room, the parent's; once the mark is cleared, the next child goes to the first
    device of the order again. The children themselves count once (`room.unstarted_mib` is `placement.booked_mib`)."""
    _task, parent = ops.session()
    _moving_task, moving_session = ops.session()
    other = ops.scene.other_device
    _capacity(ops, ops.device, children=5)
    ops.occupy(ops.device, 4)  # the parent's device comes after `other_device` in the order (ADR-1452)
    _capacity(ops, other, children=1.5)
    now = ops.hub.clock()
    ops.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
        " release_need_mib = %s WHERE id = %s",
        now,
        other.id,
        placement.CHILD_MIB,
        moving_session,
    )
    with ops.hub.pool.connection() as connection:
        assert capacity_room.booked_mib(connection, other.id, now) == placement.CHILD_MIB
    first = ops.decide(parent, SUBAGENT)[1]
    assert (first.get("child_elsewhere"), _device_of(ops, first["child_session_id"])) == (None, ops.device.id)
    ops.desk.execute("UPDATE hub.session SET release_closed_at = %s WHERE id = %s", now, moving_session)
    ops.unawaited()
    second = ops.decide(parent, SUBAGENT)[1]
    assert (second.get("child_elsewhere"), _device_of(ops, second["child_session_id"])) == (True, other.id)
    with ops.hub.pool.connection() as connection:
        assert capacity_room.unstarted_mib(connection, other.id, now) == placement.CHILD_MIB
        assert capacity_room.booked_mib(connection, other.id, now) == placement.CHILD_MIB  # the child, once


def test_children_spread_as_their_bookings_fill_the_devices(ops: Ops) -> None:
    """Many requests at once: a child placed elsewhere is booked there until its device reported the child's VM and
    then a capacity report newer than that (review of #675: before, the device's free RAM does not show the VM). The
    parent's device has room but comes later in the order (rule E-92: it takes a child only by the order)."""
    task, parent = ops.session()
    other = ops.scene.other_device
    _capacity(ops, ops.device, children=8)
    ops.occupy(ops.device, 8)  # the parent's device comes after `other_device` in the order (ADR-1452)
    _capacity(ops, other, children=1.5)
    first = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    ops.unawaited()
    second = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert (_device_of(ops, first), _device_of(ops, second)) == (other.id, ops.device.id)
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, other.id) == placement.CHILD_MIB
    # its device starts it and reports its VM, but no capacity report newer than that: two more placements in that
    # window still find it booked
    ops.scene.sessions[first] = (task, ops.desk.wg)
    seq = ops.outbox.position(other) + 1
    assert ops.outbox.statuses(
        ops.outbox.transition(seq, first, "vm_assigning"),
        ops.outbox.transition(seq + 1, first, "vm_ready"),
        device=other,
    ) == [(seq, "ok", None), (seq + 1, "ok", None)]
    third = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    fourth = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert (_device_of(ops, third), _device_of(ops, fourth)) == (ops.device.id, ops.device.id)
    # the device's next capacity report shows the child's VM: its booking ends
    ops.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", ops.desk.vm(other, "running"), first)
    ops.hub.clock.advance(1)
    _settled(ops)
    ops.desk.online(
        other,
        {
            **CAPACITY,
            "vm_memory_budget_mib": BUDGET,
            "memory_free_mib": int(1.5 * placement.CHILD_MIB),
            "memory_measured_free_mib": int(1.5 * placement.CHILD_MIB),
        },
    )
    ops.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", ops.hub.clock(), other.id)
    fifth = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert _device_of(ops, fifth) == other.id


# --- instructions -------------------------------------------------------------------------------------------------


def test_an_instruction_is_routed_to_the_childs_device_and_completed_on_acceptance(
    ops: Ops, published: MemoryPublisher
) -> None:
    _task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    # the child's device started it: the request is accepted
    assert _route(ops, request, child, "accepted", other) == [(1, "ok", None)]
    instruct = ops.decide(parent, "subagent.instruct")[0]
    published.clear()
    assert _route(ops, instruct, child) == [(ops.outbox.position(), "ok", None)]
    assert reconciled(published) == [other.id]
    params = ops.desk.rows("SELECT params_event_id::text FROM hub.operation WHERE id = %s", instruct)[0][0]
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert listed[child]["child_prompts"] == [
        {"operation_id": instruct, "params_event_id": params, "triggered_by": None}
    ]
    # a repeated item changes nothing
    assert _route(ops, instruct, child)[0][1] == "ok"
    assert ops.desk.rows("SELECT count(*) FROM hub.child_prompt WHERE operation_id = %s", instruct) == [(1,)]
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, ops.scene.sessions[parent][0]) == "remote_child"
    published.clear()
    assert _route(ops, instruct, child, "accepted", other)[0][1] == "ok"
    assert reconciled(published) == [ops.device.id]
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert listed[child]["parent_elsewhere"] is True
    assert "child_prompts" not in listed[child]
    assert _state(ops, ops.device)["remote_children"] == [
        {"session_id": child, "parent_session_id": parent, "state": "requested", "accepted": [instruct]}
    ]
    # once the parent's device completed the operation, it is no longer listed
    ops.finish(instruct)
    assert "accepted" not in _state(ops, ops.device)["remote_children"][0]


def test_the_hub_takes_a_child_prompt_only_from_the_parents_device_for_its_own_child(ops: Ops) -> None:
    task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    instruct = ops.decide(parent, "subagent.instruct")[0]
    # another device than the parent's
    assert _route(ops, instruct, child, device=other)[0][1:] == ("rejected", "forbidden")
    # a session that is not the writer's child: a second main session of another task
    _task2, stranger = ops.session()
    assert _route(ops, instruct, stranger)[0][1:] == ("rejected", "forbidden")
    # an unknown operation or child
    assert _route(ops, new_id(), child)[0][1:] == ("rejected", "not_found")
    assert _route(ops, instruct, new_id())[0][1:] == ("rejected", "not_found")
    # another operation type, and a child on the parent's own device
    comment = ops.decide(parent, "github.comment")[0]
    assert _route(ops, comment, child)[0][1:] == ("rejected", "request_invalid")
    _capacity(ops, ops.device, children=3)
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    ops.occupy(ops.scene.other_device, 3)  # the parent's device is the less occupied one (ADR-1452)
    ops.unawaited()
    local = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert _device_of(ops, local) == ops.device.id
    other_instruct = ops.decide(parent, "subagent.instruct")[0]
    assert _route(ops, other_instruct, local)[0][1:] == ("rejected", "request_invalid")
    # an acceptance only from the child's device, for an instruction routed to it
    assert _route(ops, request, child, "accepted")[0][1:] == ("rejected", "forbidden")
    assert _route(ops, instruct, child, "accepted", other)[0][1:] == ("rejected", "not_found")
    assert _route(ops, request, new_id(), "accepted", other)[0][1:] == ("rejected", "not_found")
    bad = _route(ops, request, child, "accepted", other)
    assert bad[0][1] == "ok"
    assert ops.desk.rows("SELECT count(*) FROM hub.child_prompt") == [(1,)]
    assert task == ops.scene.sessions[child][0]


def test_an_instruction_to_an_ended_child_is_recorded_without_effect(ops: Ops) -> None:
    _task, parent, _request, child = _remote_child(ops)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", child)
    instruct = ops.decide(parent, "subagent.instruct")[0]
    assert _route(ops, instruct, child)[0][1] == "ok"
    assert ops.desk.rows("SELECT accepted_at FROM hub.child_prompt WHERE operation_id = %s", instruct) == [(None,)]


def _finished_child(ops: Ops) -> tuple[str, str, str]:
    """A main session and a subagent of it whose turn ended longer ago than the bound: `(task, parent, child)`."""
    task, parent = ops.session()
    child, now = _child(ops.desk, parent), ops.hub.clock()
    _moved(ops.desk, child, "working", now - 2 * DELIVERY_BOUND)
    _moved(ops.desk, child, "idle", now - DELIVERY_BOUND)
    ops.desk.online(ops.device)
    return task, parent, child


def _end_finished(ops: Ops, task: str, child: str) -> bool:
    return finished._end(ops.hub.app.state.hub, UUID(child), UUID(task), ops.hub.clock())


@pytest.mark.parametrize("known", ["stopped", "window over"])
def test_an_instruction_that_meets_the_end_of_a_subagent_waits_until_its_device_knows(ops: Ops, known: str) -> None:
    """ADR-4700 amendment PR-5811: the hub committed `stopping` and the device has not read it, so its runner would hand
    the instruction to the guest it is about to stop. Red before: the instruction was accepted in between."""
    task, parent, child = _finished_child(ops)
    body = ops.request(parent, "subagent.instruct")
    assert _end_finished(ops, task, child)
    refused = ops.register(body)
    assert (refused.status_code, refused.json(), refused.headers["retry-after"]) == (503, {"error": "unavailable"}, "1")
    assert ops.desk.rows("SELECT count(*) FROM hub.operation WHERE session_id = %s", parent) == [(0,)]
    # what gives a subagent no work is decided as before
    assert ops.decide(parent, "subagent.stop")[1] == {"state": "accepted"}
    local = ops.decide(parent, "subagent.instruct", local_check="rejected", error_code="not_found")[1]
    assert local["state"] == "rejected"
    if known == "stopped":
        ops.desk.transition(child, "stopped")
    else:
        ops.hub.clock.advance(marks.DELIVERY_WINDOW)
        ops.desk.online(ops.device)
    again = ops.register(body)
    assert (again.status_code, again.json()) == (200, {"state": "accepted"})


def test_an_instruction_registered_before_the_end_keeps_the_subagent(ops: Ops) -> None:
    """The other order: the registration and the end hold the same lock, and the end judges once more under it."""
    task, parent, child = _finished_child(ops)
    ops.decide(parent, "subagent.instruct")
    assert not _end_finished(ops, task, child)
    assert ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", child) == [("idle",)]


@pytest.mark.parametrize("first", ["accepted", "refused"])
def test_only_the_first_answer_of_an_instruction_tells_the_parents_device(
    ops: Ops, published: MemoryPublisher, first: str
) -> None:
    """The child's device answers again with every reconcile while the hub still lists the instruction. A hint for each
    repetition made the parent's device reconcile and answer its own ones again (production, 2026-12-31)."""
    _task, _parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    row = "SELECT accepted_at, refusal FROM hub.child_prompt WHERE operation_id = %s"

    def answer(step: str) -> list[Any]:
        code = {"code": "timeout"} if step == "refused" else {}
        body = {"operation_id": request, "session_id": child, "step": step, "at": ops.outbox.now(-0.01), **code}
        return ops.outbox.statuses(item(ops.outbox.position(other) + 1, "child_prompt", body), device=other)

    published.clear()
    assert answer(first) == [(1, "ok", None)]
    assert reconciled(published) == [ops.device.id]
    [(accepted_at, refusal)] = kept = ops.desk.rows(row, request)
    assert (accepted_at is not None, refusal) == ((True, None) if first == "accepted" else (False, "timeout"))
    published.clear()
    assert [answer(step)[0][1:] for step in ("accepted", "refused")] == [("ok", None)] * 2
    assert reconciled(published) == []
    assert ops.desk.rows(row, request) == kept


def test_the_answers_of_instructions_share_a_part_with_events(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each run of them ended two parts of a push, so a push stored few items (`agent_hub.outbox.process`, rule 2)."""
    counts = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", counts)
    _task, _parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    session = ops.outbox.session(other)[1]
    body = {"operation_id": request, "session_id": child, "step": "accepted", "at": ops.outbox.now(-0.01)}
    items = [
        ops.outbox.output(seq, session, other) if seq % 2 else item(seq, "child_prompt", body) for seq in range(1, 12)
    ]
    assert ops.outbox.statuses(*items, device=other) == [(seq, "ok", None) for seq in range(1, 12)]
    assert {number: count for number, count in counts.snapshot()[0].items() if count} == {1: 1}
    assert ops.desk.rows("SELECT accepted_at IS NOT NULL FROM hub.child_prompt WHERE operation_id = %s", request) == [
        (True,)
    ]


@pytest.mark.parametrize("kind", ["subagent.instruct", "subagent.stop"])
def test_a_routed_instruction_shares_a_part_with_events(
    ops: Ops, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The step `routed` takes the child's task and session behind the audit lock of the part and has the effects it has
    alone: an instruction is recorded and announced to the child's device, a stop ends the child."""
    counts = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", counts)
    _task, parent, _request, child = _remote_child(ops)
    other = ops.scene.other_device
    operation = ops.decide(parent, kind)[0]
    session = ops.outbox.session()[1]
    first = ops.outbox.position() + 1
    body = {"operation_id": operation, "session_id": child, "step": "routed", "at": ops.outbox.now(-0.01)}
    before = counts.snapshot()[0]
    published.clear()
    items = [
        ops.outbox.output(first, session),
        item(first + 1, "child_prompt", body),
        ops.outbox.output(first + 2, session),
    ]
    assert ops.outbox.statuses(*items) == [(first + at, "ok", None) for at in range(3)]
    after = counts.snapshot()[0]
    assert {number: after[number] - before[number] for number in after if after[number] > before[number]} == {1: 1}
    [(accepted,)] = ops.desk.rows(
        "SELECT accepted_at IS NOT NULL FROM hub.child_prompt WHERE operation_id = %s", operation
    )
    stopped = kind == "subagent.stop"
    assert (accepted, ops.desk.session(child)["state"] == "stopping") == (stopped, stopped)
    assert (other.id in reconciled(published)) is not stopped
    assert hints(published, other, "session.control") == (
        [{"type": "session.control", "session_id": child, "action": "stop"}] if stopped else []
    )


def test_the_instructions_of_a_part_with_events_count_as_its_reports(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """`REPORTS_MOST` bounds them together with the other reports: the audit row over it begins the next part."""
    counts = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", counts)
    _task, _parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    session = ops.outbox.session(other)[1]
    body = {"operation_id": request, "session_id": child, "step": "accepted", "at": ops.outbox.now(-0.01)}
    most = process.REPORTS_MOST
    full = [ops.outbox.output(1, session, other), *(item(seq, "child_prompt", body) for seq in range(2, most + 2))]
    assert ops.outbox.ok(*full, device=other)["acked_through"] == most + 1
    assert {number: count for number, count in counts.snapshot()[0].items() if count} == {1: 1}
    over = [
        ops.outbox.output(most + 2, session, other),
        *(item(seq, "child_prompt", body) for seq in range(most + 3, 2 * most + 3)),
        ops.outbox.audit(
            2 * most + 3, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device"
        ),
    ]
    assert ops.outbox.ok(*over, device=other)["acked_through"] == 2 * most + 3
    assert {number: count for number, count in counts.snapshot()[0].items() if count} == {1: 1, 2: 1}


def test_an_answer_beside_an_event_waits_for_the_audit_lock_without_the_instructions_row(ops: Ops) -> None:
    """The next attempt of a refused child writes that row behind the audit lock: it can never wait for the push that
    waits for this lock, and no append of the workgroup waits for the push either."""
    _task, _parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    session = ops.outbox.session(other)[1]
    body = {"operation_id": request, "session_id": child, "step": "accepted", "at": ops.outbox.now(-0.01)}
    items = [ops.outbox.output(1, session, other), item(2, "child_prompt", body)]
    answers: list[int] = []
    pushing = threading.Thread(target=lambda: answers.append(ops.outbox.push(*items, device=other).status_code))
    pool = ops.hub.pool
    with pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        pushing.start()
        until_waiting(pool, what="the push (for the audit lock)")
        with pool.connection() as beside, beside.transaction():
            beside.execute("SELECT 1 FROM hub.child_prompt WHERE operation_id = %s FOR UPDATE NOWAIT", (request,))
            beside.execute("SELECT seq FROM hub.scope_head WHERE scope_id = %s FOR UPDATE NOWAIT", (ops.desk.wg,))
    pushing.join(30)
    assert answers == [200]


def test_a_stop_of_the_parent_stops_the_child_on_its_device(ops: Ops, published: MemoryPublisher) -> None:
    _task, parent, _request, child = _remote_child(ops)
    stop = ops.decide(parent, "subagent.stop")[0]
    published.clear()
    assert _route(ops, stop, child)[0][1] == "ok"
    assert ops.desk.session(child)["state"] == "stopping"
    assert hints(published, ops.scene.other_device, "session.control") == [
        {"type": "session.control", "session_id": child, "action": "stop"}
    ]
    assert ops.desk.rows("SELECT accepted_at IS NOT NULL FROM hub.child_prompt WHERE operation_id = %s", stop) == [
        (True,)
    ]
    listed = {entry["session_id"]: entry for entry in _state(ops, ops.scene.other_device)["sessions"]}
    assert listed[child]["state"] == "stopping"
    assert _state(ops, ops.device)["remote_children"][0]["state"] == "stopping"
    # a second stop finds the child ending: recorded, nothing stopped again
    again = ops.decide(parent, "subagent.stop")[0]
    published.clear()
    assert _route(ops, again, child)[0][1] == "ok"
    assert hints(published, ops.scene.other_device, "session.control") == []
    assert ops.desk.rows("SELECT accepted_at IS NOT NULL FROM hub.child_prompt WHERE operation_id = %s", again) == [
        (True,)
    ]


def test_only_instructions_are_listed_accepted_or_refused_never_a_stop_or_the_request(ops: Ops) -> None:
    """Review 2 of #675 at 2be6ce1e: `remote_children[].accepted` and `refused` hold only `subagent.instruct`
    operations (the contract): neither a routed stop, which the hub marks accepted itself, nor a refused request."""
    _task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    seq = ops.outbox.position(other) + 1
    body = {"operation_id": request, "session_id": child, "step": "refused", "code": "timeout", "at": ops.outbox.now()}
    assert ops.outbox.statuses(item(seq, "child_prompt", body), device=other) == [(seq, "ok", None)]
    assert ops.desk.rows("SELECT refusal FROM hub.child_prompt WHERE operation_id = %s", request) == [("timeout",)]
    instruct = ops.decide(parent, "subagent.instruct")[0]
    _route(ops, instruct, child)
    _route(ops, instruct, child, "accepted", other)
    stop = ops.decide(parent, "subagent.stop")[0]
    assert _route(ops, stop, child)[0][1] == "ok"
    assert ops.desk.rows("SELECT accepted_at IS NOT NULL FROM hub.child_prompt WHERE operation_id = %s", stop) == [
        (True,)
    ]
    assert {ops.state(stop), ops.state(request)} <= set(remote.LIVE)
    assert _state(ops, ops.device)["remote_children"] == [
        {"session_id": child, "parent_session_id": parent, "state": "stopping", "accepted": [instruct]}
    ]


def test_a_remote_child_ends_with_its_parent(ops: Ops, published: MemoryPublisher) -> None:
    _task, parent, _request, child = _remote_child(ops)
    published.clear()
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(
        ops.outbox.transition(seq, parent, "stopping"), ops.outbox.transition(seq + 1, parent, "stopped")
    ) == [(seq, "ok", None), (seq + 1, "ok", None)]
    assert ops.desk.session(child)["state"] == "stopping"
    assert hints(published, ops.scene.other_device, "session.control") == [
        {"type": "session.control", "session_id": child, "action": "stop"}
    ]
    # the child's device ends it; the parent's device still learns its end for an hour
    seq = ops.outbox.position(ops.scene.other_device) + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, child, "stopped"), device=ops.scene.other_device) == [
        (seq, "ok", None)
    ]
    assert _state(ops, ops.device)["remote_children"] == [
        {"session_id": child, "parent_session_id": parent, "state": "stopped"}
    ]
    ops.hub.clock.advance(remote.RECENT.total_seconds() + 1)
    with ops.hub.pool.connection() as connection:
        assert remote.listing(connection, UUID(ops.device.id), ops.hub.clock()) == []


def test_a_working_remote_child_or_an_unaccepted_instruction_keeps_the_task(ops: Ops) -> None:
    task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device

    def busy() -> str | None:
        with ops.hub.pool.connection() as connection:
            return remote.busy(connection, task)

    assert busy() == "remote_child"  # requested: its start is not accepted yet
    _route(ops, request, child, "accepted", other)
    for state, expected in (("working", "remote_child"), ("idle", None), ("suspended", None)):
        ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, child)
        assert busy() == expected, state
    instruct = ops.decide(parent, "subagent.instruct")[0]
    _route(ops, instruct, child)
    assert busy() == "remote_child"
    _route(ops, instruct, child, "accepted", other)
    assert busy() is None
    # an unanswered instruction keeps the task only while its operation is live
    pending = ops.decide(parent, "subagent.instruct")[0]
    _route(ops, pending, child)
    assert busy() == "remote_child"
    ops.finish(pending, "failed")
    assert busy() is None
    # a child on the parent's device is the device's to judge
    _capacity(ops, ops.device, children=3)
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    ops.occupy(ops.scene.other_device, 3)  # the parent's device is the less occupied one (ADR-1452)
    ops.unawaited()
    local = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", local)
    assert busy() is None


def test_the_hub_never_cuts_a_waiting_turn_of_a_remote_child(ops: Ops) -> None:
    """Section 5: a subagent's turn that waits for a work VM is never cut; only a main session's turn is. The hub has
    no request for a child: the device state of the child's device carries no `release`."""
    _task, _parent, _request, child = _remote_child(ops)
    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", child)
    _queue(ops, ops.scene.other_device, waited=capacity_room.SLOW_QUEUE_SECONDS + 5)
    listed = {entry["session_id"]: entry for entry in _state(ops, ops.scene.other_device)["sessions"]}
    assert "release" not in listed[child]


def test_a_child_its_device_never_started_releases_its_booking_and_is_listed_failed(ops: Ops) -> None:
    """The child's device fails a placed child whose request never arrived (`agent_start_failed`): the booking ends,
    and the parent's device sees the end (and fails its request with it)."""
    _task, parent, _request, child = _remote_child(ops)
    other = ops.scene.other_device
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, other.id) == placement.CHILD_MIB
    seq = ops.outbox.position(other) + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, child, "failed", "agent_start_failed"), device=other) == [
        (seq, "ok", None)
    ]
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, other.id) == 0
        assert remote.busy(connection, ops.scene.sessions[parent][0]) is None
    assert _state(ops, ops.device)["remote_children"] == [
        {"session_id": child, "parent_session_id": parent, "state": "failed"}
    ]


def test_a_job_of_an_idle_remote_child_keeps_the_task(ops: Ops) -> None:
    """ADR-631 section 5: the child's device reports `jobs` with the child's state; a job keeps the task also while the
    child is idle, until the device reports it ended or the child ends."""
    task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)

    def busy() -> str | None:
        with ops.hub.pool.connection() as connection:
            return remote.busy(connection, task)

    def report(state: str, **extra: Any) -> None:
        seq = ops.outbox.position(other) + 1
        assert ops.outbox.statuses(ops.outbox.transition(seq, child, state, **extra), device=other) == [
            (seq, "ok", None)
        ]

    report("vm_assigning")
    report("working")
    report("idle", jobs=True)
    assert busy() == "remote_child"
    report("idle", jobs=True)  # the current state again with the same report changes nothing
    assert ops.desk.rows("SELECT count(*) FROM hub.child_jobs WHERE session_id = %s", child) == [(1,)]
    report("suspended")  # a transition without the field keeps the report
    assert busy() == "remote_child"
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert listed[child]["jobs"] is True  # listed back, so the device reports again what the hub did not take
    report("suspended", jobs=False)
    assert busy() is None
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert "jobs" not in listed[child]
    report("suspended", jobs=True)
    report("stopped")
    assert busy() is None  # an ended child keeps nothing
    # a report for a session on its parent's device is no remote child's
    _capacity(ops, ops.device, children=3)
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    ops.occupy(ops.scene.other_device, 3)  # the parent's device is the less occupied one (ADR-1452)
    ops.unawaited()
    local = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, local, "vm_assigning", jobs=True)) == [(seq, "ok", None)]
    assert ops.desk.rows("SELECT count(*) FROM hub.child_jobs WHERE session_id = %s", local) == [(0,)]


def test_an_ended_run_of_jobs_stays_stored_and_a_new_run_opens_a_new_row(ops: Ops) -> None:
    """Review 1 of #675, E-66 (the hub does not delete): the end of a run of jobs marks its row, a repeated running
    report keeps the first `reported_at`, and a running report after the end opens a new row."""
    task, _parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)

    def report(state: str, **extra: Any) -> None:
        seq = ops.outbox.position(other) + 1
        assert ops.outbox.statuses(ops.outbox.transition(seq, child, state, **extra), device=other) == [
            (seq, "ok", None)
        ]

    def runs() -> list[tuple[Any, ...]]:
        found: list[tuple[Any, ...]] = ops.desk.rows(
            "SELECT reported_at, ended_at FROM hub.child_jobs WHERE session_id = %s ORDER BY reported_at, id", child
        )
        return found

    report("vm_assigning")
    report("working")
    report("idle", jobs=True)
    [(first, ended)] = runs()
    assert ended is None
    report("idle", jobs=True)  # a repeated report keeps the first time
    assert runs() == [(first, None)]
    report("suspended", jobs=False)
    [(kept, ended)] = runs()
    assert kept == first  # the ended run stays stored with its first report and its end
    assert ended is not None
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) is None
    report("suspended", jobs=False)  # a second end changes nothing
    assert runs() == [(first, ended)]
    report("idle", jobs=True)
    [old, new] = runs()  # a new run opens a new row
    assert old == (first, ended)
    assert new[1] is None
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) == "remote_child"
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert listed[child]["jobs"] is True


def test_only_an_accepted_or_executing_operation_is_routed_or_listed(ops: Ops) -> None:
    """Review of #675: an instruction whose operation the hub refused, or that ended, is neither taken nor listed."""
    _task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)
    denied = ops.decide(parent, "subagent.instruct", local_check="rejected", error_code="params_invalid")
    assert ops.state(denied[0]) == "rejected"
    assert _route(ops, denied[0], child)[0][1:] == ("rejected", "request_invalid")
    failed = ops.decide(parent, "subagent.instruct")[0]
    ops.finish(failed, "failed")
    assert _route(ops, failed, child)[0][1:] == ("rejected", "request_invalid")
    # routed while live, then ended at the parent's device: no longer listed to the child's device
    live = ops.decide(parent, "subagent.instruct")[0]
    _route(ops, live, child)
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert [item["operation_id"] for item in listed[child]["child_prompts"]] == [live]
    ops.finish(live, "failed")
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert "child_prompts" not in listed[child]


def test_an_instruction_refused_for_good_is_listed_to_the_parent_and_releases_the_task(ops: Ops) -> None:
    task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)
    ops.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", child)
    instruct = ops.decide(parent, "subagent.instruct")[0]
    _route(ops, instruct, child)
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) == "remote_child"
    seq = ops.outbox.position(other) + 1
    body = {
        "operation_id": instruct,
        "session_id": child,
        "step": "refused",
        "code": "not_found",
        "at": ops.outbox.now(),
    }
    assert ops.outbox.statuses(item(seq, "child_prompt", body), device=other) == [(seq, "ok", None)]
    # the first answer counts: a later acceptance changes nothing
    assert _route(ops, instruct, child, "accepted", other)[0][1] == "ok"
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) is None
    assert _state(ops, ops.device)["remote_children"] == [
        {
            "session_id": child,
            "parent_session_id": parent,
            "state": "idle",
            "refused": [{"operation_id": instruct, "code": "not_found"}],
        }
    ]
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert "child_prompts" not in listed[child]
    ops.finish(instruct, "failed")
    assert "refused" not in _state(ops, ops.device)["remote_children"][0]


def test_each_list_of_a_child_holds_at_most_its_bound_oldest_first(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The contract's `maxItems` (100): `child_prompts`, `accepted` and `refused` of a child, oldest first."""
    monkeypatch.setattr(remote, "LIST_MAX", 2)
    _task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)
    made = []
    for _ in range(3):
        made.append(ops.decide(parent, "subagent.instruct")[0])
        _route(ops, made[-1], child)
        ops.hub.clock.advance(0.01)
    listed = {entry["session_id"]: entry for entry in _state(ops, other)["sessions"]}
    assert [entry["operation_id"] for entry in listed[child]["child_prompts"]] == made[:2]
    for operation in made:
        _route(ops, operation, child, "accepted", other)
    assert _state(ops, ops.device)["remote_children"][0]["accepted"] == made[:2]
    refused = []
    for _ in range(3):
        refused.append(ops.decide(parent, "subagent.instruct")[0])
        _route(ops, refused[-1], child)
        seq = ops.outbox.position(other) + 1
        body = {"operation_id": refused[-1], "session_id": child, "step": "refused", "code": "upstream_error"}
        body["at"] = ops.outbox.now()
        ops.outbox.statuses(item(seq, "child_prompt", body), device=other)
        ops.hub.clock.advance(0.01)
    found = _state(ops, ops.device)["remote_children"][0]["refused"]
    assert [entry["operation_id"] for entry in found] == refused[:2]


def test_a_child_prompt_is_never_a_prompt_of_a_main_session(ops: Ops) -> None:
    """The instruction travels in the parent's `operation.params`, never as a `prompt` event: `task_prompts` (the
    routing of `pending_prompts`) never sees it, on either device."""
    _task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    _route(ops, request, child, "accepted", other)
    instruct = ops.decide(parent, "subagent.instruct")[0]
    _route(ops, instruct, child)
    for device in (ops.device, other):
        state = _state(ops, device)
        assert state["pending_prompts"] == []
        assert all(instruct not in ids for ids in state["delivered_prompt_event_ids"].values())


def test_the_booking_hook_counts_every_child_on_its_device_until_it_shows(ops: Ops) -> None:
    """Review 2 of #675 (ADR-631 section 7.1): a child kept with its parent is booked on the parent's device like one
    placed elsewhere; never the parent itself, never an ended child."""
    task, parent, _request, child = _remote_child(ops)
    _capacity(ops, ops.device, children=3)
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    ops.occupy(ops.scene.other_device, 3)  # the parent's device is the less occupied one (ADR-1452)
    ops.unawaited()
    local = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert _device_of(ops, local) == ops.device.id
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, ops.scene.other_device.id) == placement.CHILD_MIB
        assert placement.booked_mib(connection, ops.device.id) == placement.CHILD_MIB
        assert remote.elsewhere(connection, child) is True
        assert remote.elsewhere(connection, local) is False
        assert remote.elsewhere(connection, new_id()) is False
    # its device reports the VM and then its capacity: the booking ends; an ended child is never booked
    ops.scene.sessions[local] = (task, ops.desk.wg)
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(
        ops.outbox.transition(seq, local, "vm_assigning"), ops.outbox.transition(seq + 1, local, "vm_ready")
    ) == [(seq, "ok", None), (seq + 1, "ok", None)]
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, ops.device.id) == placement.CHILD_MIB
    ops.hub.clock.advance(1)
    ops.desk.online(ops.device, {**CAPACITY, "vm_memory_budget_mib": BUDGET, "memory_free_mib": placement.CHILD_MIB})
    ops.desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", child)
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, ops.device.id) == 0
        assert placement.booked_mib(connection, ops.scene.other_device.id) == 0


def test_many_requests_in_a_row_share_the_vm_the_first_one_waits_for(ops: Ops) -> None:
    """ADR-3028: the parent's device is not short and has room for one session VM (1.5), another device for four; five
    requests in a row stay with their parent, because the next four join the VM the first one waits for, and the five
    book that one VM. Once it is awaited no more the next child needs a VM of its own, which only the other device
    holds. Each VM counts once: its booking, not also the reservation of the sessions without a VM
    (`diskroom.Reserved.booked_memory_mib`)."""
    _task, parent = ops.session()
    other = ops.scene.other_device
    _capacity(ops, ops.device, children=1.5)
    _capacity(ops, other, children=4)
    ops.occupy(other, 1)  # as occupied as the parent's device: the first child stays (ADR-1452)
    _settled(ops)
    children = [ops.decide(parent, SUBAGENT)[1]["child_session_id"] for _ in range(5)]
    assert [_device_of(ops, child) for child in children] == [ops.device.id] * 5
    ops.unawaited()
    assert _device_of(ops, ops.decide(parent, SUBAGENT)[1]["child_session_id"]) == other.id
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, ops.device.id) == placement.CHILD_MIB
        assert placement.booked_mib(connection, other.id) == placement.CHILD_MIB


# --- the parent's device kept on the child (hub migration 20261224133000_session_parent_device_kept) -----------------


def _parent_device(ops: Ops, session: str) -> str | None:
    """`parent_device_id` of the session, the column `remote.LISTING_SQL` reads the device's remote children by."""
    [(found,)] = ops.desk.rows("SELECT parent_device_id::text FROM hub.session WHERE id = %s", session)
    return None if found is None else str(found)


def _remote_of(ops: Ops, device: Actor) -> list[str]:
    """The children the device's state lists as its remote children (`remote_children`)."""
    return [item["session_id"] for item in _state(ops, device)["remote_children"]]


def test_a_child_keeps_its_parents_device_and_a_main_session_none(ops: Ops) -> None:
    """The trigger `session_parent_device` writes the parent's device into a new child (ADR-1191, V1); a main session
    has no parent and keeps NULL; the parent's device lists the child as its remote child."""
    _task, parent, _operation, child = _remote_child(ops)
    assert _parent_device(ops, parent) is None
    assert _parent_device(ops, child) == ops.device.id
    assert child in _remote_of(ops, ops.device)


def test_a_parent_that_moves_takes_its_children_to_its_new_devices_list(ops: Ops) -> None:
    """The trigger `session_children_device` follows a parent to its new device: the child leaves the old device's
    remote children and appears in the new device's."""
    _task, parent, _operation, child = _remote_child(ops)
    third = _third(ops)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", third.id, parent)
    assert _parent_device(ops, child) == third.id
    assert child not in _remote_of(ops, ops.device)
    assert child in _remote_of(ops, third)


def test_a_parent_placed_after_its_child_gives_the_child_its_device(ops: Ops) -> None:
    """A parent without a device (NULL) leaves its children's `parent_device_id` NULL - they are no device's remote
    children -, and its placement writes its device into them."""
    _task, parent, _operation, child = _remote_child(ops)
    ops.desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", parent)
    assert _parent_device(ops, child) is None
    assert child not in _remote_of(ops, ops.device)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, parent)
    assert _parent_device(ops, child) == ops.device.id
    assert child in _remote_of(ops, ops.device)


def test_a_written_parent_device_is_always_the_parents(ops: Ops) -> None:
    """No statement can store another device than the parent's: the trigger replaces a written value, and a changed
    `parent_session_id` takes the new parent's device."""
    _task, parent, _operation, child = _remote_child(ops)
    third = _third(ops)
    ops.desk.execute("UPDATE hub.session SET parent_device_id = %s WHERE id = %s", third.id, child)
    assert _parent_device(ops, child) == ops.device.id
    _other_task, other_parent = ops.session()
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", third.id, other_parent)
    ops.desk.execute("UPDATE hub.session SET parent_session_id = %s WHERE id = %s", other_parent, child)
    assert _parent_device(ops, child) == third.id
    ops.desk.execute("UPDATE hub.session SET parent_session_id = %s WHERE id = %s", parent, child)
    assert _parent_device(ops, child) == ops.device.id


@pytest.mark.usefixtures("child_anywhere_off")
def test_without_room_on_another_device_the_child_stays_with_its_parent_switch_off(ops: Ops) -> None:
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5, low=True)
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert "child_elsewhere" not in answer
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_parent_on_an_older_runner_keeps_its_child_and_gets_no_capacity_move_switch_off(ops: Ops) -> None:
    """ADR-1284 decision 6, protocol compatibility: a runner that has not announced `capacity.move` refuses the answer
    `child_elsewhere`, so its child stays with it although another device has room, and its device state carries no
    `capacity_move`, as before; a current runner gets both."""
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _older(ops, ops.device)
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert "child_elsewhere" not in answer
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id
    assert "capacity_move" not in _state(ops, ops.device)
    assert _state(ops, ops.scene.other_device)["capacity_move"] == {"api": 1}


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_child_never_goes_to_an_older_runner_switch_off(ops: Ops) -> None:
    """The only device with room has not announced `capacity.move` (it would not take a remote child): the child
    stays with its parent."""
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _older(ops, ops.scene.other_device)
    _operation, answer = ops.decide(parent, SUBAGENT)
    assert "child_elsewhere" not in answer
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_child_on_the_subagent_setting_goes_only_to_a_device_that_starts_it_switch_off(ops: Ops) -> None:
    """ADR-1032 section 6, the rule of the task's model (ADR-641, amendment 2026-12-12) for the subagent setting: a
    child that takes the setting is placed on another device only when that device announced `model.access_order`;
    a device that did not is not eligible, so the child stays with its parent."""
    task, parent = ops.session()
    [(owner,)] = ops.desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    ops.desk.execute(
        "INSERT INTO hub.user_settings (user_id, updated_at, subagent_model_id) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET subagent_model_id = EXCLUDED.subagent_model_id",
        owner,
        ops.hub.clock(),
        "claude-sonnet-5-5",
    )
    ops.desk.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, CAPACITY_MOVE], ops.device.id
    )
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [CAPACITY_MOVE], ops.scene.other_device.id)
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=3)
    _operation, kept = ops.decide(parent, SUBAGENT)
    assert kept["state"] == "accepted"
    assert "child_elsewhere" not in kept
    assert _device_of(ops, kept["child_session_id"]) == ops.device.id
    # once the other device announced the feature, the next child goes there
    other = ops.scene.other_device.id
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, CAPACITY_MOVE], other)
    ops.unawaited()
    _operation, moved = ops.decide(parent, SUBAGENT)
    assert moved.get("child_elsewhere") is True
    assert _device_of(ops, moved["child_session_id"]) == other
    assert ops.desk.rows("SELECT subagent_setting_model FROM hub.session WHERE id = %s", moved["child_session_id"]) == [
        ("claude-sonnet-5-5",)
    ]


@pytest.mark.usefixtures("child_anywhere_off")
def test_without_a_device_with_room_the_child_stays_with_its_parent_switch_off(ops: Ops) -> None:
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5)  # its free RAM holds no child
    answer = ops.decide(parent, SUBAGENT)[1]
    assert "child_elsewhere" not in answer
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_closed_parent_device_has_no_room_for_a_new_child_switch_off(ops: Ops) -> None:
    """Review 1 of #675 at f0e999ac (ADR-075 addendum 11 as changed by ADR-631 section 7): a closed
    parent device counts as offline among the scheduler's candidates, so a new child goes to a device with room - and
    with none it still starts on its parent's device, also a closed one."""
    _task, parent = ops.session()
    _capacity(ops, ops.device, children=5)
    _capacity(ops, ops.scene.other_device, children=2)
    _close(ops, ops.device)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert answer.get("child_elsewhere") is True
    assert _device_of(ops, answer["child_session_id"]) == ops.scene.other_device.id
    ops.unawaited()
    _capacity(ops, ops.scene.other_device, children=0.5)  # no room elsewhere any more
    answer = ops.decide(parent, SUBAGENT)[1]
    assert "child_elsewhere" not in answer
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_device_without_the_workgroup_key_is_never_chosen_switch_off(ops: Ops) -> None:
    """A device assigned through the organization only that holds no wrap of the workgroup's key cannot open the
    task (the scheduler's key check)."""
    _task, parent = ops.session()
    other = ops.scene.other_device
    ops.desk.execute(
        "INSERT INTO hub.org_device (org_id, device_id, assigned_seq) VALUES (%s, %s, 1)", ops.desk.org, other.id
    )
    ops.desk.execute("DELETE FROM hub.key_wrap WHERE recipient_id = %s AND scope = 'wg'", other.id)
    _short(ops, ops.device)
    _capacity(ops, other, children=3)
    answer = ops.decide(parent, SUBAGENT)[1]
    assert _device_of(ops, answer["child_session_id"]) == ops.device.id


@pytest.mark.usefixtures("child_anywhere_off")
def test_a_move_booked_on_a_device_leaves_a_child_no_room_there_switch_off(ops: Ops) -> None:
    """The bookings of the moves count for a child placement (`agent_hub.capacity.room.booked_mib`, ADR-631 section
    1): an open release mark whose target is `other_device` books the moving task's need there, so the child of a
    parent on a short device stays with its parent; once the mark is cleared, the next child goes there. The children
    themselves count once (`room.unstarted_mib` is `placement.booked_mib`)."""
    _task, parent = ops.session()
    _moving_task, moving_session = ops.session()
    other = ops.scene.other_device
    _short(ops, ops.device)
    _capacity(ops, other, children=1.5)
    now = ops.hub.clock()
    ops.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
        " release_need_mib = %s WHERE id = %s",
        now,
        other.id,
        placement.CHILD_MIB,
        moving_session,
    )
    with ops.hub.pool.connection() as connection:
        assert capacity_room.booked_mib(connection, other.id, now) == placement.CHILD_MIB
    first = ops.decide(parent, SUBAGENT)[1]
    assert (first.get("child_elsewhere"), _device_of(ops, first["child_session_id"])) == (None, ops.device.id)
    ops.desk.execute("UPDATE hub.session SET release_closed_at = %s WHERE id = %s", now, moving_session)
    ops.unawaited()
    second = ops.decide(parent, SUBAGENT)[1]
    assert (second.get("child_elsewhere"), _device_of(ops, second["child_session_id"])) == (True, other.id)
    with ops.hub.pool.connection() as connection:
        assert capacity_room.unstarted_mib(connection, other.id, now) == placement.CHILD_MIB
        assert capacity_room.booked_mib(connection, other.id, now) == placement.CHILD_MIB  # the child, once


# --- the switch `child_anywhere` off: the statements and decisions of before it -------------------------------------


def _first_child_waiting(ops: Ops) -> tuple[str, str, str]:
    """A first child created without a device while the switch `child_anywhere` is on (the app's switches): task,
    request and child. Both devices announce `subagent.retry`, so the parent's device state lists a `reason`."""
    assert load.child_anywhere()
    _retrying(ops, ops.device, ops.scene.other_device)
    task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5, low=True)
    operation, answer = ops.decide(parent, SUBAGENT)
    child = str(answer["child_session_id"])
    assert _waiting(ops, child)[:3] == (None, "requested", "capacity_exhausted")
    return task, operation, child


def _read_children(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The sessions `child_retry.waiting` is called for from now on, in their order."""
    read: list[str] = []
    real = child_retry.waiting

    def spied(connection: Any, session_id: Any) -> child_retry.Waiting | None:
        read.append(str(session_id))
        return real(connection, session_id)

    monkeypatch.setattr(child_retry, "waiting", spied)
    return read


def test_with_the_switch_off_the_sweep_still_ends_a_first_child_whose_request_ended(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orphan stop does not hang on the switch: a first child created waiting while `child_anywhere` was on whose
    `subagent.request` ended is ended `stopped` by the sweep after the switch went off, so it no longer keeps its
    parent's task busy; the sweep reads it through `child_retry.leftovers`, the one statement it adds while off."""
    task, operation, child = _first_child_waiting(ops)
    ops.desk.execute("UPDATE hub.operation SET state = 'failed', finished_at = now() WHERE id = %s", operation)
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    read = _read_children(monkeypatch)
    jobs.sweep(ops.hub.app.state.hub)
    assert read == [child]
    assert ops.desk.rows("SELECT state, state_reason, device_id FROM hub.session WHERE id = %s", child) == [
        ("stopped", None, None)
    ]
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) is None


def test_waiting_answers_none_for_a_main_session_and_reads_its_waiting_child(ops: Ops) -> None:
    """`child_retry.waiting` (`WAITING_SQL`, joined to the parent and to the `subagent.request`) answers None for a
    session without a parent - the main session of the task - and reads its waiting first child: the parent's device,
    a first child (no attempt) whose request still lives."""
    _task, _operation, child = _first_child_waiting(ops)
    [(parent,)] = ops.desk.rows("SELECT parent_session_id::text FROM hub.session WHERE id = %s", child)
    with ops.hub.pool.connection() as connection:
        assert child_retry.waiting(connection, parent) is None
        read = child_retry.waiting(connection, child)
    assert read is not None
    assert (read.parent_device, read.attempt, read.live) == (ops.device.id, False, True)


@pytest.mark.parametrize("parent_room", [True, False], ids=["parent_has_room", "no_room"])
def test_with_the_switch_off_a_first_child_left_waiting_is_ended_with_its_reason_never_placed(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, parent_room: bool
) -> None:
    """A first child created waiting while `child_anywhere` was on, its request still open, after the switch went
    off: never placed by the rules of a main session and never beside its parent - its parent's runner follows it as
    a child on another device and refuses a child it did not request itself (`subagent_not_requested`), so a start
    there would only fail. Whether the parent's device has room (`parent_has_room`, with room on the other device as
    well) or no device has (`no_room`), the sweep ends it `stopped` with `child_retry.REASON`, so its parent's
    request fails and its task is free."""
    task, _operation, child = _first_child_waiting(ops)
    if parent_room:
        ops.desk.execute("DELETE FROM hub.device_vm_queue")
        _capacity(ops, ops.device, children=5)
        _capacity(ops, ops.scene.other_device, children=3)
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    read = _read_children(monkeypatch)
    jobs.sweep(ops.hub.app.state.hub)
    assert read == [child]
    assert ops.desk.rows("SELECT state, state_reason, device_id FROM hub.session WHERE id = %s", child) == [
        ("stopped", child_retry.REASON, None)
    ]
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) is None
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert listed[child]["state"] == "stopped"


def test_with_the_switch_off_the_remote_listing_sends_no_new_reason(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The parent's `remote_children` names the typed reason of a first child without a device only while the switch
    is on; off, the listing's statement is the one of before (no read of its first transition) and the child carries
    no `reason`."""
    _task, _operation, child = _first_child_waiting(ops)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        listed = {item["session_id"]: item for item in remote.listing(connection, UUID(ops.device.id), now)}
    assert listed[child]["reason"] == "capacity_exhausted"
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    with ops.hub.pool.connection() as connection:
        listed = {item["session_id"]: item for item in remote.listing(connection, UUID(ops.device.id), now)}
    assert listed[child]["state"] == "requested"
    assert "reason" not in listed[child]
    assert "reason" not in {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}[child]


@pytest.mark.parametrize("anywhere", [False, True], ids=["off", "on"])
def test_choosing_a_task_device_never_reruns_the_scheduler_in_the_request(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """`PUT /v1/tasks/{task}/placement`, with the switch on or off: the request runs no pass and queues the workgroup
    on the scheduler's background thread after its commit (ADR-2431: its signal `sessions.waiting`, whose subscriber
    `scheduler_signals.on_waiting` hands it to `on_workgroup`; with the switch on also Review 2 of #2046 at 0420519e,
    finding 4); no request ends a leftover (`reschedule.end_leftovers` is the job's)."""
    task, _parent = ops.session()
    monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
    calls: list[list[UUID]] = []
    queued: list[UUID] = []
    ended: list[Any] = []

    def rerun(_context: Any, wg_ids: Any) -> int:
        calls.append(list(wg_ids))
        return 0

    monkeypatch.setattr(scheduler_reschedule, "reschedule", rerun)
    monkeypatch.setattr(scheduler_reschedule, "end_leftovers", ended.append)
    monkeypatch.setattr(scheduler_signals, "on_workgroup", queued.append)
    response = ops.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None})
    assert response.status_code == 200, response.text
    wg = UUID(ops.desk.wg)
    assert (calls, queued) == ([], [wg])
    assert ended == []


def _main_waiting(ops: Ops) -> str:
    """A main session of another task of the workgroup that waits without a device (the row of a session the scheduler
    has not placed yet, as `Ops.occupy` writes a session), after every re-run the signal thread had queued."""
    other, _main = ops.session()
    session = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, 0, 'requested', %s)",
        session,
        other,
        ops.desk.org,
        ops.desk.wg,
        ops.desk.scene.writer.id,
        ops.hub.clock(),
    )
    scheduler_signals.wait()
    return session


def _turns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The waiting sessions a pass of `reschedule` takes a turn for from now on (`reschedule._turn`), in every
    thread."""
    turned: list[str] = []
    real = scheduler_reschedule._turn

    def spied(context: Any, task_id: Any, session_id: Any, act: Any, **how: Any) -> int:
        turned.append(str(session_id))
        return real(context, task_id, session_id, act, **how)

    monkeypatch.setattr(scheduler_reschedule, "_turn", spied)
    return turned


@pytest.mark.parametrize("held", ["task", "session"])
def test_with_the_switch_on_choosing_a_task_device_never_waits_for_a_row_and_the_signal_thread_runs_the_pass(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    """Review 2 of #2046 at 0420519e, finding 4: with the switch on, another transaction holds the task row or the
    session row (`held`) of another task's main session that waits in the workgroup. `PUT /v1/tasks/{task}/placement`
    answers while the row is held - it runs no pass of the workgroup, which would wait for that row - and queues the
    workgroup on the scheduler's background thread, whose pass takes the waiting session once the holder committed."""
    assert load.child_anywhere()
    task, _parent = ops.session()
    waiting = _main_waiting(ops)
    turned = _turns(monkeypatch)
    answers: list[int] = []
    browser = ops.scene.writer.browser

    def choose() -> None:
        answers.append(browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None}).status_code)

    with psycopg.connect(migrated_db.writer_url) as holder, holder.transaction():
        holder.execute(_HOLD[held], (waiting,))
        request = threading.Thread(target=choose)
        request.start()
        request.join(timeout=30)
        assert not request.is_alive()  # it answered while the row is held: it waited for no row
        assert answers == [200]
    scheduler_signals.wait()
    assert waiting in turned


def test_placement_requests_while_the_signal_worker_is_blocked_keep_one_entry_per_workgroup(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2046 at eb162196, finding 3: while the one worker thread runs a pass of the task's workgroup that
    does not end, repeated `PUT /v1/tasks/{task}/placement` requests and signals of another workgroup leave one pending
    entry per workgroup (each request adds one entry under the lock and walks no backlog). Once the pass ends, the
    workgroup whose requests came while its own pass ran gets one more pass, and the other workgroup gets its pass."""
    assert load.child_anywhere()
    task, _parent = ops.session()
    scheduler_signals.wait()
    # the scene's hub context, bound here and restored after the test: the signals queue nothing without one, and the
    # test hub runs no job that would bind it (Review 1 pass 28 at 38f5a9b2, finding 1)
    monkeypatch.setitem(scheduler_signals._context, "hub", ops.hub.app.state.hub)
    wg, other = UUID(ops.desk.wg), UUID(new_id())
    started, release = threading.Event(), threading.Event()
    passes: list[tuple[str, tuple[Any, ...]]] = []

    def blocked(where: str, params: tuple[Any, ...]) -> None:
        passes.append((where, params))
        started.set()
        release.wait(timeout=30)

    monkeypatch.setattr(scheduler_signals, "run", blocked)
    scheduler_signals.on_workgroup(wg)
    assert started.wait(timeout=30)  # the worker runs the pass of the task's workgroup and does not end it
    browser = ops.scene.writer.browser
    for _ in range(20):
        response = browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None})
        assert response.status_code == 200, response.text
        scheduler_signals.on_workgroup(other)
    by_wg = [entry[1:] for entry in scheduler_signals._STARTING.pending if entry[1] == scheduler_reschedule.BY_WG]
    assert by_wg == [(scheduler_reschedule.BY_WG, (wg,)), (scheduler_reschedule.BY_WG, (other,))]
    release.set()
    scheduler_signals.wait()
    assert [item for item in passes if item[0] == scheduler_reschedule.BY_WG] == [
        (scheduler_reschedule.BY_WG, (wg,)),
        (scheduler_reschedule.BY_WG, (wg,)),
        (scheduler_reschedule.BY_WG, (other,)),
    ]
    assert not scheduler_signals._STARTING.pending


def test_with_the_switch_off_choosing_a_task_device_also_leaves_the_pass_to_the_signal_thread(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2431: with the switch off as well the request runs no pass - it takes no turn of another task's main session
    that waits in the workgroup - and queues one re-run of its workgroup on the signal thread (whose queue records the
    entries here and runs none of them)."""
    task, _parent = ops.session()
    _main_waiting(ops)
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    queued: list[tuple[Any, ...]] = []
    monkeypatch.setattr(scheduler_signals, "_queue", lambda *args, **_lane: queued.append(args))
    turned = _turns(monkeypatch)
    response = ops.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None})
    assert response.status_code == 200, response.text
    assert turned == []
    assert [args[1:] for args in queued if args[1] == scheduler_reschedule.BY_WG] == [
        (scheduler_reschedule.BY_WG, (UUID(ops.desk.wg),))
    ]


class _Counted:
    """A connection of `reschedule` whose statements are written down with the rows each returned (`_counted`);
    everything else is the connection's."""

    def __init__(self, connection: Any, sent: list[tuple[str, int]]) -> None:
        self._connection = connection
        self._sent = sent

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        found = self._connection.execute(query, *args, **kwargs)
        self._sent.append((str(query), found.rowcount))
        return found

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def _counted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """The statements `agent_hub.scheduler.reschedule.reschedule` sends from now on, in every transaction of its own,
    each with the number of rows it returned (psycopg's `rowcount` of a `SELECT`)."""
    sent: list[tuple[str, int]] = []

    @contextmanager
    def counted(pool: Any) -> Iterator[Any]:
        with transaction(pool) as connection:
            yield _Counted(connection, sent)

    monkeypatch.setattr(scheduler_reschedule, "transaction", counted)
    return sent


def _leftover_parent(ops: Ops) -> str:
    """The parent of `_first_child_waiting`, before its first child: every child it requests waits without a device
    while the switch is on."""
    assert load.child_anywhere()
    _retrying(ops, ops.device, ops.scene.other_device)
    _task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5, low=True)
    return parent


def _requested(ops: Ops, parent: str, count: int, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`count` more first children of `parent`, each waiting without a device (the switch on). When it returns, the
    signal thread's re-runs of them are over and it starts no other until the test ends (no bound hub context,
    `agent_hub.scheduler.signals.run`): only the calls of the test re-run the scheduler and send counted statements."""
    made: list[str] = []
    for _ in range(count):
        ops.hub.clock.advance(1)
        made.append(str(ops.decide(parent, SUBAGENT)[1]["child_session_id"]))
    scheduler_signals.wait()
    monkeypatch.delitem(scheduler_signals._context, "hub", raising=False)
    return made


def _states(ops: Ops, children: list[str]) -> list[str]:
    """The states of the children, oldest first."""
    rows = ops.desk.rows("SELECT state FROM hub.session WHERE id = ANY(%s::uuid[]) ORDER BY created_at, id", children)
    return [str(row[0]) for row in rows]


def _examined(
    ops: Ops, statement: str, params: tuple[Any, ...] | dict[str, Any], *, table: str = "session"
) -> tuple[set[str], int]:
    """How `statement` reads `hub.<table>` (`EXPLAIN ANALYZE`, with the scan of the whole table switched off, which the
    planner takes only for a table as small as a test's): the indexes its scans read and the rows of the table they
    examine - returned, or removed again by a filter or a recheck, over all loops (as
    `tests/platform/hub/sessions/test_routing_indexes.py` reads a plan)."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        row = connection.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, params).fetchone()
    assert row is not None
    plan = dict(row[0][0]["Plan"])
    scans = [node for node in _nodes(plan) if node.get("Relation Name") == table]
    indexes: set[str] = set()
    for scan in scans:
        indexes |= _own_indexes(scan)
    returned = sum(int(scan["Actual Rows"]) * int(scan["Actual Loops"]) for scan in scans)
    return indexes, returned + _reads(plan, table)[1]


def _request_reads(ops: Ops, statements: list[str]) -> list[tuple[set[str], int]]:
    """`_examined` of the reads of the waiting sessions of the workgroup `reschedule` sent (`statements`), and of the
    read of the workgroups with waiting sessions (`reschedule.wgs_sql`), at the hub's clock."""
    now = ops.hub.clock()
    found = [_examined(ops, statement, (now, [UUID(ops.desk.wg)])) for statement in statements]
    return [*found, _examined(ops, scheduler_reschedule.wgs_sql(""), (now,))]


def test_with_the_switch_off_a_request_reads_no_leftover_and_the_sweep_ends_them_in_bounded_passes(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 (Review 2 of #2046 at b190312a, defect 1, and at a81f3c97, defects 1 and 2): with the switch off, the
    re-run of a workgroup (`reschedule.reschedule`, which the signal thread runs after `PUT /v1/tasks/{task}/placement`,
    ADR-2431) reads no first child left from a time the switch was on - its one statement leaves them out in its SQL
    (`reschedule.FIRSTS_OUT`) and reads the partial index `session_waiting_ordinary`, which holds none of them (no
    request runs a pass, with the switch on or off); the job's read of the workgroups with waiting sessions
    (`reschedule.wgs_sql`) reads `session_waiting_ordinary` too. Each examines as many rows of `hub.session` with three
    leftovers as with one (the plan's rows, not the rows returned), and every leftover still waits after them. The job
    reads at most `LEFTOVERS_PER_PASS` of them per pass (here 2: `child_retry.LEFTOVER_SQL` returns 2 of 3 and its
    plan examines 2 entries of `session_waiting_first`), oldest first, and ends them `stopped` with
    `child_retry.REASON`; the rest at its next pass, which goes on after the last one it handled."""
    parent = _leftover_parent(ops)
    children = _requested(ops, parent, 1, monkeypatch)
    hub, wg = ops.hub.app.state.hub, [UUID(ops.desk.wg)]
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    sent = _counted(monkeypatch)
    scheduler_reschedule.reschedule(hub, wg)
    alone = list(sent)
    assert len(alone) == 1, alone
    statements = [query for query, _rows in alone]
    examined = _request_reads(ops, statements)
    indexes = [found for found, _rows in examined]
    assert indexes == [{"session_waiting_ordinary"}, {"session_waiting_ordinary"}], examined
    monkeypatch.setitem(load._bound, "child_anywhere", True)
    children += _requested(ops, parent, 2, monkeypatch)
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    sent.clear()
    scheduler_reschedule.reschedule(hub, wg)
    assert sent == alone
    assert _request_reads(ops, statements) == examined
    assert _states(ops, children) == ["requested"] * 3
    batch = (*child_retry.BEGINNING, 2)
    assert _examined(ops, child_retry.LEFTOVER_SQL, batch) == ({"session_waiting_first"}, 2)
    monkeypatch.setattr(scheduler_reschedule, "LEFTOVERS_PER_PASS", 2)
    sent.clear()
    jobs.sweep(hub)
    assert [rows for query, rows in sent if query == child_retry.LEFTOVER_SQL] == [2], sent
    assert _states(ops, children) == ["stopped", "stopped", "requested"]
    jobs.sweep(hub)
    assert _states(ops, children) == ["stopped"] * 3
    reasons = ops.desk.rows("SELECT state_reason FROM hub.session WHERE id = ANY(%s::uuid[])", children)
    assert {str(row[0]) for row in reasons} == {child_retry.REASON}


def test_with_the_switch_off_a_leftover_that_always_fails_holds_up_no_later_one(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #2046 at a81f3c97, defect 3: the oldest leftover fails in every pass (its read raises); each pass
    logs it and goes on, and the next pass begins after the last leftover it handled, so the two behind it - one in
    the first batch, one only in the second (`LEFTOVERS_PER_PASS` 2) - are ended after two passes while it still waits,
    and the placement of the waiting sessions runs in every pass (`reschedule.end_leftovers` comes first in the job and
    raises nothing)."""
    parent = _leftover_parent(ops)
    children = _requested(ops, parent, 3, monkeypatch)
    hub = ops.hub.app.state.hub
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    monkeypatch.setattr(scheduler_reschedule, "LEFTOVERS_PER_PASS", 2)
    real = child_retry.waiting

    def broken(connection: Any, session_id: Any) -> child_retry.Waiting | None:
        if str(session_id) == children[0]:
            raise RuntimeError("a leftover that fails every time")
        return real(connection, session_id)

    monkeypatch.setattr(child_retry, "waiting", broken)
    placements: list[int] = []
    rerun = scheduler_reschedule.reschedule

    def counted(context: Any, wg_ids: Any) -> int:
        placements.append(len(list(wg_ids)))
        return rerun(context, wg_ids)

    monkeypatch.setattr(jobs, "reschedule", counted)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        jobs.sweep(hub)
        assert _states(ops, children) == ["requested", "stopped", "requested"]
        jobs.sweep(hub)
    assert _states(ops, children) == ["requested", "stopped", "stopped"]
    assert len(placements) == 2
    failed = [record.getMessage() for record in caplog.records if "leftover_failed" in record.getMessage()]
    assert failed == [f"reschedule.leftover_failed session={children[0]}"]


_HOLD = {
    "task": "SELECT 1 FROM hub.task WHERE id = (SELECT task_id FROM hub.session WHERE id = %s) FOR NO KEY UPDATE",
    "session": "SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE",
}
"""The row of a leftover another transaction holds, as a writer of its task or of the session holds it."""


@pytest.mark.parametrize("held", ["task", "session"])
def test_with_the_switch_off_a_leftover_whose_row_another_transaction_holds_holds_up_nothing(
    ops: Ops,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    held: str,
) -> None:
    """Review 2 of #2046 at 99402563, finding 2: before the pass starts, another transaction holds the task row or the
    session row of the oldest leftover (`held`). The pass only tries the rows (`reschedule._locked`, `NOWAIT`): it
    rolls that leftover back, logs `reschedule.leftover_held`, ends the later leftover of another task and goes on to
    the placement of the waiting sessions, never waiting for the row. Its position has moved past the held leftover
    (`LEFTOVERS_PER_PASS` 2: the next pass reads nothing after it and begins with the oldest again), so after the
    holder committed, the pass after that ends it."""
    first = _requested(ops, _leftover_parent(ops), 1, monkeypatch)
    later = _requested(ops, _leftover_parent(ops), 1, monkeypatch)
    children = first + later
    hub = ops.hub.app.state.hub
    monkeypatch.setitem(load._bound, "child_anywhere", False)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    monkeypatch.setattr(scheduler_reschedule, "LEFTOVERS_PER_PASS", 2)
    placements: list[int] = []
    rerun = scheduler_reschedule.reschedule

    def counted(context: Any, wg_ids: Any) -> int:
        placements.append(len(list(wg_ids)))
        return rerun(context, wg_ids)

    monkeypatch.setattr(jobs, "reschedule", counted)
    with psycopg.connect(migrated_db.writer_url) as holder:
        with holder.transaction():
            holder.execute(_HOLD[held], (first[0],))
            with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
                jobs.sweep(hub)
            assert _states(ops, children) == ["requested", "stopped"]
        assert len(placements) == 1
        jobs.sweep(hub)  # reads nothing after the position: the next pass begins with the oldest
        assert _states(ops, children) == ["requested", "stopped"]
        jobs.sweep(hub)
    assert _states(ops, children) == ["stopped", "stopped"]
    assert len(placements) == 3
    logged = [record.getMessage() for record in caplog.records if "leftover_held" in record.getMessage()]
    assert logged == [f"reschedule.leftover_held session={first[0]}"]


def test_a_tried_turn_passes_over_a_task_or_session_that_does_not_exist(ops: Ops) -> None:
    """`reschedule._turn` (here with `audited`, the leftovers' pass): an unknown task, or an unknown session of a known
    task, is no row to hold - 0, and nothing is done for it."""
    task, _parent = ops.session()
    hub = ops.hub.app.state.hub

    def act(*_args: Any) -> int:
        raise AssertionError("nothing is done for a row that does not exist")

    assert scheduler_reschedule._turn(hub, UUID(new_id()), UUID(new_id()), act, audited=True) == 0
    assert scheduler_reschedule._turn(hub, UUID(task), UUID(new_id()), act, audited=True) == 0


@pytest.mark.parametrize("held", ["task", "session"])
def test_with_the_switch_on_a_first_child_whose_row_another_transaction_holds_holds_up_no_other(
    ops: Ops,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    held: str,
) -> None:
    """Review 2 of #2046 at 76f27565, finding 3: with the switch on, another transaction holds the task row or the
    session row (`held`) of the older of two first children of two tasks that wait while a device has room for both.
    The pass only tries the rows (`reschedule._locked`, `NOWAIT`): it rolls that child back, comes back to it in each
    of its rounds, logs `reschedule.held` with the lock and places the later child in the same pass, never waiting
    for the row; once the holder committed, the next pass places the held one."""
    first = _requested(ops, _leftover_parent(ops), 1, monkeypatch)
    later = _requested(ops, _leftover_parent(ops), 1, monkeypatch)
    hub, wg, other = ops.hub.app.state.hub, [UUID(ops.desk.wg)], ops.scene.other_device
    _capacity(ops, other, children=3)
    with psycopg.connect(migrated_db.writer_url) as holder:
        with holder.transaction():
            holder.execute(_HOLD[held], (first[0],))
            with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
                assert scheduler_reschedule.reschedule(hub, wg) == 1
            assert [_waiting(ops, child)[0] for child in first + later] == [None, other.id]
        assert scheduler_reschedule.reschedule(hub, wg) == 1
    assert _waiting(ops, first[0])[0] == other.id
    logged = [record.getMessage() for record in caplog.records if "reschedule.held" in record.getMessage()]
    assert logged == [f"reschedule.held session={first[0]} lock=row"]


def test_with_the_switch_on_the_sweep_ends_a_first_child_that_waits_too_long_once(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2046 at 76f27565, finding 2: with the switch on, a first child that has waited for a device no
    longer than `child_retry.OVERDUE` waits on through the sweep; once it waited longer, the sweep ends it `stopped`
    with the reason `child_retry.REASON` on the path the leftovers end by (`reschedule._leftover`), its task is free
    and its parent's device lists it `stopped` (the parent's runner answers its request with that end); a later sweep
    changes nothing."""
    task, _operation, child = _first_child_waiting(ops)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    hub = ops.hub.app.state.hub
    ops.hub.clock.advance(int(child_retry.OVERDUE.total_seconds()) - 60)
    jobs.sweep(hub)
    assert _waiting(ops, child)[:2] == (None, "requested")
    ops.hub.clock.advance(120)
    jobs.sweep(hub)
    ended = "SELECT state, state_reason, device_id FROM hub.session WHERE id = %s"
    assert ops.desk.rows(ended, child) == [("stopped", child_retry.REASON, None)]
    transitions = ops.desk.rows("SELECT count(*) FROM hub.session_transition WHERE session_id = %s", child)
    jobs.sweep(hub)
    assert ops.desk.rows(ended, child) == [("stopped", child_retry.REASON, None)]
    assert ops.desk.rows("SELECT count(*) FROM hub.session_transition WHERE session_id = %s", child) == transitions
    with ops.hub.pool.connection() as connection:
        assert remote.busy(connection, task) is None
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert listed[child]["state"] == "stopped"


def _overdue_and_young(ops: Ops, monkeypatch: pytest.MonkeyPatch, count: int) -> tuple[list[str], str]:
    """`count` first children of one parent that have waited `child_retry.OVERDUE` and one younger child of it; then
    the other device is online with a fresh load measurement and room for three children, so a pass would place a
    waiting first child there now (the younger one shows it)."""
    parent = _leftover_parent(ops)
    overdue = _requested(ops, parent, count, monkeypatch)
    ops.hub.clock.advance(int(child_retry.OVERDUE.total_seconds()) - 3600)
    [young] = _requested(ops, parent, 1, monkeypatch)
    ops.hub.clock.advance(3600)
    ops.desk.online(ops.scene.other_device)
    _capacity(ops, ops.scene.other_device, children=3)
    return overdue, young


def _end_of(ops: Ops, child: str) -> tuple[Any, ...]:
    """The state, reason and device of a session."""
    return tuple(ops.desk.rows("SELECT state, state_reason, device_id FROM hub.session WHERE id = %s", child)[0])


OVERDUE_END = ("stopped", child_retry.REASON, None)
"""How a first child that waited `child_retry.OVERDUE` ends: never placed (`reschedule._end_first`)."""


def test_with_the_switch_on_a_signal_pass_ends_an_overdue_first_child_instead_of_placing_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2046 at 0420519e, finding 2: a pass of the signal thread (`scheduler_signals.run`: no job and no
    `end_leftovers` before it) with room on the other device ends the first child that has waited `child_retry.OVERDUE`
    with `child_retry.REASON` under its rows (`reschedule._waiting`, `Waiting.overdue`) and places the younger one."""
    [old], young = _overdue_and_young(ops, monkeypatch, 1)
    # bound for this test alone and restored after it: no later test inherits the context (Review 1 pass 28, finding 1)
    monkeypatch.setitem(scheduler_signals._context, "hub", ops.hub.app.state.hub)
    scheduler_signals.run(scheduler_reschedule.BY_DEVICE, (ops.scene.other_device.id,))
    assert _end_of(ops, old) == OVERDUE_END
    assert _device_of(ops, young) == ops.scene.other_device.id


def test_with_the_switch_on_an_overdue_backlog_beyond_the_cleanup_batch_is_ended_never_placed(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2046 at 0420519e, finding 2: three overdue first children and a cleanup batch of two
    (`LEFTOVERS_PER_PASS`) while the other device has room. The job's batch ends the two oldest, and its placement pass
    after it ends the third under its rows instead of placing it; only the younger child is placed."""
    overdue, young = _overdue_and_young(ops, monkeypatch, 3)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    monkeypatch.setattr(scheduler_reschedule, "LEFTOVERS_PER_PASS", 2)
    jobs.sweep(ops.hub.app.state.hub)
    assert [_end_of(ops, child) for child in overdue] == [OVERDUE_END] * 3
    assert _device_of(ops, young) == ops.scene.other_device.id


@pytest.mark.parametrize("held", ["task", "session"])
def test_with_the_switch_on_an_overdue_first_child_the_cleanup_passed_over_is_ended_once_its_row_is_free(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    """Review 2 of #2046 at 0420519e, finding 2: another transaction holds the task row or the session row (`held`) of
    an overdue first child while the job's batch comes to it, which passes it over (`reschedule.leftover_held`). The
    holder commits before the next placement pass, which then holds the child's rows and ends it instead of placing it
    on the other device with room."""
    [old], _young = _overdue_and_young(ops, monkeypatch, 1)
    hub = ops.hub.app.state.hub
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    with psycopg.connect(migrated_db.writer_url) as holder:
        with holder.transaction():
            holder.execute(_HOLD[held], (old,))
            assert scheduler_reschedule.end_leftovers(hub) == 0
        assert _end_of(ops, old)[0] == "requested"
    scheduler_reschedule.reschedule(hub, [UUID(ops.desk.wg)])
    assert _end_of(ops, old) == OVERDUE_END


def test_a_first_child_waits_at_most_until_well_before_its_parents_runner_drops_the_request() -> None:
    """Review 2 of #2046 at 76f27565, finding 2: the longest wait of a first child (`child_retry.OVERDUE`) and the wait
    of the device it is placed on for the request's parameters (`PARAMS_CEILING_S` of
    `agent_runner.subagents.remote`) end before the parent's runner drops them (`KEEP_PARAMS`, a day)."""
    assert child_retry.OVERDUE + timedelta(seconds=runner_remote.PARAMS_CEILING_S) < runner_remote.KEEP_PARAMS


def _waiting_elsewhere(ops: Ops, device: Actor, count: int) -> None:
    """`count` other tasks, each with a working main session on `device` and one first child that waits without a
    device (the rows of the registration, without their transitions, as `Ops.occupy` writes a session): waiting first
    children of other tasks and another device, for the count of a task's sessions to pass over."""
    for _ in range(count):
        task, parent, now = new_id(), new_id(), ops.hub.clock()
        values = (task, ops.desk.org, ops.desk.wg, ops.desk.scene.writer.id)
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
            parent,
            *values,
            device.id,
            now,
        )
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, 1, 'requested', %s)",
            new_id(),
            *values,
            parent,
            now,
        )


def test_a_first_child_waits_only_while_its_task_is_below_the_setting_and_the_count_reads_only_its_task(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2046 at f128e74b, pass 23, and Review 2 at 0420519e, finding 3 (the hub setting
    `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE`, 3 here): another task of the parent's device reaches its bound with
    its parent and two waiting first children (its next request is denied), and three tasks whose parents run on the
    other device have a waiting first child each; none of them counts for the parent's task. With its parent and one
    waiting child (one below the bound) the parent's next child is admitted and waits; at the bound the next request is
    denied `limit_exceeded`, the code of the subagent limits of ADR-088 section 2 (`register.TASK_LIVE_REFUSAL`), and
    makes no child, and the parent's device state still lists every waiting child (nothing is cut). The count
    (`placement.LIVE_OF_TASK_SQL`) reads the partial index `session_task_live` alone and examines at most the bound's
    entries at the bound (the worst case) and the one session of a task below it (the common case), whatever the other
    tasks hold; the device state's read of the children (`remote.listing`) each session of the parent's device and
    their children at most once as a child and once as a parent."""
    # the bound setting (`binding.task_live_max`; each device state request binds the hub's configuration again)
    monkeypatch.setattr(binding, "task_live_max", lambda: 3)
    other = _leftover_parent(ops)
    assert _states(ops, _requested(ops, other, 2, monkeypatch)) == ["requested", "requested"]
    _denied(ops, other, TASK_LIVE_REFUSAL)
    _waiting_elsewhere(ops, ops.scene.other_device, 3)
    parent = _leftover_parent(ops)
    children = _requested(ops, parent, 2, monkeypatch)
    assert _states(ops, children) == ["requested", "requested"]
    _denied(ops, parent, TASK_LIVE_REFUSAL)
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert [listed[child]["state"] for child in children] == ["requested", "requested"]
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", parent)
    below, _below_parent = ops.session()
    with ops.hub.pool.connection() as connection:
        assert placement.task_full(connection, UUID(task), 3)
        assert not placement.task_full(connection, UUID(below), 3)
    indexes, examined = _examined(ops, placement.LIVE_OF_TASK_SQL, (task, 3))
    assert indexes == {"session_task_live"}, indexes
    assert examined <= 3, examined
    indexes, examined = _examined(ops, placement.LIVE_OF_TASK_SQL, (below, 3))
    assert indexes == {"session_task_live"}, indexes
    assert examined <= 1, examined
    # the statistics autovacuum keeps on a running hub: without any, the planner takes a walk of all open sessions
    # (`session_wg_vm_active`) for as cheap as the probe of `session_remote_child` on a table this small
    with migrated_db.admin() as admin:
        admin.execute("ANALYZE hub.session")
    sent: list[tuple[str, int]] = []
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        remote.listing(cast(Any, _Counted(connection, sent)), UUID(ops.device.id), now)
    params = {
        "instruct": remote.INSTRUCT,
        "max": remote.LIST_MAX,
        "since": now - remote.RECENT,
        "until": remote.UNTIL,
        "device": ops.device.id,
    }
    _indexes, read = _examined(ops, sent[0][0], params)
    # the sessions of the parent's device and their children - here two parents with two waiting children each and the
    # main session of the task below its bound - each at most once as a child and once as a parent, whatever join the
    # planner takes
    [(own,)] = ops.desk.rows(
        "SELECT count(*) FROM hub.session WHERE device_id = %s"
        " OR parent_session_id IN (SELECT id FROM hub.session WHERE device_id = %s)",
        ops.device.id,
        ops.device.id,
    )
    assert read <= 2 * int(own), (read, own)


def _waiting_of_device(ops: Ops, device: Actor, count: int) -> None:
    """`count` first children that wait without a device for a working main session of `device`, each of another task,
    as the registration writes them (`agent_hub.operations.children.create_child`: with `parent_device_id`)."""
    for _ in range(count):
        task, parent, now = new_id(), new_id(), ops.hub.clock()
        values = (task, ops.desk.org, ops.desk.wg, ops.desk.scene.writer.id)
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
            parent,
            *values,
            device.id,
            now,
        )
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, parent_device_id, depth,"
            " state, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'requested', %s)",
            new_id(),
            *values,
            parent,
            device.id,
            now,
        )


def test_the_waiting_first_children_of_a_device_stay_below_the_setting_across_its_tasks(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2046 at eb162196, finding 2 (the hub setting `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING`, 3 here, the
    bound per task far above): three tasks on the parent's device - two with one waiting first child and a third whose
    first child brings the device to its bound - each below its own bound per task; the next request of any of them is
    denied `limit_exceeded` (`register.DEVICE_WAITING_REFUSAL`, the code of the subagent limits of ADR-088 section 2)
    and makes no child, and the device state still lists every waiting child (nothing is cut). Two first children that
    wait for sessions of the other device count for that device alone: it stays below the bound, and they do not count
    for the parent's device. The count (`placement.WAITING_OF_DEVICE_SQL`) reads the partial index
    `session_waiting_parent_device` alone and examines at most the bound's entries, whatever other devices hold."""
    monkeypatch.setattr(binding, "task_live_max", lambda: 20)
    monkeypatch.setattr(binding, "device_waiting_max", lambda: 3)
    parents = [_leftover_parent(ops) for _ in range(3)]
    children = _requested(ops, parents[0], 1, monkeypatch)
    # after the first `_requested` no re-run of the scheduler takes them: two first children of the other device that
    # wait while the parent's device admits its second and third
    _waiting_of_device(ops, ops.scene.other_device, 2)
    children += [child for parent in parents[1:] for child in _requested(ops, parent, 1, monkeypatch)]
    assert _states(ops, children) == ["requested", "requested", "requested"]
    for parent in parents:
        _denied(ops, parent, DEVICE_WAITING_REFUSAL)
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert [listed[child]["state"] for child in children] == ["requested", "requested", "requested"]
    device, other = UUID(ops.device.id), UUID(ops.scene.other_device.id)
    with ops.hub.pool.connection() as connection:
        assert placement.device_full(connection, device, 3)
        assert not placement.device_full(connection, other, 3)
        assert placement.waiting_full(connection, UUID(new_id()), device) == placement.DEVICE_WAITING
        assert placement.waiting_full(connection, UUID(new_id()), other) is None
    indexes, examined = _examined(ops, placement.WAITING_OF_DEVICE_SQL, (device, 3))
    assert indexes == {"session_waiting_parent_device"}, indexes
    assert examined <= 3, examined
    indexes, examined = _examined(ops, placement.WAITING_OF_DEVICE_SQL, (other, 3))
    assert indexes == {"session_waiting_parent_device"}, indexes
    assert examined <= 2, examined


def test_the_waiting_bound_of_a_device_keeps_its_listing_within_the_contract() -> None:
    """Review 2 of #2046 at eb162196, finding 2: the waiting first children the device state lists
    (`remote_children`, at most `maxItems` of `contracts/api/device-state.response.json`) are bounded per device by
    `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING`, at most `config.MAX_SUBAGENT_DEVICE_WAITING` (1000): a tenth of the 10000
    entries, the rest stays for the children placed elsewhere, the attempts and the children ended within the hour that
    the listing held before #2046."""
    path = Path(__file__).resolve().parents[4] / "contracts" / "api" / "device-state.response.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    [most] = [
        form["properties"]["remote_children"]["maxItems"]
        for form in document["oneOf"]
        if "remote_children" in form.get("properties", {})
    ]
    assert most == 10_000
    assert most == config.MAX_SUBAGENT_DEVICE_WAITING * 10
    assert config.DEFAULT_SUBAGENT_MAX_DEVICE_WAITING <= config.MAX_SUBAGENT_DEVICE_WAITING


@pytest.mark.parametrize("anywhere", [True, False], ids=["on", "off"])
def test_the_sweep_never_waits_for_the_audit_lock_of_a_registration_that_waits_for_its_task(
    ops: Ops,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    anywhere: bool,
) -> None:
    """Review 2 of #2046 at 47a5b110, defect 1: a registration takes the global audit lock and then its task's row
    (`agent_hub.operations.register.register`: `pg_advisory_xact_lock`, then `lock_task`). Here a registration of the
    child's task (the test's `holder`, with the same two calls) holds both and ends the child's request, uncommitted.
    The sweep waits for neither: on (`reschedule.reschedule`, which takes no audit lock, ADR-2964) it finds the task row
    held, off (`reschedule.end_leftovers`) the audit lock. It rolls the child's transaction back, logs `reschedule.held`
    with that lock and leaves the child as it was. Once the holder committed, the next pass reads the ended request and
    ends the child `stopped` without a reason - on never placed on a device with room, off never with the reason of a
    live request (`child_retry.REASON`)."""
    task, operation, child = _first_child_waiting(ops)
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    _capacity(ops, ops.device, children=5)
    _capacity(ops, ops.scene.other_device, children=3)
    scheduler_signals.wait()
    monkeypatch.delitem(scheduler_signals._context, "hub", raising=False)
    monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
    monkeypatch.setattr(scheduler_reschedule, "_AFTER", {})
    hub = ops.hub.app.state.hub

    def sweep() -> int:
        if anywhere:
            return scheduler_reschedule.reschedule(hub, [UUID(ops.desk.wg)])
        return scheduler_reschedule.end_leftovers(hub)

    with psycopg.connect(migrated_db.writer_url) as holder:
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        lock_task(holder, task)
        holder.execute("UPDATE hub.operation SET state = 'failed', finished_at = now() WHERE id = %s", (operation,))
        with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
            assert sweep() == 0
        assert _waiting(ops, child)[:3] == (None, "requested", "capacity_exhausted")
    held = [record.getMessage() for record in caplog.records if "reschedule.held" in record.getMessage()]
    assert held == [f"reschedule.held session={child} lock={'row' if anywhere else 'audit'}"]
    sweep()
    assert ops.desk.rows("SELECT state, state_reason, device_id FROM hub.session WHERE id = %s", child) == [
        ("stopped", None, None)
    ]


@pytest.mark.usefixtures("child_anywhere_off")
def test_children_spread_as_their_bookings_fill_the_devices_switch_off(ops: Ops) -> None:
    """Many requests at once: a child placed elsewhere is booked there until its device reported the child's VM and
    then a capacity report newer than that (review of #675: before, the device's free RAM does not show the VM)."""
    task, parent = ops.session()
    other = ops.scene.other_device
    _short(ops, ops.device)
    _capacity(ops, other, children=1.5)
    first = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    ops.unawaited()
    second = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert (_device_of(ops, first), _device_of(ops, second)) == (other.id, ops.device.id)
    with ops.hub.pool.connection() as connection:
        assert placement.booked_mib(connection, other.id) == placement.CHILD_MIB
    # its device starts it and reports its VM, but no capacity report newer than that: two more placements in that
    # window still find it booked
    ops.scene.sessions[first] = (task, ops.desk.wg)
    seq = ops.outbox.position(other) + 1
    assert ops.outbox.statuses(
        ops.outbox.transition(seq, first, "vm_assigning"),
        ops.outbox.transition(seq + 1, first, "vm_ready"),
        device=other,
    ) == [(seq, "ok", None), (seq + 1, "ok", None)]
    third = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    fourth = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert (_device_of(ops, third), _device_of(ops, fourth)) == (ops.device.id, ops.device.id)
    # the device's next capacity report shows the child's VM: its booking ends
    ops.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", ops.desk.vm(other, "running"), first)
    ops.hub.clock.advance(1)
    _settled(ops)
    ops.desk.online(
        other,
        {
            **CAPACITY,
            "vm_memory_budget_mib": BUDGET,
            "memory_free_mib": int(1.5 * placement.CHILD_MIB),
            "memory_measured_free_mib": int(1.5 * placement.CHILD_MIB),
        },
    )
    ops.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", ops.hub.clock(), other.id)
    fifth = ops.decide(parent, SUBAGENT)[1]["child_session_id"]
    assert _device_of(ops, fifth) == other.id
