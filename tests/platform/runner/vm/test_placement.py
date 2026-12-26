"""U-RUN-vm placement (HOT-32; 05-runner.md sections 1.1, 3.2, 3.3): the room of a running VM is measured before every
placement, no fixed number of sessions per VM; a full or unmeasured VM gets no further session, a new VM takes it; a
change of the VM size applies to new VMs only - a VM of the older size keeps its sessions, takes no new one and stops
when its last session ended; the pool follows the current size; a restart of the runner ends no VM and no session;
every placement is logged and counted with the chosen VM, the measured room and the reason.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; every
`harness.run` builds a new `VmManager` over the same instances and store, as the daemon does after a restart.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import admission
from agent_runner.config import VM_DISK_FREE_MIN_MIB_DEFAULT
from agent_runner.errors import RunnerError
from agent_runner.vm import lifecycle, records, room
from agent_runner.vm.lifecycle import Bond, VmManager
from agent_runner.vm.pool import VmSettings
from agent_runner.vm.room import Room

from .guests import NOW, ORG, SETTINGS, WG_A, Harness

MIB = 1024 * 1024
MIN_FREE = VM_DISK_FREE_MIN_MIB_DEFAULT
"""`VM_DISK_FREE_MIN_MIB` of a device that does not set it (ADR-539)."""
LARGER = {"cpus": 8, "memory_mib": 16384}
"""A new size for the tests: it fits the harness budget next to one VM of the old size (8 GiB)."""


def settings(**changes: Any) -> VmSettings:
    return VmSettings(**{**SETTINGS.__dict__, **changes})


def new_session(harness: Harness) -> str:
    """A session in `vm_assigning` without a VM yet (the start's row before step 1)."""
    session_id = str(uuid.uuid4())
    harness.sql(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, created_at)"
        " VALUES (%s, %s, %s, %s, 'vm_assigning', %s)",
        (session_id, str(uuid.uuid4()), ORG, WG_A, NOW),
    )
    return session_id


def sessions(harness: Harness) -> dict[str, tuple[str | None, str]]:
    rows = harness.sql("SELECT id::text AS id, vm_id, state FROM runner.session")
    return {row["id"]: (row["vm_id"], row["state"]) for row in rows}


def set_state(harness: Harness, session_id: str, state: str) -> None:
    harness.sql("UPDATE runner.session SET state = %s WHERE id = %s", (state, session_id))


def measured(manager: VmManager, rooms: dict[str, Room]) -> list[str]:
    """The measured room per VM ID (`vm.room`); a VM not named has room. Returns the IDs in the order measured."""
    seen: list[str] = []

    async def session_room(row: Any) -> Room:
        seen.append(row.id)
        return rooms.get(row.id, ROOM)

    manager.env.session_room = session_room
    return seen


ROOM = Room(True, 4096, 480, 0.35)
"""Room measured: 4 GiB available, the largest session 480 MiB, load 35 % per vCPU."""
FULL = Room(False, 3072, 430, 1.075)
"""The finding of 2026-11-27: load 4.3 on 4 vCPUs."""


def placements(harness: Harness) -> list[dict[str, str | int]]:
    return [fields for name, fields in harness.logs if name == "vm.placement"]


def test_a_full_vm_the_new_session_lands_in_a_new_vm(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        old = await manager.ensure_vm(ORG, WG_A, session_id=first)
        rooms[old.id] = FULL  # measured before the placement: no room
        new = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return old, new, dict(manager.env.placements), dict(manager.env.room_checks)

    old, new, counted, checks = harness.run(body)
    assert new.id != old.id
    assert sessions(harness)[second] == (new.id, "vm_assigning")
    assert sessions(harness)[first] == (old.id, "vm_assigning")  # the first session stays where it is
    assert placements(harness)[-1] == {
        "wg_id": WG_A,
        "vm_id": new.id,
        "reason": "new_vm",
        "session_id": second,
        "cpus": 4,
        "memory_mib": 8192,
        "passed_over": f"{old.id}:full",
    }
    assert counted == {"new_vm": 2}
    assert checks == {"full": 1}


def test_a_vm_with_room_the_new_session_lands_in_the_same_vm(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})
        one = await manager.ensure_vm(ORG, WG_A, session_id=first)
        two = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return one, two, seen, dict(manager.env.placements), dict(manager.env.room_checks)

    one, two, seen, counted, checks = harness.run(body)
    assert two.id == one.id
    assert seen == [one.id]  # measured before the second placement
    assert [argv[0] for argv, _ in harness.fake.calls].count("clone") == 1
    assert placements(harness)[-1] == {
        "wg_id": WG_A,
        "vm_id": one.id,
        "reason": "room",
        "session_id": second,
        "cpus": 4,
        "memory_mib": 8192,
        "fits": "yes",
        "available_mib": 4096,
        "need_mib": 480,
        "load_pct": 35,
        "passed_over": "none",
    }
    assert (counted, checks) == ({"new_vm": 1, "room": 1}, {"room": 1})


