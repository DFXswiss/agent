"""U-RUN-vm ADR-075 addendum 9: a new subagent is placed by the same rules as every other session. Its parent's VM is a
preference like any other: with room it takes the subagent; full or unmeasured, of an older size or of an older golden,
it is left for a running VM with room, a stopped VM or a new VM - also while the parent works there. Only when no other
VM can be had (`capacity_exhausted`) does the subagent stay, with the code as its logged reason. A resumed child keeps
its own VM (a child has no context checkpoint). A VM of an older golden drains because new subagents no longer land on
it, and the switch to the newest golden and `agent-runner vm replace` then move it.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; the room of a
VM is set per test (`vm.room` itself is covered in `test_room.py`).
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.admission import SESSION, requesting
from agent_runner.errors import RunnerError
from agent_runner.vm.lifecycle import Bond, VmManager
from agent_runner.vm.room import Room

from .guests import ORG, WG_A, Harness
from .test_golden_switch import Checkpoints, outdated_stopped, run_pass
from .test_placement import FULL, LARGER, ROOM, measured, new_session, placements, sessions, set_state, settings
from .test_preferred_room import alerts, task_of
from .test_vm_replace import replace, request

ONE_SLOT = 32768 + 8400
"""Room on the host for one VM with its host share: no further VM can be had (`capacity_exhausted`)."""


def family(harness: Harness) -> tuple[str, str, str]:
    """A parent session and its child being started (`depth` 1, the parent's task), both without a VM yet:
    `(parent, child, task)`."""
    parent, child = new_session(harness), new_session(harness)
    task = task_of(harness, parent)
    child_of(harness, child, parent, task)
    return parent, child, task


def child_of(harness: Harness, session: str, parent: str, task: str) -> None:
    """Make `session` a child (`depth` 1) of `parent` in `task`."""
    harness.sql(
        "UPDATE runner.session SET task_id = %s, depth = 1, parent_id = %s WHERE id = %s", (task, parent, session)
    )


def start_child(manager: VmManager, child: str, task: str, parent_vm: str) -> Any:
    """The placement `sessions.start` asks for a new subagent: its parent's VM preferred, the bond of a new child, its
    task for the VM start queue."""
    return manager.ensure_vm(ORG, WG_A, session_id=child, prefer=[parent_vm], bond=Bond(child, task, 1), task_id=task)


def held(manager: VmManager, task: str) -> Any:
    """The hold of the task in the device's VM start queue (VM-QUEUE), None without one."""
    with requesting(task):
        return manager.env.admission.hold(SESSION)


def test_a_subagent_leaves_its_full_parent_vm_for_a_vm_with_room_while_the_parent_works_there(harness: Harness) -> None:
    """The finding of 2026-12-02: a subagent was placed on its parent's full VM (`stay=subagent`). It goes to the VM
    with room now, although its parent works on the full one (no `task_active` hold for a new child)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        set_state(harness, parent, "working")
        rooms[vm.id] = FULL
        other = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
        placed = await start_child(manager, child, task, vm.id)
        return vm, other, placed, dict(manager.env.placements)

    vm, other, placed, counted = harness.run(body)
    assert placed.id == other.id != vm.id
    assert sessions(harness)[child] == (other.id, "vm_assigning")
    assert sessions(harness)[parent] == (vm.id, "working")
    assert placements(harness)[-1] == {
        "wg_id": WG_A,
        "vm_id": other.id,
        "reason": "moved",
        "session_id": child,
        "cpus": 4,
        "memory_mib": 8192,
        **ROOM.fields(),
        "passed_over": f"{vm.id}:full",
        "from": vm.id,
        "via": "room",
    }
    assert counted["moved"] == 1
    assert alerts(harness) == []


def test_a_subagent_whose_parent_vm_cannot_be_measured_gets_a_new_vm(harness: Harness) -> None:
    """The overloaded VMs of 2026-12-02 did not answer `GET /v1/metrics` in time: unmeasured is no room, for a
    subagent as for a new task."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        set_state(harness, parent, "working")
        rooms[vm.id] = Room(False)
        return vm, await start_child(manager, child, task, vm.id)

    vm, placed = harness.run(body)
    assert placed.id != vm.id
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == (
        "moved", vm.id, "new_vm", f"{vm.id}:unmeasured",
    )  # fmt: skip
    assert "fits" not in line
    assert "stay" not in line
    assert alerts(harness) == []


def test_a_subagent_whose_parent_vm_has_room_stays_there(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        set_state(harness, parent, "working")
        return vm, await start_child(manager, child, task, vm.id), seen, dict(manager.env.room_checks)

    vm, placed, seen, checks = harness.run(body)
    assert placed.id == vm.id
    assert seen == [vm.id]
    assert checks == {}  # a preferred VM with room is no passed-over check
    line = placements(harness)[-1]
    assert (line["reason"], line["fits"], line["passed_over"]) == ("preferred", "yes", "none")
    assert "stay" not in line
    assert "from" not in line


def test_with_no_other_vm_a_subagent_is_refused_and_never_packed_onto_its_full_parent_vm(harness: Harness) -> None:
    """ADR-364 addendum 1 over HOT-48: no further VM fits on the host and the parent's VM is below its reserve - the new
    subagent is refused with the code (its parent learns the failed start) instead of being packed onto the full VM
    (2026-12-02: session VMs packed down to 340-520 MiB available, then `guest_unreachable`). Since WORK-START the
    refusal goes back to the hub at once: the hub keeps the order of the task's starts and places the next attempt, so
    the device keeps no hold of the task in its own start queue (05-runner.md section 3.8)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        set_state(harness, parent, "working")
        rooms[vm.id] = FULL
        harness.physical_mib = ONE_SLOT
        with pytest.raises(RunnerError) as caught:
            await start_child(manager, child, task, vm.id)
        admission = manager.env.admission
        return vm, caught.value, held(manager, task), admission.report()["entries"], dict(await admission.waiting())

    vm, error, hold, entries, waiting = harness.run(body)
    assert (error.code, error.name) == ("capacity_exhausted", "memory")
    # refused: the hub's next attempt comes by its central order; no hold, entry or reservation stays on the device
    assert (hold, entries, waiting) == (None, [], {})
    assert sessions(harness)[child][0] != vm.id
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["passed_over"]) == ("refused", "capacity_exhausted", f"{vm.id}:full")
    assert alerts(harness) == []


def test_a_subagent_passes_over_its_parent_vm_of_an_older_golden_a_resumed_child_does_not(harness: Harness) -> None:
    """The golden rule of a new task (addendum 8) holds for a new subagent: its parent's VM of an older golden is
    passed over before any room is measured, the subagent gets a VM of the newest golden. A resumed child keeps its own
    VM: its conversation is only there."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    harness.add_golden("g2", minute=5)
    resumed = harness.session(old.id, WG_A, "resuming")
    child_of(harness, resumed, parent, task)

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})
        placed = await start_child(manager, child, task, old.id)
        checks = dict(manager.env.room_checks)
        again = await manager.ensure_vm(ORG, WG_A, prefer=[old.id], bond=Bond(resumed, task, 1, old.id))
        return placed, seen, checks, again

    placed, seen, checks, again = harness.run(body)
    assert placed.id != old.id
    assert placed.golden_version == "g2"
    assert seen == [old.id]  # measured for the resumed child only, never for the new one
    assert checks == {"golden": 1}
    line = placements(harness)[-2]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == (
        "moved", old.id, "new_vm", f"{old.id}:golden",
    )  # fmt: skip
    assert again.id == old.id
    assert placements(harness)[-1]["reason"] == "preferred"


