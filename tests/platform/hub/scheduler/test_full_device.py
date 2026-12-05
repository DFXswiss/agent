"""U-HUB-scheduler (full device): a device with the capacity warning and no free slot takes a session of the workgroup
only when no other device can (`agent_hub.scheduler.core`, `Fit.full`); one that just failed a start of the workgroup
takes none while it stays full (`Candidate.start_failed`, `agent_hub.scheduler.load`); and a session that waits on a
full device moves to a device of its workgroup with room (`agent_hub.scheduler.move`) - unless no device has room
(it stays and the hub names the device and the reason), or work in a VM ties it there (DFX queue of 2026-12-04)."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import pytest

from agent_hub.scheduler import jobs, load, move
from agent_hub.scheduler.core import LAST_RESORT, Candidate, Capacity, NoPlacement, Placement, Vm, choose
from agent_hub.sessions import recovery
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import CAPACITY, Desk, audit_rows

A = "01900000-0000-7000-8000-00000000000a"
B = "01900000-0000-7000-8000-00000000000b"
FULL = {**CAPACITY, "vm_slots_free": 0, "pool_ready": 0}
"""A device with the capacity warning and no free slot (0 of 8 slots free: under 10 %)."""


def candidate(
    device_id: str, *, free: int, pool: int = 0, total: int = 8, vm: str | None = "running", **flags: Any
) -> Candidate:
    capacity = Capacity(
        vm_memory_budget_mib=65536, vm_memory_used_mib=0, vm_slots_total=total, vm_slots_free=free, pool_ready=pool
    )
    vms = (Vm("vm-0000000a", vm),) if vm is not None else ()
    return Candidate(device_id=device_id, online=True, capacity=capacity, vms=vms, **flags)


# --- the scheduler core ---


def test_a_full_device_with_a_running_vm_is_only_the_last_resort() -> None:
    full = candidate(A, free=0)
    fit = full.fit()
    assert (fit.level, fit.full) == (LAST_RESORT, True)
    # a device with room wins, whatever else ranks it behind (here: its inbox is still catching up)
    roomy = candidate(B, free=4, vm=None, catching_up=True)
    assert choose([full, roomy]) == Placement(B, 8000)
    # alone, the full device is still asked (its VMs may have room)
    assert isinstance(choose([full]), Placement)


@pytest.mark.parametrize(("state", "estimate"), [("stopped", 6500), ("other", 8000)])
def test_every_vm_of_a_full_device_is_the_last_resort(state: str, estimate: int) -> None:
    found = candidate(A, free=0, vm=state)
    assert (found.fit().level, found.fit().base) == (LAST_RESORT, 2 if state == "stopped" else 3)
    assert choose([found]) == Placement(A, estimate)
    assert choose([found, candidate(B, free=1, vm=None)]).device_id == B  # type: ignore[union-attr]
    # after a refusal only a running VM is asked again (KOR-14)
    assert candidate(A, free=0, vm=state, refused=True).fit().level == 0
    # a full device without a VM of the workgroup cannot take the session at all
    assert candidate(A, free=0, vm=None).fit().level == 0


def test_a_device_with_a_free_slot_or_a_pool_vm_is_not_full() -> None:
    assert candidate(A, free=1).fit().full is False
    assert candidate(A, free=0, pool=1).fit().full is False
    assert candidate(A, free=0, pool=1).fit().level == 1


def test_a_refused_device_with_host_room_but_no_slot_is_not_full() -> None:
    """A runner that reports its free RAM: no free slot alone is no capacity warning, so the device is not full; after
    a refusal its running VM is still the last resort (HOT-32)."""
    capacity = Capacity(
        vm_memory_budget_mib=65536,
        vm_memory_used_mib=0,
        vm_slots_total=8,
        vm_slots_free=0,
        optional={"memory_free_mib": 32768},
    )
    found = Candidate(A, True, capacity, (Vm("vm-0000000a", "running"),), refused=True)
    assert (found.fit().level, found.fit().full) == (LAST_RESORT, False)


def test_a_full_device_that_failed_a_start_takes_nothing() -> None:
    found = candidate(A, free=0, start_failed=True)
    assert found.fit().level == 0
    assert choose([found]) == NoPlacement("capacity_exhausted")
    assert choose([found], pinned=True) == NoPlacement("placement_full")
    # with room the failure does not matter
    assert candidate(A, free=2, start_failed=True).fit().level == 1


# --- the decision of the move ---


def test_decide_counts_the_device_without_the_waiting_session() -> None:
    """A device with the capacity warning (1 of 20 slots free) and no VM of the workgroup: its one free slot is the
    waiting session's own, so the device is not full for it."""
    own = candidate(A, free=1, total=20, vm=None, pending=1)
    assert own.fit().full is True  # one more session would not fit
    assert move.decide([own, candidate(B, free=4, vm=None)], A) == (move.STAYS_NOT_FULL, None)