def test_a_placement_on_a_running_vm_holds_no_core_and_a_new_vm_counts_once(harness: Harness) -> None:
    """Review of the merge with ADR-075 addendum 9: a placement ends the task's hold in the start queue (`placed`), but
    only a VM that really boots holds `START_CORES` and counts for the wait estimate - the new VM once (where its slot
    was taken), the second session on that running VM not at all."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        gate = manager.env.admission
        vm = await manager.ensure_vm(ORG, WG_A, session_id=first)
        booted = (gate.starting(), len(gate.admitted))
        again = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return vm.id, again.id, booted, (gate.starting(), len(gate.admitted))

    vm, again, booted, after = harness.run(body)
    assert again == vm
    assert booted == after == (admission.START_CORES, 1)


def test_a_new_subagent_leaves_its_parents_full_vm_for_a_new_one(harness: Harness) -> None:
    """ADR-364 addendum 1: the parent's VM of a new subagent is measured like any VM; without its reserve the subagent
    gets another VM - here a new one (`moved`, `via=new_vm`), not the full VM (formerly `stay=subagent`, HOT-48). A
    new task then takes the new VM that has room."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, other = new_session(harness), new_session(harness), new_session(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent)
        rooms[vm.id] = FULL
        bond = Bond(child, str(uuid.uuid4()), 1)
        subagent = await manager.ensure_vm(ORG, WG_A, session_id=child, prefer=[vm.id], bond=bond)
        new_task = await manager.ensure_vm(ORG, WG_A, session_id=other)
        return vm, subagent, new_task

    vm, subagent, new_task = harness.run(body)
    assert subagent.id != vm.id
    assert new_task.id == subagent.id
    moved = placements(harness)[1]
    assert (moved["reason"], moved["vm_id"], moved["from"], moved["via"], moved["passed_over"]) == (
        "moved", subagent.id, vm.id, "new_vm", f"{vm.id}:full",
    )  # fmt: skip
    assert "stay" not in moved
    assert placements(harness)[2]["reason"] == "room"
    assert not [name for name, _ in harness.logs if name == "alert vm_full_wait"]


