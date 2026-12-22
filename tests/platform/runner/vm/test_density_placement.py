"""The runner carries out the hub's order of the running session VMs (`session_vm_order` of the device state,
ADR-1872, 05-runner.md section 3.3.3): the real `VmManager` over the fake Lima of `guests.py` and a real store.

The runner decides nothing of it (rule E-76): it takes the VMs of the hub's order first, the others by ID, passes the
withheld ones over, and every VM still passes its room check (set here by the test, `measured`; the gates are covered
by `test_room.py`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import records
from agent_runner.vm.lifecycle import Bond, VmManager, hub_vm_order
from agent_runner.vm.records import VmRow
from agent_runner.vm.room import Room

from .guests import ORG, WG_A, WG_B, Harness
from .test_placement import FULL, ROOM, measured, new_session, placements, set_state, settings

TASK = "0193001e-0000-7000-8000-0000000000aa"


def instruction(order: Sequence[str], withheld: Sequence[str] = (), wg_id: str = WG_A) -> dict[str, Any]:
    """The hub's `session_vm_order` of the device state for one workgroup."""
    return {"session_vm_order": {wg_id: {"order": list(order), "withheld": list(withheld)}}}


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
    set_state(harness, first, "working")
    set_state(harness, second, "working")
    low, high = sorted((one, two), key=lambda row: row.id)
    return low, high


def place(
    harness: Harness, rooms: dict[str, Room], desired: dict[str, Any] | None, **kwargs: Any
) -> tuple[str, list[str]]:
    """Place one new session with the device state `desired`: the VM chosen and the VMs measured, in order."""
    found: dict[str, Any] = {}

    async def body(manager: VmManager) -> None:
        found["seen"] = measured(manager, rooms)
        manager.env.desired = lambda: desired
        row = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness), **kwargs)
        found["vm"] = row.id

    harness.run(body)
    return found["vm"], found["seen"]


def clones(harness: Harness) -> int:
    return [argv[0] for argv, _ in harness.fake.calls].count("clone")


def test_the_hubs_order_puts_an_under_target_vm_before_a_dense_one_of_an_earlier_id(harness: Harness) -> None:
    """The case of ADR-1872 "Observable difference": both VMs pass the room check. Without the hub's order (an older
    hub) the smaller ID takes the session, as on develop; with it the VM the hub names first does - measured first,
    and the only one measured."""
    dense, light = two_vms(harness)
    rooms = {dense.id: ROOM, light.id: ROOM}
    assert place(harness, rooms, None) == (dense.id, [dense.id])
    assert "hub_order" not in placements(harness)[-1]
    assert place(harness, rooms, instruction([light.id, dense.id])) == (light.id, [light.id])
    line = placements(harness)[-1]
    assert (line["reason"], line["hub_order"], line["passed_over"]) == ("room", 1, "none")


def test_the_room_check_stays_for_every_vm_of_the_hubs_order(harness: Harness) -> None:
    """The hub's first VM has no room when measured: the runner goes on with the next one; nothing is placed below
    a reserve because the hub named it."""
    dense, light = two_vms(harness)
    chosen, seen = place(harness, {dense.id: ROOM, light.id: FULL}, instruction([light.id, dense.id]))
    assert (chosen, seen) == (dense.id, [light.id, dense.id])
    line = placements(harness)[-1]
    assert (line["hub_order"], line["passed_over"]) == (2, f"{light.id}:full")