def test_without_another_vm_a_subagent_stays_on_its_parent_vm_of_an_older_golden(harness: Harness) -> None:
    """No VM of the newest golden can be had: the subagent stays on its parent's outdated VM, whose room is measured
    then for the log; the stay names the code (`capacity_exhausted`)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    harness.add_golden("g2", minute=5)
    harness.physical_mib = ONE_SLOT

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})
        return await start_child(manager, child, task, old.id), seen

    placed, seen = harness.run(body)
    assert placed.id == old.id
    assert seen == [old.id]  # measured once, for the stay
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["fits"], line["passed_over"]) == (
        "preferred", "capacity_exhausted", "yes", f"{old.id}:golden",
    )  # fmt: skip
    assert alerts(harness) == []  # it has room: no alert


def outdated_pair(harness: Harness, rooms: dict[str, Room]) -> tuple[str, str, str, str]:
    """Two running VMs of golden `g1` - the parent's and one of another task -, `g2` the newest ready golden, no room on
    the host for a further VM: `(parent_vm, other_vm, child, task)`."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)

    async def body(manager: VmManager) -> tuple[str, str]:
        measured(manager, rooms)
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        rooms[vm.id] = FULL
        other = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
        del rooms[vm.id]
        return vm.id, other.id

    parent_vm, other_vm = harness.run(body)
    set_state(harness, parent, "working")
    harness.add_golden("g2", minute=5)
    harness.physical_mib = 32768 + 2 * 8400  # the two VMs: no slot for a VM of the newest golden
    return parent_vm, other_vm, child, task