def test_a_start_set_up_again_avoids_the_vm_it_failed_on(harness: Harness) -> None:
    """HOT-42: the start of a session that made no progress on its VM is set up again on another VM; `avoid` leaves
    that VM out even when it is preferred and has room, and it does not count as lost."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        vm = await manager.ensure_vm(ORG, WG_A, session_id=first)
        return vm, await manager.ensure_vm(ORG, WG_A, session_id=second, prefer=[vm.id], avoid=[vm.id])

    vm, placed = harness.run(body)
    assert placed.id != vm.id
    assert sessions(harness)[second] == (placed.id, "vm_assigning")
    assert placements(harness)[-1]["reason"] == "new_vm"
    assert ("vm.preference_skipped", {"vm_id": vm.id, "wg_id": WG_A}) in harness.logs


def test_the_sessions_of_a_vm_are_grouped_by_their_task(harness: Harness) -> None:
    """`records.session_tasks`: the task of every session on the VM that has not ended (main session and subagents
    of one task count together in `vm.room`)."""

    async def body(manager: VmManager) -> Any:
        await records.insert(
            manager.env.db, vm_id="vm-00000001", lima_name="row-vm-00000001", golden_version="g1", state="running",
            token_sha256="0" * 64, cpus=4, memory_mib=8192, created_at=NOW, org_id=ORG, wg_id=WG_A,
        )  # fmt: skip
        working = harness.session("vm-00000001", WG_A, "working")
        harness.session("vm-00000001", WG_A, "stopped")
        return working, await records.session_tasks(manager.env.db, "vm-00000001")

    harness.add_golden()
    working, found = harness.run(body, reconcile=False)
    task = harness.sql("SELECT task_id::text AS task FROM runner.session WHERE id = %s", (working,))[0]["task"]
    assert found == {working: task}


class Guest:
    """The answer of a guest's `GET /v1/metrics` (`vm.room.measure`): 8 GiB, 2.75 GiB available, load 0.4, a root
    file system of 40 GiB with `disk_free_mib` free, and the sessions it has started (`reported`)."""

    def __init__(self, reported: list[str], disk_free_mib: int = 30 * 1024) -> None:
        self.reported = reported
        self.disk_free_mib = disk_free_mib

    async def metrics(self) -> dict[str, Any]:
        vm: dict[str, float] = dict.fromkeys(("cpu_usage_usec", "uptime_seconds"), 1)
        vm |= {"mem_used_bytes": 5376 * MIB, "mem_total_bytes": 8192 * MIB, "load1": 0.4}
        vm |= {"disk_total_bytes": 40 * 1024 * MIB, "disk_used_bytes": (40 * 1024 - self.disk_free_mib) * MIB}
        vm |= {"net_rx_bytes": 0, "net_tx_bytes": 0}
        names = ("cpu_usage_usec", "tasks_current", "io_read_bytes", "io_write_bytes", "workspace_bytes")
        counts = dict.fromkeys(names, 1)
        sessions = [
            {"session_id": session_id, "state": "working", "mem_current_bytes": 512 * MIB, **counts}
            for session_id in self.reported
        ]
        return {"vm": vm, "sessions": sessions}

    async def aclose(self) -> None:
        return None


def test_a_session_placed_but_not_started_yet_holds_its_room(harness: Harness) -> None:
    """Review of HOT-32: the placement books the session on its VM long before the guest starts it. The real
    `room.checker` counts such a session (`records.session_tasks` names it, the guest does not report it yet) as one
    more largest task, so two new tasks one after the other do not both take the room for one."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    running, first, second = new_session(harness), new_session(harness), new_session(harness)
    guest = Guest([running])

    async def body(manager: VmManager) -> Any:
        async def client(_row: Any) -> Guest:
            return guest

        async def tasks_of(row: Any) -> dict[str, str]:
            return await records.session_tasks(manager.env.db, row.id)

        vm = await manager.ensure_vm(ORG, WG_A, session_id=running)
        set_state(harness, running, "working")
        manager.env.session_room = room.checker(
            SimpleNamespace(client=client, log=manager.env.log, held={}, clock=manager.env.clock),
            load_max=0.85,
            tasks_of=tasks_of,
            disk_min_mib=MIN_FREE,
        )
        # 2.75 GiB available, the largest task 512 MiB, the reserve of 2 GiB stays: room for one more task
        one = await manager.ensure_vm(ORG, WG_A, session_id=first)
        # the first one is booked but not started (the guest reports only `running`): it holds 512 MiB, no more room
        # (2.25 - 0.5 GiB would be below the reserve)
        two = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return vm, one, two

    vm, one, two = harness.run(body)
    assert one.id == vm.id
    assert two.id != vm.id
    judged = [fields for name, fields in harness.logs if name == "vm.session_room"]
    assert [(fields["fits"], fields.get("pending", 0), fields["available_mib"]) for fields in judged] == [
        ("yes", 0, 2816),
        ("no", 1, 2304),
    ]
    assert placements(harness)[-1]["passed_over"] == f"{vm.id}:full"