def test_a_withheld_vm_is_passed_over_and_a_new_vm_takes_the_session(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    before = clones(harness)
    chosen, seen = place(harness, {vm.id: ROOM}, instruction([], [vm.id]))
    assert chosen != vm.id
    assert seen == []  # withheld: not even measured
    assert clones(harness) == before + 1
    line = placements(harness)[-1]
    assert (line["reason"], line["passed_over"]) == ("new_vm", f"{vm.id}:withheld")


def test_a_withheld_vm_takes_the_session_when_no_new_vm_can_be_had_and_nothing_is_evicted(harness: Harness) -> None:
    """The hub withheld the VM because the device reported a free slot, but the start cannot proceed (the slot is gone
    by now): the runner takes the withheld VM, measured and with room, instead of refusing - and it asked for the new
    VM without stopping a VM of another workgroup (`evict` False)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    harness.physical_mib = 32768 + 8400  # one slot, held by the VM: no slot for a new one
    asked: list[bool] = []

    async def body(manager: VmManager) -> tuple[VmRow, list[str]]:
        seen = measured(manager, {vm.id: ROOM})
        manager.env.desired = lambda: instruction([], [vm.id])
        new_vm = manager._new_vm

        async def spy(*args: Any, **kwargs: Any) -> VmRow:
            asked.append(kwargs.get("evict", True))
            return await new_vm(*args, **kwargs)

        manager._new_vm = spy  # type: ignore[method-assign]
        return await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)), seen

    chosen, seen = harness.run(body)
    assert chosen.id == vm.id
    assert seen == [vm.id]  # measured once, after steps 3 and 4 gave no VM
    assert asked == [False]
    line = placements(harness)[-1]
    assert (line["reason"], line["passed_over"]) == ("room", f"{vm.id}:withheld")


def test_a_withheld_vm_without_room_is_never_taken(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    harness.physical_mib = 32768 + 8400

    async def body(manager: VmManager) -> str:
        measured(manager, {vm.id: FULL})
        manager.env.desired = lambda: instruction([], [vm.id])
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness), task_id=TASK)
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"
    assert placements(harness)[-1]["passed_over"] == f"{vm.id}:withheld,{vm.id}:full"


def test_a_withheld_vm_takes_the_session_when_the_new_vm_fails_to_start(harness: Harness) -> None:
    """Review 1 D1: a clone that fails (`vm_start_failed`) is no reason to refuse a session a withheld VM with room can
    take - develop placed it on that running VM before it tried a clone."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))

    async def body(manager: VmManager) -> VmRow:
        measured(manager, {vm.id: ROOM})
        manager.env.desired = lambda: instruction([], [vm.id])

        async def failing(*_args: Any, **_kwargs: Any) -> VmRow:
            raise RunnerError("vm_start_failed", "clone")

        manager._new_vm = failing  # type: ignore[method-assign]
        return await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))

    assert harness.run(body).id == vm.id
    assert placements(harness)[-1]["reason"] == "room"


def test_a_withheld_vm_of_an_older_golden_keeps_its_last_resort(harness: Harness) -> None:
    """Review 1 D1: a withheld VM of an older golden is passed over for its golden as on develop (not as withheld), so
    it takes the session when no VM of the newest golden can be had."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    harness.add_golden("g2", minute=5)
    harness.physical_mib = 32768 + 8400  # one slot, held by the VM

    async def body(manager: VmManager) -> VmRow:
        measured(manager, {vm.id: ROOM})
        manager.env.desired = lambda: instruction([], [vm.id])
        return await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))

    assert harness.run(body).id == vm.id
    line = placements(harness)[-1]
    assert (line["reason"], line["passed_over"]) == ("room", f"{vm.id}:golden")


def test_a_withheld_vm_without_room_leaves_the_eviction_as_on_develop(harness: Harness) -> None:
    """Review 1 D1: while the withheld VM has no room either, the new VM may stop an idle VM of another workgroup, as
    it does without the hub's order: the first attempt without eviction, then once more with it."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    other = new_session(harness)
    harness.sql("UPDATE runner.session SET wg_id = %s WHERE id = %s", (WG_B, other))
    idle = harness.run(lambda manager: manager.ensure_vm(ORG, WG_B, session_id=other))
    set_state(harness, other, "stopped")
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    harness.physical_mib = 32768 + 2 * 8400  # two slots, both held
    harness.now = harness.now + timedelta(hours=2)  # the VM of the other workgroup is idle by now
    asked: list[bool] = []

    async def body(manager: VmManager) -> VmRow:
        measured(manager, {vm.id: FULL, idle.id: ROOM})
        manager.env.desired = lambda: instruction([], [vm.id])
        new_vm = manager._new_vm

        async def spy(*args: Any, **kwargs: Any) -> VmRow:
            asked.append(kwargs.get("evict", True))
            return await new_vm(*args, **kwargs)

        manager._new_vm = spy  # type: ignore[method-assign]
        return await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))

    chosen = harness.run(body)
    assert chosen.id not in (vm.id, idle.id)
    assert asked == [False, True]
    assert ("vm.lru_stop", {"vm_id": idle.id}) in harness.logs
    assert placements(harness)[-1]["reason"] == "new_vm"