def test_decide_moves_only_to_a_device_with_a_level_of_its_own() -> None:
    full = candidate(A, free=0, pending=1)
    assert move.decide([full, candidate(B, free=4, vm=None)], A) == (move.MOVED, B)
    assert move.decide([full], A) == (move.STAYS_NO_DEVICE, None)
    assert move.decide([full, candidate(B, free=0)], A) == (move.STAYS_NO_DEVICE, None)  # full as well
    refused = Candidate(
        B,
        True,
        Capacity(
            vm_memory_budget_mib=65536,
            vm_memory_used_mib=0,
            vm_slots_total=8,
            vm_slots_free=0,
            optional={"memory_free_mib": 32768},
        ),
        (Vm("vm-0000000b", "running"),),
        refused=True,
    )
    assert move.decide([full, refused], A) == (move.STAYS_NO_DEVICE, None)  # it refused the workgroup
    assert move.decide([full], B) == (move.STAYS_NOT_FULL, None)  # not a candidate


# --- the scheduler's inputs ---


def _attempt_failed(desk: Desk, device: Actor, reason: str, *, worked: bool = False) -> str:
    """A task whose main session failed on `device` with `reason` (during its start unless `worked`)."""
    task, session = desk.started()
    desk.walk(session, "vm_assigning", device=device)
    if worked:
        desk.walk(session, "prompt_delivering", "working", device=device)
    desk.transition(session, "failed", reason, device=device)
    return task


def _inputs(desk: Desk) -> dict[str, Candidate]:
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 60)
    return {item.device_id: item for item in found}


@pytest.mark.parametrize(
    ("reason", "worked", "expected"),
    [("stalled", False, True), ("sandbox_failed", False, True), ("sandbox_failed", True, False), ("oom", False, False)],
)
def test_start_failed_marks_the_device(desk: Desk, reason: str, worked: bool, expected: bool) -> None:
    device = desk.scene.device
    desk.offline(desk.scene.other_device)
    desk.online(device)
    _attempt_failed(desk, device, reason, worked=worked)
    assert _inputs(desk)[device.id].start_failed is expected


def test_start_failed_holds_behind_a_newer_waiting_session_and_ends_with_a_working_one(desk: Desk) -> None:
    device = desk.scene.device
    desk.offline(desk.scene.other_device)
    desk.online(device)
    _attempt_failed(desk, device, "stalled")
    desk.hub.clock.advance(1)
    _task, waiting = desk.started()  # placed on the device (it is not full), newer than the failed start
    assert desk.session(waiting)["device_id"] == device.id
    assert _inputs(desk)[device.id].start_failed is True
    desk.hub.clock.advance(1)
    desk.walk(waiting, "vm_assigning", "prompt_delivering", "working", device=device)
    assert _inputs(desk)[device.id].start_failed is False


def test_start_failures_are_causes_of_the_platform() -> None:
    assert set(load.START_FAILURES) <= recovery.CAUSES
    assert recovery.STALLED in load.START_FAILURES


def test_start_failed_ends_after_its_window(desk: Desk) -> None:
    device = desk.scene.device
    desk.offline(desk.scene.other_device)
    desk.online(device)
    _attempt_failed(desk, device, "sandbox_failed")
    desk.hub.clock.advance(load.START_FAILED_SECONDS + 1)
    desk.online(device)
    assert _inputs(desk)[device.id].start_failed is False


# --- placement and the move of a waiting session ---


def _placed_on_full(desk: Desk) -> tuple[str, str]:
    """A task whose main session waits on `device` (placed while it had room), which is full now; `other_device` is
    online with room."""
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    desk.online(device)
    desk.vm(device, "running")
    task, session = desk.started()
    assert desk.session(session)["device_id"] == device.id
    desk.online(device, FULL)
    desk.online(other)
    return task, session


def _wait(desk: Desk, seconds: int) -> None:
    desk.hub.clock.advance(seconds)
    for device in (desk.scene.device, desk.scene.other_device):
        if desk.rows("SELECT 1 FROM hub.device_presence WHERE device_id = %s", device.id):
            desk.execute(
                "UPDATE hub.device_presence SET last_heartbeat_at = %s WHERE device_id = %s",
                desk.hub.clock(),
                device.id,
            )