def test_an_unmeasured_vm_gets_no_new_session(harness: Harness) -> None:
    """A guest that does not answer its metrics in time is not a VM with room (HOT-32: look first)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        old = await manager.ensure_vm(ORG, WG_A, session_id=first)
        rooms[old.id] = Room(False)
        return old, await manager.ensure_vm(ORG, WG_A, session_id=second)

    old, new = harness.run(body)
    assert new.id != old.id
    assert placements(harness)[-1]["passed_over"] == f"{old.id}:unmeasured"


def test_a_vm_short_of_disk_takes_no_session_and_opens_again_once_its_guest_freed_space(harness: Harness) -> None:
    """ADR-539, the incident of 2026-12-03: a VM whose root file system was full kept taking new sessions (RAM and
    load had room), and each failed `sandbox_failed` at once - 102 within hours. Now the real `room.checker` passes
    such a VM over as `disk` with the measured free MiB in the log; once its guest removed ended sessions and the free
    disk is above `VM_DISK_FREE_MIN_MIB` again, the next placement takes it again, without an operator."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    running, first, second = new_session(harness), new_session(harness), new_session(harness)
    guest = Guest([running], disk_free_mib=0)
    full = Guest([first], disk_free_mib=0)  # the further VM fills up as well: only the freed one has room at the end

    async def body(manager: VmManager) -> Any:
        async def client(row: Any) -> Guest:
            return guest if row.id == vm.id else full

        async def tasks_of(row: Any) -> dict[str, str]:
            return await records.session_tasks(manager.env.db, row.id)

        vm = await manager.ensure_vm(ORG, WG_A, session_id=running)
        set_state(harness, running, "working")
        manager.env.session_room = room.checker(
            SimpleNamespace(client=client, log=manager.env.log, held={}, clock=manager.env.clock),
            load_max=0.85,
            tasks_of=tasks_of,
            disk_min_mib=MIN_FREE,
        )
        elsewhere = await manager.ensure_vm(ORG, WG_A, session_id=first)
        set_state(harness, first, "working")
        guest.disk_free_mib = MIN_FREE  # the guest freed space (`agent_guest.sessions.cleanup`)
        back = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return vm, elsewhere, back, dict(manager.env.room_checks)

    vm, elsewhere, back, checks = harness.run(body)
    assert elsewhere.id != vm.id
    assert back.id == vm.id
    judged = [fields for name, fields in harness.logs if name == "vm.session_room" and fields["vm_id"] == vm.id]
    refused, taken = judged
    assert (refused["fits"], refused["disk"], refused["disk_free_mib"]) == ("no", "low", 0)
    assert (taken["fits"], "disk" in taken, taken["disk_free_mib"]) == ("yes", False, MIN_FREE)
    assert placements(harness)[1]["passed_over"] == f"{vm.id}:disk"
    assert placements(harness)[2]["reason"] == "room"
    assert placements(harness)[2]["vm_id"] == vm.id
    assert checks["disk"] == 1 + (elsewhere.id < vm.id)  # the full further VM is measured first when its ID is lower


