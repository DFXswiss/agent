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
    """The placement `sessions.start` asks for a new subagent: its parent's VM preferred, the bond of a new child."""
    return manager.ensure_vm(ORG, WG_A, session_id=child, prefer=[parent_vm], bond=Bond(child, task, 1))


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


def test_with_no_other_vm_a_subagent_stays_on_its_full_parent_vm_and_the_stay_is_logged(harness: Harness) -> None:
    """HOT-48: a running session is never refused. No further VM fits on the host: the subagent stays on its parent's
    full VM with the code as the reason, logged, alerted and counted as `preferred`."""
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
        return vm, await start_child(manager, child, task, vm.id), dict(manager.env.placements)

    vm, placed, counted = harness.run(body)
    assert placed.id == vm.id
    assert sessions(harness)[child] == (vm.id, "vm_assigning")
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["fits"], line["passed_over"]) == (
        "preferred", "capacity_exhausted", "no", f"{vm.id}:full",
    )  # fmt: skip
    assert "from" not in line
    assert counted == {"new_vm": 1, "preferred": 1}
    assert alerts(harness) == [
        {"vm_id": vm.id, "wg_id": WG_A, "stay": "capacity_exhausted", "session_id": child, **FULL.fields()}
    ]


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
