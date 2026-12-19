"""The placement of new sessions on running 4-core session VMs by the hub's soft target of open sessions (ADR-1872,
05-runner.md section 3.3.3): the real `VmManager` over the fake Lima of `guests.py` and a real store.

The room of each VM is set by the test (`measured`): every gate of `vm.room` is covered by `test_room.py`; these
tests show what the target changes in the choice - and what it never changes."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import records
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.records import VmRow
from agent_runner.vm.room import Room

from .guests import ORG, WG_A, Harness
from .test_placement import FULL, measured, new_session, placements, set_state, settings

TARGETS = {"session_vm_open_targets": [{"cpus": 4, "memory_mib": 8192, "open": 12}]}
TASK = "0193001e-0000-7000-8000-0000000000aa"


def room(available_mib: int, open_: int, *, need_mib: int = 300, load: float = 0.3, heavy: int = 0) -> Room:
    """Room measured on a 4-core VM of 8 GiB that passes every gate of `vm.room` (reserve 2 GiB)."""
    fits = available_mib - need_mib >= 2048
    return Room(fits, available_mib, need_mib, load, load + 0.05, 0, 2048, 0.0, open=open_, heavy=heavy)


def fill(harness: Harness, vm_id: str, count: int, state: str = "working") -> None:
    """`count` open sessions on the VM in the runner store (`records.open_counts` reads them)."""
    for _ in range(count):
        harness.session(vm_id, WG_A, state)


def two_vms(harness: Harness) -> tuple[VmRow, VmRow]:
    """Two running 4-core VMs of the workgroup, the one with the smaller ID first."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> tuple[VmRow, VmRow]:
        rooms: dict[str, Room] = {}
        measured(manager, rooms)
        one = await manager.ensure_vm(ORG, WG_A, session_id=first)
        rooms[one.id] = FULL
        two = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return one, two

    one, two = harness.run(body)
    set_state(harness, first, "stopped")  # the sessions that made the VMs leave no count behind
    set_state(harness, second, "stopped")
    low, high = sorted((one, two), key=lambda row: row.id)
    return low, high


def place(harness: Harness, rooms: dict[str, Room], *, desired: dict[str, Any] | None, count: int = 1) -> list[str]:
    """Place `count` new sessions one after the other with the given device state; the VM IDs chosen."""
    chosen: list[str] = []

    async def body(manager: VmManager) -> None:
        measured(manager, rooms)
        manager.env.desired = lambda: desired
        for _ in range(count):
            row = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
            chosen.append(row.id)

    harness.run(body)
    return chosen


def clones(harness: Harness) -> int:
    return [argv[0] for argv, _ in harness.fake.calls].count("clone")


def test_the_target_picks_the_vm_below_it_where_develop_took_the_dense_one(harness: Harness) -> None:
    """The case of ADR-1872 "Observable difference": the VM with the smaller ID holds 14 open sessions and still passes
    the room check, the other one 3. Without the target (an older hub) the dense one takes the session, as on develop;
    with it the one below the target does, and the placement line says why."""
    dense, light = two_vms(harness)
    fill(harness, dense.id, 14)
    fill(harness, light.id, 3)
    rooms = {dense.id: room(3380, 14), light.id: room(6000, 3)}
    assert place(harness, rooms, desired=None) == [dense.id]
    assert placements(harness)[-1]["passed_over"] == "none"
    assert "density" not in placements(harness)[-1]
    assert place(harness, rooms, desired=TARGETS) == [light.id]
    line = placements(harness)[-1]
    assert (line["reason"], line["density"], line["open"], line["target"]) == ("room", "under", 3, 12)


def test_below_the_target_the_fuller_vm_is_filled_first_and_parallel_arrivals_count_at_once(
    harness: Harness,
) -> None:
    """Sessions placed but not started count at once (`records.open_counts`): of three arrivals in a row, the VM with 10
    open takes two and reaches the target, the third goes to the VM below it. No VM is started."""
    low, high = two_vms(harness)
    fill(harness, low.id, 2)
    fill(harness, high.id, 10)
    before = clones(harness)
    rooms = {low.id: room(6000, 2), high.id: room(4300, 10)}
    assert place(harness, rooms, desired=TARGETS, count=3) == [high.id, high.id, low.id]
    assert clones(harness) == before