def test_a_preferred_vm_short_of_disk_is_left_like_a_full_one(harness: Harness) -> None:
    """A new main session that prefers a VM (`vm_id_pref`, `resume_from`) leaves it when its disk is short, and the
    VM is passed over as `disk` (05-runner.md section 3.3.1 "Preferred VMs")."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)
    rooms: dict[str, Room] = {}
    short = Room(False, 4096, 480, 0.35, 0.4, disk_free_mib=100, disk_low=True)

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        old = await manager.ensure_vm(ORG, WG_A, session_id=first)
        rooms[old.id] = short
        bond = Bond(session_id=second, task_id=str(uuid.uuid4()))
        return old, await manager.ensure_vm(ORG, WG_A, session_id=second, prefer=[old.id], bond=bond)

    old, new = harness.run(body)
    assert new.id != old.id
    assert placements(harness)[-1]["passed_over"] == f"{old.id}:disk"
    assert placements(harness)[-1]["reason"] == "moved"


def test_after_a_size_change_new_sessions_land_in_a_new_vm_and_the_old_ones_go_on(harness: Harness) -> None:
    """D5 of the sizes in cores: the hub owns the size (`vm_cpus` of each placement, the workgroup's
    `session_vm_cpus`); a running VM of another size keeps its sessions, takes no new task and is never resized."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first = new_session(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=first, cpus=4))
    assert (old.cpus, old.memory_mib) == (4, 8192)
    set_state(harness, first, "working")
    # the workgroup's `session_vm_cpus` became 8: the hub sends `vm_cpus` 8 with the next placement
    second = new_session(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})  # the old VM would still have room: its size alone decides
        new = await manager.ensure_vm(ORG, WG_A, session_id=second, cpus=8)
        return new, await manager.idle_pass()

    new, stopped = harness.run(body)
    assert new.id != old.id
    assert (new.cpus, new.memory_mib) == (8, 16384)
    assert stopped == []  # the old VM keeps its working session
    assert {row["id"]: row["state"] for row in harness.live()} == {old.id: "running", new.id: "running"}
    assert sessions(harness) == {first: (old.id, "working"), second: (new.id, "vm_assigning")}
    assert placements(harness)[-1]["passed_over"] == f"{old.id}:size"
    # its last session ends: the old VM is not stopped at once - it stops by the idle rule like any other VM
    set_state(harness, first, "stopped")
    set_state(harness, second, "working")
    assert harness.run(lambda manager: manager.idle_pass()) == []
    assert {row["id"]: row["state"] for row in harness.live()} == {old.id: "running", new.id: "running"}
    assert not [name for name, _fields in harness.logs if name == "vm.resized_stopped"]
    # a placement of the old size takes the old VM again: a VM is chosen by the size of each placement
    third = new_session(harness)

    async def again(manager: VmManager) -> Any:
        measured(manager, {new.id: FULL})
        return await manager.ensure_vm(ORG, WG_A, session_id=third, cpus=4)

    assert harness.run(again).id == old.id
    # a stopped VM of another size is replaced by one of the placement's size when its sessions may move
    harness.run(lambda manager: manager.stop_vm(old.id))
    set_state(harness, third, "stopped")
    fourth = new_session(harness)

    async def replaced(manager: VmManager) -> Any:
        measured(manager, {new.id: FULL})
        return await manager.ensure_vm(ORG, WG_A, session_id=fourth, cpus=8)

    fourth_vm = harness.run(replaced)
    assert fourth_vm.id not in (old.id, new.id)
    assert (fourth_vm.cpus, fourth_vm.memory_mib) == (8, 16384)
    assert ("vm.size_replaced", {"vm_id": old.id, "cpus": 4, "memory_mib": 8192}) in harness.logs
    assert old.id not in {row["id"] for row in harness.live()}
    assert placements(harness)[-1]["reason"] == "replaced"


@pytest.mark.parametrize("cpus", [1, 2, 4, 8, 12])
def test_a_new_vm_has_the_cores_of_its_placement(harness: Harness, cpus: int) -> None:
    """Every size of the class sold (M6, the device's class without a device state): N cores and `2048 * N` MiB RAM,
    cloned with exactly these values."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first = new_session(harness)
    row = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=first, cpus=cpus))
    assert (row.cpus, row.memory_mib) == (cpus, 2048 * cpus)
    clones = [" ".join(argv) for argv, _ in harness.fake.calls if argv[0] == "clone"]
    assert any(f".cpus = {cpus}" in argv and f'.memory = "{2 * cpus}GiB"' in argv for argv in clones)


@pytest.mark.parametrize("cpus", [0, 13, -1])
def test_a_placement_of_other_cores_starts_nothing(harness: Harness, cpus: int) -> None:
    harness.add_golden()
    first = new_session(harness)

    async def body(manager: VmManager) -> RunnerError:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=first, cpus=cpus)
        return caught.value

    failed = harness.run(body)
    assert (failed.code, failed.name) == ("vm_start_failed", "vm_size_invalid")
    assert harness.live() == []
    assert placements(harness)[-1]["detail"] == "vm_size_invalid"  # visible in the log, nothing started


def test_a_session_whose_size_the_hub_named_nowhere_gets_no_new_vm(harness: Harness) -> None:
    """Review 2 of #1085: a session the hub does not list and whose size it named nowhere (`size_named` False) never
    gets a VM of the pool's size: no new VM and no other VM of the workgroup - refused `vm_start_failed`
    `vm_size_invalid`, logged. The VMs that run go on."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, unnamed = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        running = await manager.ensure_vm(ORG, WG_A, session_id=first, cpus=4)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=unnamed, size_named=False)
        return running, caught.value

    running, failed = harness.run(body)
    assert (failed.code, failed.name) == ("vm_start_failed", "vm_size_invalid")
    assert [row["id"] for row in harness.live()] == [running.id]
    assert sessions(harness)[unnamed] == (None, "vm_assigning")
    assert (placements(harness)[-1]["reason"], placements(harness)[-1]["detail"]) == ("refused", "vm_size_invalid")