def test_without_a_new_vm_a_subagent_takes_its_outdated_parent_vm_before_another_outdated_one(harness: Harness) -> None:
    """Review of addendum 9: no VM of the newest golden can be had; both VMs of the older golden have room. The
    subagent stays on its parent's VM (its preference) rather than on the other task's VM."""
    rooms: dict[str, Room] = {}
    parent_vm, other_vm, child, task = outdated_pair(harness, rooms)

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, rooms)
        return await start_child(manager, child, task, parent_vm), seen, held(manager, task)

    placed, seen, hold = harness.run(body)
    assert placed.id == parent_vm
    assert seen == [parent_vm]  # the other VM is not even measured
    assert hold is None
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["fits"], line["passed_over"]) == (
        "preferred", "capacity_exhausted", "yes", f"{parent_vm}:golden,{other_vm}:golden",
    )  # fmt: skip


def test_without_a_new_vm_a_subagent_takes_another_outdated_vm_when_its_parent_vm_is_full(harness: Harness) -> None:
    """The parent's outdated VM has no room either: the other VM of the older golden with room takes the subagent (the
    fallback of addendum 8), logged as a move from the parent's VM."""
    rooms: dict[str, Room] = {}
    parent_vm, other_vm, child, task = outdated_pair(harness, rooms)
    rooms[parent_vm] = FULL

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, rooms)
        return await start_child(manager, child, task, parent_vm), seen

    placed, seen = harness.run(body)
    assert placed.id == other_vm
    assert seen == [parent_vm, other_vm]
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == (
        "moved", parent_vm, "room", f"{parent_vm}:golden,{other_vm}:golden",
    )  # fmt: skip


def test_without_a_new_vm_a_subagent_takes_its_parent_vm_of_an_older_size_only_with_room(harness: Harness) -> None:
    """A parent's VM passed over for its size is measured only when no VM of the current size can be had: with room the
    subagent stays there (ADR-075 addendum 9), below its reserve it is refused (ADR-364 addendum 1)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    harness.settings = settings(pool_size=0, **LARGER)
    harness.physical_mib = ONE_SLOT  # no room for a VM of the larger size

    async def full(manager: VmManager) -> Any:
        seen = measured(manager, {old.id: FULL})
        with pytest.raises(RunnerError) as caught:
            await start_child(manager, child, task, old.id)
        return caught.value.code, seen

    assert harness.run(full) == ("capacity_exhausted", [old.id])
    assert placements(harness)[-1]["reason"] == "refused"

    async def roomy(manager: VmManager) -> Any:
        seen = measured(manager, {old.id: ROOM})
        return await start_child(manager, child, task, old.id), seen

    placed, seen = harness.run(roomy)
    assert placed.id == old.id
    assert seen == [old.id]
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["fits"], line["passed_over"]) == (
        "preferred", "capacity_exhausted", "yes", f"{old.id}:size",
    )  # fmt: skip


def test_without_a_new_vm_a_later_preference_of_an_older_size_with_room_takes_the_subagent(harness: Harness) -> None:
    """Review of the size fallback: every preferred VM passed over for its size is tried in order, not only the first
    one left - the hub's `vm_id_pref` (full) comes first, the parent's VM (room) second; both of the older size, no VM
    of the current size fits."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    other = new_session(harness)
    rooms: dict[str, Room] = {}

    async def make(manager: VmManager) -> Any:
        measured(manager, rooms)
        first = await manager.ensure_vm(ORG, WG_A, session_id=other)
        rooms[first.id] = FULL
        second = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        return first.id, second.id

    pref, own = harness.run(make)
    assert pref != own
    set_state(harness, parent, "working")
    harness.settings = settings(pool_size=0, **LARGER)
    harness.physical_mib = ONE_SLOT  # no room for a VM of the larger size

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {pref: FULL})
        bond = Bond(child, task, 1)
        placed = await manager.ensure_vm(ORG, WG_A, session_id=child, prefer=[pref, own], bond=bond, task_id=task)
        return placed.id, seen

    placed, seen = harness.run(body)
    assert placed == own
    assert seen == [pref, own]
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["fits"]) == ("preferred", "capacity_exhausted", "yes")