@pytest.mark.parametrize("open_", [11, 12, 13, 15, 18])
def test_no_new_vm_at_the_soft_boundary_while_the_vm_has_measured_room(harness: Harness, open_: int) -> None:
    """A single VM at, around or some way above the target with measured room keeps taking sessions: the target never
    starts a VM for the count alone."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    fill(harness, vm.id, open_ - 1)
    before = clones(harness)
    available = {11: 4096, 12: 4096, 13: 3441, 15: 3123, 18: 2950}[open_]
    assert place(harness, {vm.id: room(available, open_, need_mib=260)}, desired=TARGETS) == [vm.id]
    assert clones(harness) == before
    assert placements(harness)[-1]["density"] == ("under" if open_ < 12 else "over")


def test_a_crowded_vm_sends_the_session_to_a_new_vm(harness: Harness) -> None:
    """20 open with 2.6 GiB available (the sustained example of 2026-12-19) passes the room check but is crowded: the
    session gets a new VM, and the crowded one is named in the line."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    fill(harness, vm.id, 19)
    [new] = place(harness, {vm.id: room(2650, 20)}, desired=TARGETS)
    assert new != vm.id
    line = placements(harness)[-1]
    assert (line["reason"], line["passed_over"]) == ("new_vm", f"{vm.id}:crowded")
    # without the target (an older hub) the crowded VM still took it, as on develop (the new one is set full here)
    assert place(harness, {vm.id: room(2650, 20), new: FULL}, desired=None) == [vm.id]


def test_a_crowded_vm_is_the_last_resort_when_no_new_vm_can_be_had_and_nobody_is_evicted(harness: Harness) -> None:
    """No slot for a new VM: the crowded VM, measured again, takes the session (`density=crowded_fallback`) instead of a
    refusal, and the new VM was asked for without stopping an idle VM of another workgroup (`evict` False)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    fill(harness, vm.id, 19)
    harness.physical_mib = 32768 + 8400  # one slot, held by the VM: no slot for a new one
    asked: list[bool] = []

    async def body(manager: VmManager) -> VmRow:
        measured(manager, {vm.id: room(2650, 20)})
        manager.env.desired = lambda: TARGETS
        new_vm = manager._new_vm

        async def spy(*args: Any, **kwargs: Any) -> VmRow:
            asked.append(kwargs.get("evict", True))
            return await new_vm(*args, **kwargs)

        manager._new_vm = spy  # type: ignore[method-assign]
        return await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))

    chosen = harness.run(body)
    assert chosen.id == vm.id
    assert asked == [False]
    line = placements(harness)[-1]
    assert (line["reason"], line["density"], line["passed_over"]) == ("room", "crowded_fallback", f"{vm.id}:crowded")


def test_a_crowded_vm_that_lost_its_room_meanwhile_is_not_taken_and_the_session_is_refused(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    fill(harness, vm.id, 19)
    harness.physical_mib = 32768 + 8400
    answers = iter([room(2650, 20), FULL])  # crowded at first, then measured again without room

    async def body(manager: VmManager) -> str:
        async def session_room(_row: Any) -> Room:
            return next(answers)

        manager.env.session_room = session_room
        manager.env.desired = lambda: TARGETS
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness), task_id=TASK)
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"
    assert placements(harness)[-1]["reason"] == "refused"


def test_a_vm_without_room_below_the_target_is_never_chosen(harness: Harness) -> None:
    """The target orders only among VMs with room: a VM at 4 open whose guest reports no room is passed over as `full`."""
    low, high = two_vms(harness)
    fill(harness, low.id, 4)
    fill(harness, high.id, 13)
    rooms = {low.id: FULL, high.id: room(3441, 13)}
    assert place(harness, rooms, desired=TARGETS) == [high.id]
    assert f"{low.id}:full" in str(placements(harness)[-1]["passed_over"])


def test_a_vm_full_of_heavy_sessions_is_held_back_however_low_its_cpu(harness: Harness) -> None:
    low, high = two_vms(harness)
    fill(harness, low.id, 10)
    fill(harness, high.id, 4)
    rooms = {low.id: room(2867, 10, need_mib=450, load=0.05, heavy=8), high.id: room(5000, 4)}
    assert place(harness, rooms, desired=TARGETS) == [high.id]
    assert placements(harness)[-1]["passed_over"] == f"{low.id}:crowded"


def test_another_package_keeps_the_order_by_id(harness: Harness) -> None:
    """The hub names a target for 4 cores and 8 GiB only: a target for another package changes nothing here."""
    dense, light = two_vms(harness)
    fill(harness, dense.id, 14)
    fill(harness, light.id, 3)
    rooms = {dense.id: room(3380, 14), light.id: room(6000, 3)}
    other = {"session_vm_open_targets": [{"cpus": 8, "memory_mib": 16384, "open": 24}]}
    assert place(harness, rooms, desired=other) == [dense.id]
    assert "density" not in placements(harness)[-1]


def test_open_counts_reads_every_open_session_of_the_workgroup_in_one_statement(harness: Harness) -> None:
    low, high = two_vms(harness)
    fill(harness, low.id, 2, "working")
    fill(harness, low.id, 1, "idle")
    fill(harness, low.id, 1, "vm_assigning")  # placed, not started
    fill(harness, low.id, 2, "suspended")
    fill(harness, high.id, 1, "resuming")

    async def body(manager: VmManager) -> dict[str, int]:
        return await records.open_counts(manager.env.db, WG_A)

    assert harness.run(body) == {low.id: 4, high.id: 1}