def _mains(desk: Desk, task: str) -> list[tuple[str, str | None]]:
    """`(state, device)` of the task's main sessions, oldest first (a failed one with its reason in the state)."""
    return [
        (row[0] if row[0] != "failed" else f"failed/{row[2]}", None if row[1] is None else str(row[1]))
        for row in desk.rows(
            "SELECT s.state, s.device_id, s.state_reason FROM hub.session s WHERE s.task_id = %s AND s.depth = 0"
            " ORDER BY s.created_at, s.id",
            task,
        )
    ]


def _run(desk: Desk) -> int:
    return jobs.moves(desk.hub.app.state.hub)


def test_a_new_session_goes_to_the_device_with_room(desk: Desk) -> None:
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device, FULL)
    desk.vm(device, "running")
    desk.online(other)
    _task, session = desk.started()
    assert desk.session(session)["device_id"] == other.id


def test_full_device_and_free_device_the_waiting_session_moves(desk: Desk, published: MemoryPublisher) -> None:
    device, other = desk.scene.device, desk.scene.other_device
    task, session = _placed_on_full(desk)
    _wait(desk, move.MOVE_SECONDS - 1)
    assert _run(desk) == 0  # not waited long enough
    published.clear()
    _wait(desk, 1)
    assert _run(desk) == 1
    assert _mains(desk, task) == [
        ("failed/capacity_exhausted", device.id),
        ("requested", other.id),
    ]
    reconciled = [
        str(item.audience.id)
        for item in published.items()
        if item.audience.kind == "device" and item.frame == move.RECONCILE_HINT
    ]
    assert reconciled == [device.id]
    assert [(row[0], row[2], row[3]["reason"]) for row in audit_rows(desk, "session.failed")] == [
        ("hub", session, "capacity_exhausted")
    ]
    detail = desk.task(task)
    assert (detail["state"], detail["state_reason"]) == ("starting", None)
    assert _run(desk) == 0  # the attempt is on a device with room