def test_a_session_whose_size_the_hub_named_nowhere_keeps_its_preferred_vm(harness: Harness) -> None:
    """Review 2 of #1085: its own or its parent's VM needs no size decision - a resume or a child still goes there."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        vm = await manager.ensure_vm(ORG, WG_A, session_id=parent, cpus=4)
        bond = Bond(child, str(uuid.uuid4()), 1)
        placed = await manager.ensure_vm(ORG, WG_A, session_id=child, prefer=[vm.id], bond=bond, size_named=False)
        return vm, placed

    vm, placed = harness.run(body)
    assert placed.id == vm.id
    assert placements(harness)[-1]["reason"] == "preferred"


def test_a_test_task_session_whose_size_the_hub_named_nowhere_gets_only_the_tasks_vm(harness: Harness) -> None:
    """Review 1 of #1226 (ADR-112, ADR-1085): a session of a test workgroup's task whose size the hub named
    nowhere (`dedicated` with `size_named` False) goes to the preferred VM of its task; without a usable one
    of the task a fresh VM would need the size the hub did not name - refused `vm_start_failed`
    `vm_size_invalid`, logged, nothing started."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    task = str(uuid.uuid4())
    first, second, child, other = (new_session(harness) for _ in range(4))

    async def refused(manager: VmManager, session_id: str, prefer: list[str]) -> RunnerError:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=session_id, prefer=prefer, dedicated=task, size_named=False)
        return caught.value

    # without a VM of the task: nothing to take, no new VM of a guessed size
    failed = harness.run(lambda manager: refused(manager, first, []))
    assert (failed.code, failed.name) == ("vm_start_failed", "vm_size_invalid")
    assert harness.live() == []
    assert sessions(harness)[first] == (None, "vm_assigning")
    assert (placements(harness)[-1]["reason"], placements(harness)[-1]["detail"]) == ("refused", "vm_size_invalid")

    # with the task's VM: a child that prefers it lands there; one that names no VM of the task is refused
    async def body(manager: VmManager) -> Any:
        own = await manager.ensure_vm(ORG, WG_A, session_id=second, dedicated=task, cpus=4)
        placed = await manager.ensure_vm(ORG, WG_A, session_id=child, prefer=[own.id], dedicated=task, size_named=False)
        return own, placed, await refused(manager, other, [])

    own, placed, unpreferred = harness.run(body)
    assert (own.dedicated_task_id, placed.id) == (task, own.id)
    assert sessions(harness)[child] == (own.id, "vm_assigning")
    assert (unpreferred.code, unpreferred.name) == ("vm_start_failed", "vm_size_invalid")
    assert [row["id"] for row in harness.live()] == [own.id]