def test_a_subagent_passes_over_its_parent_vm_of_an_older_size(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    harness.settings = settings(pool_size=0, **LARGER)  # the operator sets a larger size and restarts the runner

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})
        return await start_child(manager, child, task, old.id), seen

    placed, seen = harness.run(body)
    assert placed.id != old.id
    assert (placed.cpus, placed.memory_mib) == (8, 16384)
    assert old.id not in seen
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == (
        "moved", old.id, "new_vm", f"{old.id}:size",
    )  # fmt: skip


def test_a_stopped_parent_vm_of_an_older_golden_is_judged_as_for_a_new_task(harness: Harness) -> None:
    """A stopped preferred VM is restarted for a main session's preference regardless of its golden; for a new
    subagent it is no preference then: step 3 replaces it by a VM of the newest golden (its sessions may move)."""
    old = outdated_stopped(harness)
    _parent, child, task = family(harness)

    placed = harness.run(lambda manager: start_child(manager, child, task, old.id))
    assert placed.golden_version == "g2"
    assert old.id not in {row["id"] for row in harness.live()}
    assert placements(harness)[-1]["reason"] == "replaced"
    assert ("vm.golden_replaced", {"vm_id": old.id, "golden_version": "g2"}) in harness.logs


def test_an_outdated_vm_with_a_working_parent_drains_and_moves_once_its_sessions_are_paused(harness: Harness) -> None:
    """The finding of 2026-12-02: long tasks kept starting subagents on VMs of an older golden, every child held the VM
    (`subagent`), and the switch never ran. Now the child lands on a VM of the newest golden; once the parent is paused
    with its checkpoint, the switch moves the old VM while the child still works elsewhere."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    harness.add_golden("g2", minute=5)

    placed = harness.run(lambda manager: start_child(manager, child, task, old.id))
    set_state(harness, child, "working")
    hook = Checkpoints(harness)
    assert run_pass(harness, hook) == []  # the parent works: the VM waits
    set_state(harness, parent, "suspended")  # paused with a complete checkpoint (the hook vouches)

    assert run_pass(harness, hook) == [old.id]
    live = {row["id"]: row["golden_version"] for row in harness.live()}
    assert old.id not in live
    assert live[placed.id] == "g2"
    assert set(live.values()) == {"g2"}
    assert sessions(harness)[child] == (placed.id, "working")


def test_vm_replace_waits_for_a_child_on_the_vm_and_runs_once_it_ended(harness: Harness) -> None:
    """`agent-runner vm replace` of a full VM: a new subagent of its working parent goes elsewhere; a child that runs on
    the VM itself holds it (`subagent`: no checkpoint) until it ended; then, with the parent paused, the VM is
    replaced."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        set_state(harness, parent, "working")
        rooms[vm.id] = FULL
        return vm, await start_child(manager, child, task, vm.id)

    vm, placed = harness.run(body)
    assert placed.id != vm.id
    earlier = harness.session(vm.id, WG_A, "idle")  # a child placed there before the VM was full
    child_of(harness, earlier, parent, task)
    set_state(harness, parent, "suspended")
    hook = Checkpoints(harness)
    request(harness, vm.id)

    assert replace(harness, hook) == []
    assert hook.paused == []  # a child is never paused or moved by the switch
    assert {row["id"] for row in harness.live()} == {vm.id, placed.id}
    set_state(harness, earlier, "stopped")
    assert replace(harness, hook) == [vm.id]
    assert vm.id not in {row["id"] for row in harness.live()}
    assert sessions(harness)[child] == (placed.id, "vm_assigning")
