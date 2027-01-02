"""U-RUN-vm golden switch (`vm.golden_switch`, ADR-093 addendum of 2026-12-22): a switch never leaves more running VMs,
or more memory and disk promised to running VMs, than it found. An outdated VM without a paused session to carry over
is deleted without a successor; the successor made for paused sessions is left stopped, and their resume restarts it.
A resume placed on a VM that its guest has not taken yet (`VmEnv.held`) keeps that VM from being stopped or retired.
Lima is the fake of `guests.py`, the store a real PostgreSQL database."""

from __future__ import annotations

import uuid
from typing import Any

from agent_runner.vm import records
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.records import VmRow

from .guests import WG_A, WG_B, Harness, hub_start
from .test_golden_switch import Checkpoints, outdated_running, upgrades
from .test_lifecycle import settings, stop_vm_of

Footprint = tuple[int, int, int]


async def footprint(manager: VmManager) -> Footprint:
    """What the device has running and promised: the running VM rows, the memory promised to the VM rows that hold a
    slot (`Capacity.promised_mib`) and the nominal disk of every VM row that may still grow (neither deleted nor
    stopped, `records.disks`, as `Pool.disk_room_gib` counts it before what the VMs wrote)."""
    running = await records.live(manager.env.db, "running")
    capacity = await manager.capacity()
    disks = await records.disks(manager.env.db)
    return len(running), capacity.promised_mib, sum(int(disk["gib"]) for disk in disks if disk["state"] != "stopped")


def switched(harness: Harness, hook: Checkpoints) -> tuple[Footprint, list[str], Footprint]:
    """One pass of the switch with the hub reading its status: the footprint before, the VMs it moved, after."""

    async def body(manager: VmManager) -> tuple[Footprint, list[str], Footprint]:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        before = await footprint(manager)
        moved = await manager.golden_switch.run_pass()
        return before, moved, await footprint(manager)

    result: tuple[Footprint, list[str], Footprint] = harness.run(body)
    return result


def deleted(harness: Harness, vm_id: str) -> list[dict[str, Any]]:
    return [event for event in harness.events if event["vm_id"] == vm_id and event.get("state") == "deleted"]