def test_after_a_newer_golden_new_tasks_land_in_a_new_vm_and_the_old_one_keeps_its_own(harness: Harness) -> None:
    """A running VM of an older golden takes no new task once a newer golden is ready (its guest lacks the newer
    operation types, e.g. `github.bundle`, and a VM that keeps taking tasks never drains to move); it keeps its own
    sessions, a resume (here of a child) still goes there. A new subagent does not (`test_subagent_placement.py`)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first = new_session(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=first))
    set_state(harness, first, "working")
    harness.add_golden("g2", minute=5)
    second, child = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})  # the old VM would still have room: its golden alone decides
        new = await manager.ensure_vm(ORG, WG_A, session_id=second)
        subagent = await manager.ensure_vm(
            ORG, WG_A, session_id=child, prefer=[old.id], bond=Bond(child, str(uuid.uuid4()), 1, old.id)
        )
        return new, subagent, seen, dict(manager.env.room_checks)

    new, subagent, seen, checks = harness.run(body)
    assert new.id != old.id
    assert new.golden_version == "g2"
    assert subagent.id == old.id
    assert seen == [old.id]  # measured for the preferred subagent only
    assert checks == {"golden": 1}
    assert sessions(harness)[first] == (old.id, "working")
    assert placements(harness)[-2]["passed_over"] == f"{old.id}:golden"
    assert placements(harness)[-2]["reason"] == "new_vm"


def test_without_a_slot_a_vm_of_an_older_golden_with_room_still_takes_the_new_task(harness: Harness) -> None:
    """No slot for a VM of the newest golden (`capacity_exhausted`): a running VM of an older golden with room takes the
    new task rather than refusing it; without room there the placement is refused."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first = new_session(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=first))
    set_state(harness, first, "working")
    harness.add_golden("g2", minute=5)
    harness.physical_mib = 32768 + 8400  # one slot, held by the old VM: no slot for a VM of the newest golden
    second, third = new_session(harness), new_session(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        placed = await manager.ensure_vm(ORG, WG_A, session_id=second)
        rooms[old.id] = FULL
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=third)
        return placed, caught.value.code

    placed, code = harness.run(body)
    assert placed.id == old.id
    assert code == "capacity_exhausted"
    assert placements(harness)[-2]["reason"] == "room"
    assert placements(harness)[-2]["passed_over"] == f"{old.id}:golden"
    assert placements(harness)[-1]["reason"] == "refused"
    assert placements(harness)[-1]["passed_over"] == f"{old.id}:golden,{old.id}:full"


def test_a_stopped_vm_of_the_old_size_whose_sessions_may_not_move_stays_for_them(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first = new_session(harness)

    async def stop(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A, session_id=first)
        return await manager.stop_vm(row.id)

    old = harness.run(stop)
    set_state(harness, first, "suspended")  # paused without a checkpoint: it may not move
    harness.settings = settings(pool_size=0, **LARGER)
    second = new_session(harness)
    new = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=second))
    assert new.id != old.id
    assert {row["id"]: row["state"] for row in harness.live()} == {old.id: "stopped", new.id: "running"}
    assert placements(harness)[-1]["passed_over"] == f"{old.id}:size"
    # the suspended session's own VM is still restarted for it (its work lives there)
    resumed = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[old.id]))
    assert (resumed.id, resumed.state, resumed.cpus) == (old.id, "running", 4)
    assert placements(harness)[-1]["reason"] == "preferred"