def test_no_free_device_the_session_waits_with_the_reason(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    device, other = desk.scene.device, desk.scene.other_device
    task, session = _placed_on_full(desk)
    desk.online(other, FULL)
    _wait(desk, move.MOVE_SECONDS)
    with caplog.at_level(logging.WARNING, logger="agent_hub.scheduler.move"):
        assert _run(desk) == 0
    assert _mains(desk, task) == [("requested", device.id)]
    lines = [item.getMessage() for item in caplog.records if "placement_waiting" in item.getMessage()]
    assert lines == [f"placement_waiting session_id={session} task_id={task} device_id={device.id} reason=device_full"]
    caplog.clear()
    _wait(desk, int(move.INTERVAL_SECONDS))
    with caplog.at_level(logging.WARNING, logger="agent_hub.scheduler.move"):
        assert _run(desk) == 0
    assert [item for item in caplog.records if "placement_waiting" in item.getMessage()] == []  # logged once
    # without any other device online it waits as well
    desk.offline(other)
    assert _run(desk) == 0
    assert _mains(desk, task) == [("requested", device.id)]


def test_a_device_that_is_not_full_keeps_its_session(desk: Desk) -> None:
    device = desk.scene.device
    task, _session = _placed_on_full(desk)
    desk.online(device)  # it reports room again
    _wait(desk, move.MOVE_SECONDS)
    assert _run(desk) == 0
    assert _mains(desk, task) == [("requested", device.id)]


def test_pinned_work_vm_stays(desk: Desk) -> None:
    device = desk.scene.device
    task, session = _placed_on_full(desk)
    desk.execute(
        "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, reachable, state, session_id)"
        " VALUES ('workvm', 'wvm-0000000a', %s, %s, true, 'running', %s)",
        desk.hub.clock(),
        device.id,
        session,
    )
    _wait(desk, move.MOVE_SECONDS)
    assert _run(desk) == 0
    assert _mains(desk, task) == [("requested", device.id)]
    # a work VM that stopped reporting long ago ties nothing
    _wait(desk, move.WORK_VM_SECONDS)
    assert _run(desk) == 1


def test_a_session_with_a_vm_or_a_chosen_device_stays(desk: Desk) -> None:
    device = desk.scene.device
    task, session = _placed_on_full(desk)
    vm = desk.vm(device, "running")
    desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    _wait(desk, move.MOVE_SECONDS)
    assert _run(desk) == 0
    desk.execute("UPDATE hub.session SET vm_id = NULL WHERE id = %s", session)
    desk.execute("UPDATE hub.task SET placement_device_id = %s WHERE id = %s", device.id, task)
    assert _run(desk) == 0
    assert _mains(desk, task) == [("requested", device.id)]


def test_a_session_whose_start_began_stays(desk: Desk) -> None:
    """`vm_assigning`: the runner may be starting its VM - the watchdog bounds that, the move does not."""
    device = desk.scene.device
    task, session = _placed_on_full(desk)
    desk.walk(session, "vm_assigning", device=device)
    _wait(desk, move.MOVE_SECONDS)
    assert _run(desk) == 0
    assert _mains(desk, task) == [("vm_assigning", device.id)]


def test_handle_skips_a_session_that_no_longer_waits(desk: Desk) -> None:
    device = desk.scene.device
    _task, session = _placed_on_full(desk)
    _wait(desk, move.MOVE_SECONDS)
    desk.walk(session, "vm_assigning", device=device)
    ctx = desk.hub.app.state.hub
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert move.handle(connection, UUID(session), ctx.clock(), 60).reason == move.STAYS_SKIPPED
        unknown = UUID("01900000-0000-7000-8000-0000000000ff")
        assert move.handle(connection, unknown, ctx.clock(), 60).reason == move.STAYS_SKIPPED


def test_handle_keeps_a_session_whose_device_has_room_again(desk: Desk) -> None:
    """The run's decision without locks said move; under the locks the device reports room again: it stays."""
    device = desk.scene.device
    task, session = _placed_on_full(desk)
    _wait(desk, move.MOVE_SECONDS)
    desk.set_capacity(device, CAPACITY)
    ctx = desk.hub.app.state.hub
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert move.handle(connection, UUID(session), ctx.clock(), 60).reason == move.STAYS_NOT_FULL
    assert _mains(desk, task) == [("requested", device.id)]


def test_a_start_without_a_first_prompt_stays(desk: Desk) -> None:
    """KONZEPT E-56: nothing for the next attempt to take - ending it would fail the task, so it stays."""
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    desk.online(device)
    desk.vm(device, "running")
    writer = desk.scene.writer
    task = new_id()
    meta = desk.scene.wg_event(writer, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)
    body = {"task_id": task, "wg_id": desk.wg, "events": [meta], "start": True}
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    desk.online(device, FULL)
    desk.online(other)
    _wait(desk, move.MOVE_SECONDS)
    assert _run(desk) == 0
    assert _mains(desk, task) == [("requested", device.id)]
    # read again under the locks, the same answer
    session = desk.rows("SELECT id FROM hub.session WHERE task_id = %s", task)[0][0]
    ctx = desk.hub.app.state.hub
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert move.handle(connection, UUID(str(session)), ctx.clock(), 60).reason == move.STAYS_SKIPPED


def test_two_sessions_on_the_full_device_both_move(desk: Desk) -> None:
    """The candidates are read once per workgroup and owner for every waiting session of a run."""
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    desk.online(device)
    desk.vm(device, "running")
    first, _ = desk.started()
    second, _ = desk.started()
    desk.online(device, FULL)
    desk.online(other)
    _wait(desk, move.MOVE_SECONDS)
    assert _run(desk) == 2
    for task in (first, second):
        assert _mains(desk, task) == [("failed/capacity_exhausted", device.id), ("requested", other.id)]


def test_a_task_another_writer_holds_is_taken_at_the_next_run(desk: Desk) -> None:
    task, _session = _placed_on_full(desk)
    _wait(desk, move.MOVE_SECONDS)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT id FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        assert _run(desk) == 0
    assert _run(desk) == 1


def test_target_when_the_only_other_device_is_full_after_its_choice(desk: Desk) -> None:
    """The other device is chosen by the scheduler (its running VM) but is full itself: no move."""
    other = desk.scene.other_device
    task, _session = _placed_on_full(desk)
    desk.online(other, FULL)
    desk.vm(other, "running")
    _wait(desk, move.MOVE_SECONDS)
    assert _run(desk) == 0
    assert len(_mains(desk, task)) == 1


def test_target_with_the_own_device_unknown(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection:
        found = move.target(connection, UUID(desk.wg), UUID(desk.scene.writer.id), B, now=desk.hub.clock(), online=60)
    assert found == (move.STAYS_NOT_FULL, None)


def test_no_free_device_after_a_failed_start_the_task_waits_with_the_reason(desk: Desk) -> None:
    """A full device that just failed a start of the workgroup gets no new session: the task waits `scheduling` with
    `capacity_exhausted` until another device or this one has room."""
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    desk.online(device)
    desk.vm(device, "running")
    _attempt_failed(desk, device, "stalled")
    desk.online(device, FULL)
    task, session = desk.started()
    assert desk.session(session)["device_id"] is None
    detail = desk.task(task)
    assert (detail["state"], detail["state_reason"]) == ("scheduling", "capacity_exhausted")
    desk.online(other)
    assert jobs.sweep(desk.hub.app.state.hub) == 1
    assert desk.session(session)["device_id"] == other.id