def test_outdated_vms_without_sessions_are_retired_without_a_running_successor(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped: VmRow = stop_vm_of(harness, WG_A)
    running: VmRow = harness.run(lambda manager: hub_start(manager, WG_B))
    harness.session(running.id, WG_B, "stopped")  # an ended session holds nothing
    harness.add_golden("g2", minute=5)
    hook = Checkpoints(harness)

    before, moved, after = switched(harness, hook)

    assert sorted(moved) == sorted([stopped.id, running.id])
    assert before[0] == 1
    assert after == (0, 0, 0)  # no running VM, no memory and no disk promised: nothing was made for nobody
    assert harness.live() == []
    assert harness.sql("SELECT * FROM runner.golden_switch") == []
    for row in (stopped, running):
        assert [event.get("replaced_by") for event in deleted(harness, row.id)] == [None]
        assert ("vm.golden_retired", {"vm_id": row.id, "golden_version": "g1"}) in harness.logs
        assert upgrades(harness, row.id)[-1]["state"] == "switching"
    assert hook.flushed == [(running.id, "running")]  # the running one was stopped with its final checkpoints first
    assert not [line for line in harness.logs if line[0] == "vm.golden_switched"]
    assert harness.sql("SELECT * FROM runner.golden_switch_attempt") == []

    # the workgroup's next session start makes a VM of the newest golden as for a new workgroup
    fresh: VmRow = harness.run(lambda manager: hub_start(manager, WG_A))
    assert (fresh.golden_version, fresh.state, fresh.wg_id) == ("g2", "running", WG_A)


def test_a_switch_by_hand_of_a_vm_without_sessions_retires_it_and_the_request_ends(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped: VmRow = stop_vm_of(harness, WG_A)
    harness.add_golden("g2", minute=5)
    hook = Checkpoints(harness)

    async def body(manager: VmManager) -> tuple[list[str], list[str], list[str]]:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        switch.hub_reads_status = True
        await switch.request([stopped.id])
        first = await switch.run_pass()
        again = await switch.run_pass()  # still listed by the hub: nothing left to visit
        await switch.request([])  # the hub lists it no more
        return first, again, await records.switch_requests(manager.env.db)

    assert harness.run(body) == ([stopped.id], [], [])
    assert harness.live() == []
    assert ("vm.golden_retired", {"vm_id": stopped.id, "golden_version": "g1"}) in harness.logs


def test_a_vm_with_paused_sessions_leaves_a_stopped_successor_that_their_resume_restarts(harness: Harness) -> None:
    row = outdated_running(harness)
    first = harness.session(row.id, WG_A, "suspended")
    second = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)  # every checkpoint complete

    before, moved, after = switched(harness, hook)

    assert moved == [row.id]
    assert before[0] == 1
    assert after == (0, 0, 0)  # the successor is stopped: no VM runs without a session that needs it
    [successor] = harness.live()
    assert (successor["golden_version"], successor["state"]) == ("g2", "stopped")
    # the switch is recorded: the resume restores the sessions from their checkpoints as moved (`place` `golden`)
    assert harness.sql("SELECT old_vm_id, new_vm_id FROM runner.golden_switch") == [
        {"old_vm_id": row.id, "new_vm_id": successor["id"]}
    ]
    assert [event.get("replaced_by") for event in deleted(harness, row.id)] == [successor["id"]]
    assert upgrades(harness, row.id)[-1]["sessions"] == sorted([first, second])
    states = harness.sql("SELECT vm_id, state FROM runner.session")
    assert states == [{"vm_id": row.id, "state": "suspended"}] * 2  # untouched: their next prompt resumes them

    # the hub names the successor for the next prompt (`replaced_by` of the deletion): it is restarted for it
    chosen: VmRow = harness.run(lambda manager: hub_start(manager, WG_A, vm=successor["id"]))
    assert (chosen.id, chosen.state) == (successor["id"], "running")


def test_a_recorded_successor_is_reused_and_left_stopped_until_a_start_names_it(harness: Harness) -> None:
    """A switch whose delete failed recorded its successor and left it stopped; the next attempt takes it instead of
    making another VM, and the hub's next start on it restarts it."""
    row = outdated_running(harness)
    harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.fail["delete"] = (1, "", "delete failed\n")  # once
    assert switched(harness, hook)[1] == []
    [successor_id] = [item["id"] for item in harness.live() if item["id"] != row.id]
    assert {item["id"]: item["state"] for item in harness.live()} == {row.id: "stopped", successor_id: "stopped"}

    async def start(manager: VmManager) -> VmRow:
        manager.retire = hook.retire()
        golden = await records.ready_golden(manager.env.db)
        old = await records.get(manager.env.db, row.id)
        assert golden is not None
        assert old is not None
        again = await manager.replacement(golden, old, replaced_by=False)
        assert (again.id, again.state) == (successor_id, "stopped")
        return await hub_start(manager, WG_A, vm=successor_id)

    new: VmRow = harness.run(start)
    assert (new.id, new.state) == (successor_id, "running")
    assert [item["id"] for item in harness.live()] == [successor_id]


def test_a_recorded_running_successor_with_an_arriving_resume_stays_running(harness: Harness) -> None:
    """A resume placed on the recorded successor keeps its row on the old VM until its guest took it (`VmEnv.arriving`):
    the next attempt of the switch reuses the successor and does not stop it under that resume (Review 2)."""
    row = outdated_running(harness)
    session = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.fail["delete"] = (1, "", "delete failed\n")  # once: the first attempt leaves both VMs

    async def body(manager: VmManager) -> tuple[list[str], list[str], str]:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        first = await switch.run_pass()
        recorded = await records.switched_to(manager.env.db, row.id)
        assert recorded is not None
        successor = await records.get(manager.env.db, recorded)
        assert successor is not None
        assert successor.state == "stopped"
        # the session's resume restarted the successor and is on its way there until its guest takes it
        await manager._restart(successor)
        manager.env.arriving.setdefault(successor.id, set()).add(session)
        await switch.request([row.id])  # skips the backoff of the failed attempt
        return first, await switch.run_pass(), successor.id

    first, second, successor = harness.run(body)
    assert (first, second) == ([], [row.id])
    assert [(item["id"], item["state"]) for item in harness.live()] == [(successor, "running")]


def test_an_outdated_vm_with_an_arriving_resume_is_neither_stopped_nor_retired(harness: Harness) -> None:
    """A resume placed on an outdated VM whose guest has not taken it yet names no session of the VM in the store; it
    holds the VM as `session_active` (`judge`), so the pass neither stops nor retires it (Review 2)."""
    row = outdated_running(harness)
    elsewhere = str(uuid.uuid4())  # a session whose row still names the VM it left
    hook = Checkpoints(harness)

    async def body(manager: VmManager) -> list[str]:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        manager.env.arriving.setdefault(row.id, set()).add(elsewhere)
        return await manager.golden_switch.run_pass()

    assert harness.run(body) == []
    assert [(item["id"], item["state"]) for item in harness.live()] == [(row.id, "running")]
    assert hook.flushed == []  # not stopped for the switch
    assert not [line for line in harness.logs if line[0] == "vm.golden_retired"]
    status = upgrades(harness, row.id)[-1]
    assert (status["state"], [(hold["reason"], hold.get("session_id")) for hold in status["holds"]]) == (
        "waiting",
        [("session_active", elsewhere)],
    )