def test_a_restart_of_the_runner_ends_no_session(harness: Harness) -> None:
    """05-runner.md section 1.1: VMs and sessions go on over a restart of the runner, also when the size changed."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    working, idle = new_session(harness), new_session(harness)

    async def start(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A, session_id=working)
        await manager.ensure_vm(ORG, WG_A, session_id=idle)
        return row

    vm = harness.run(start)
    set_state(harness, working, "working")
    set_state(harness, idle, "idle")
    before = sessions(harness)
    harness.settings = settings(pool_size=1, **LARGER)
    harness.logs.clear()

    async def restart(manager: VmManager) -> Any:
        counts = await manager.reconcile()  # what the daemon does first after its start
        await manager.refill()
        await manager.golden_switch.run_pass()
        await manager.health_pass()
        return counts, await manager.idle_pass()

    counts, stopped = harness.run(restart, reconcile=False)
    assert counts == {"deleted": 0, "missing": 0, "state": 0, "unknown": 0, "tokens": 0}
    assert stopped == []
    assert sessions(harness) == before
    states = {row["id"]: row["state"] for row in harness.live()}
    assert states[vm.id] == "running"
    assert harness.fake.instances[vm.lima_name]["status"] == "Running"
    stops = [argv for argv, _ in harness.fake.calls if argv[0] in ("stop", "delete") and vm.lima_name in argv]
    assert stops == []
    assert not [name for name, _fields in harness.logs if name in ("vm.idle_stopped", "vm.resized_stopped")]


def test_the_pool_follows_the_current_size(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=1)
    assert harness.run(lambda manager: manager.refill()) == 1
    old = harness.live()[0]["id"]
    harness.settings = settings(pool_size=1, **LARGER)
    first = new_session(harness)

    async def take(manager: VmManager) -> Any:
        # before the refill replaced it, the pool VM of the old size is not taken for a session
        return await manager.ensure_vm(ORG, WG_A, session_id=first)

    taken = harness.run(take)
    assert taken.id != old
    assert (taken.cpus, taken.memory_mib) == (8, 16384)
    assert harness.run(lambda manager: manager.refill()) == 1
    pool = [row for row in harness.sql("SELECT id, state, cpus, memory_mib FROM runner.vm") if row["state"] == "pool"]
    assert [(row["cpus"], row["memory_mib"]) for row in pool] == [(8, 16384)]
    assert ("vm.pool_resized", {"vm_id": old, "cpus": 4, "memory_mib": 8192}) in harness.logs


def test_a_placement_that_waited_for_its_workgroup_says_how_long(harness: Harness) -> None:
    """2026-12-04: a start's step `vm` took 11 minutes (`path=clone`). Every choice of a workgroup - with the clone or
    restart it ends in - runs under the workgroup's lock, so a start waits behind the others of its workgroup; the
    placement line names that wait (`wg_wait_ms`) from `WG_WAIT_NOTED_S` on, a short one is left out (tests above)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first = new_session(harness)

    async def body(manager: VmManager) -> Any:
        real = manager.env.clock
        later = [0.0]
        manager.env.clock = lambda: real() + later[0]
        lock = manager.lock(WG_A)
        await lock.acquire()  # another start of the workgroup holds it (its clone runs)
        placing = asyncio.ensure_future(manager.ensure_vm(ORG, WG_A, session_id=first))
        while not getattr(lock, "_waiters", None):
            await asyncio.sleep(0.01)  # the placement asked and waits for the lock
        later[0] = 2.5  # the other start took 2.5 s
        lock.release()
        return await placing

    harness.run(body)
    waited = placements(harness)[-1]["wg_wait_ms"]
    assert isinstance(waited, int)
    assert waited >= 2500


def test_a_start_behind_others_of_its_workgroup_goes_back_to_the_hub(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2928 (2026-12-26: five sessions waited 6 to 15 minutes on one device): a start the hub places again does not
    stay behind the clones of its workgroup longer than `LOCK_WAIT_S`; it is refused, so another device takes it. One
    without a task of the hub, and a resume, wait as before, and the lock is free for the next one."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    monkeypatch.setattr(lifecycle, "LOCK_WAIT_S", 0.05)
    first, second, third = new_session(harness), new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        lock = manager.lock(WG_A)
        await lock.acquire()  # another start of the workgroup holds it (its clone runs)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=first, task_id=str(uuid.uuid4()))
        patient = asyncio.ensure_future(manager.ensure_vm(ORG, WG_A, session_id=second))
        await asyncio.sleep(0.2)
        assert not patient.done()
        lock.release()
        row = await patient
        after = await manager.ensure_vm(ORG, WG_A, session_id=third, task_id=str(uuid.uuid4()))
        return (caught.value.code, caught.value.name), row.id, after.id

    refused, patient, after = harness.run(body)
    assert refused == ("capacity_exhausted", lifecycle.LOCK_BUSY)
    assert patient == after
    line = placements(harness)[0]
    assert (line["session_id"], line["reason"], line["code"]) == (first, "refused", "capacity_exhausted")
    assert line["detail"] == lifecycle.LOCK_BUSY


def test_a_refused_placement_is_logged_and_counted(harness: Harness) -> None:
    """No running VM with room, no stopped VM and no ready golden: refused (the hub places the next attempt)."""
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, dict(manager.env.placements)

    assert harness.run(body) == ("capacity_exhausted", {"refused": 1})
    assert placements(harness) == [
        {
            "wg_id": WG_A,
            "vm_id": "none",
            "reason": "refused",
            "passed_over": "none",
            "code": "capacity_exhausted",
            "detail": "golden",  # the reason of the refusal (Release 44)
        }
    ]