def test_a_workgroup_with_a_vm_set_aside_evicts_nothing_while_a_withheld_vm_has_room(harness: Harness) -> None:
    """Review 2: a VM set aside in the workgroup makes step 4 a replacement of the lost VM (HOT-34); it, too, stops no
    idle VM of another workgroup while the hub withheld a VM - the withheld VM with room takes the session, as the
    order by ID would have placed it there."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    other = new_session(harness)
    harness.sql("UPDATE runner.session SET wg_id = %s WHERE id = %s", (WG_B, other))
    idle = harness.run(lambda manager: manager.ensure_vm(ORG, WG_B, session_id=other))
    set_state(harness, other, "stopped")
    first, second = new_session(harness), new_session(harness)

    async def made(manager: VmManager) -> tuple[VmRow, VmRow]:
        rooms: dict[str, Room] = {}
        measured(manager, rooms)
        vm = await manager.ensure_vm(ORG, WG_A, session_id=first)
        rooms[vm.id] = FULL
        aside = await manager.ensure_vm(ORG, WG_A, session_id=second)
        await manager.stop_vm(aside.id)
        await records.mark_broken(manager.env.db, aside.id, "lima_timeout", harness.now)
        return vm, aside

    vm, aside = harness.run(made)
    set_state(harness, second, "stopped")
    harness.physical_mib = 32768 + 2 * 8400  # two slots, held by the idle VM and the withheld one
    harness.now = harness.now + timedelta(hours=2)  # the VM of the other workgroup is idle by now

    async def body(manager: VmManager) -> VmRow:
        measured(manager, {vm.id: ROOM, idle.id: ROOM})
        manager.env.desired = lambda: instruction([], [vm.id])
        return await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))

    chosen = harness.run(body)
    assert chosen.id == vm.id
    assert not [fields for name, fields in harness.logs if name == "vm.lru_stop"]
    assert {row["id"]: row["state"] for row in harness.live()}[idle.id] == "running"
    assert aside.id != chosen.id


def test_a_withheld_vm_the_runner_does_not_run_is_left_out(harness: Harness) -> None:
    """A withheld VM ID that is no running VM of the workgroup here (stopped, unknown, not yet reported) is no last
    resort: with no new VM possible and the running VM full, the session is refused `capacity_exhausted`, and only the
    running VM is measured."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    harness.physical_mib = 32768 + 8400

    async def body(manager: VmManager) -> str:
        measured(manager, {vm.id: FULL})
        manager.env.desired = lambda: instruction([], ["vm-ffffffff"])
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness), task_id=TASK)
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"
    assert placements(harness)[-1]["passed_over"] == f"{vm.id}:full"


def test_a_running_vm_the_hub_does_not_name_follows_its_order_by_id(harness: Harness) -> None:
    """A VM the hub does not know yet (named in neither list) is not lost: it follows the named ones."""
    low, high = two_vms(harness)
    chosen, seen = place(harness, {low.id: ROOM, high.id: FULL}, instruction([high.id]))
    assert (chosen, seen) == (low.id, [high.id, low.id])
    assert "hub_order" not in placements(harness)[-1]


def test_an_order_for_another_workgroup_or_a_malformed_one_changes_nothing(harness: Harness) -> None:
    dense, light = two_vms(harness)
    rooms = {dense.id: ROOM, light.id: ROOM}
    assert place(harness, rooms, instruction([light.id], wg_id=WG_B))[0] == dense.id
    assert place(harness, rooms, {"session_vm_order": {WG_A: {"order": light.id, "withheld": []}}})[0] == dense.id


def test_the_preferences_of_a_session_are_not_affected(harness: Harness) -> None:
    """A resume goes to its own VM with room, also when the hub withheld it from new sessions (step 1 is no step 2)."""
    dense, light = two_vms(harness)
    resumed = place(
        harness,
        {dense.id: ROOM, light.id: ROOM},
        instruction([light.id], [dense.id]),
        prefer=[dense.id],
    )
    assert resumed[0] == dense.id
    assert placements(harness)[-1]["reason"] == "preferred"


def test_a_new_subagent_takes_its_parents_vm_with_room_as_before(harness: Harness) -> None:
    dense, light = two_vms(harness)
    child = new_session(harness)

    async def body(manager: VmManager) -> str:
        measured(manager, {dense.id: ROOM, light.id: ROOM})
        manager.env.desired = lambda: instruction([light.id])
        bond = Bond(child, "0193001e-0000-7000-8000-0000000000aa", 1)
        return (await manager.ensure_vm(ORG, WG_A, session_id=child, prefer=[dense.id], bond=bond)).id

    assert harness.run(body) == dense.id


def test_no_new_vm_while_a_named_vm_has_room(harness: Harness) -> None:
    """At, around or above 12 open the hub names a VM with room in its order: it takes the session, no VM starts."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    vm = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=new_session(harness)))
    before = clones(harness)
    assert place(harness, {vm.id: ROOM}, instruction([vm.id]))[0] == vm.id
    assert clones(harness) == before


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        (None, ({}, ())),
        ({}, ({}, ())),
        (instruction(["vm-0000000b", "vm-0000000a", "vm-0000000b"], ["vm-0000000d", "vm-0000000c", "vm-0000000d"]),
         ({"vm-0000000b": 1, "vm-0000000a": 2}, ("vm-0000000d", "vm-0000000c"))),
        ({"session_vm_order": {WG_A: {"order": ["vm-0000000a"]}}}, ({}, ())),
        ({"session_vm_order": {WG_A: {"order": [1], "withheld": []}}}, ({}, ())),
        ({"session_vm_order": []}, ({}, ())),
    ],
)  # fmt: skip
def test_the_hubs_order_is_read_as_sent(desired: Any, expected: Any) -> None:
    assert hub_vm_order(desired, WG_A) == expected
