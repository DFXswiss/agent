"""U-RUN-vm choice (KOR-41, ADR-075 section 4; 05-runner.md sections 3.3-3.4): several VMs per workgroup, the
deterministic order of `ensure_vm` (preference, room, stopped VM, new VM), the booking of the session under the
workgroup lock, the deletion of every VM of a workgroup and the capacity report.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database. Tests that
only choose among running VMs insert the rows directly and skip the startup reconciliation.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, cast

import pytest

from agent_runner.admission import CpuSample
from agent_runner.errors import RunnerError
from agent_runner.vm import records
from agent_runner.vm.capacity import Usage
from agent_runner.vm.hostload import CpuTicks, HostLoad
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import VmSettings
from agent_runner.vm.room import Room

from .guests import GOLDEN, NOW, ORG, SETTINGS, WG_A, WG_B, Harness


def settings(**changes: Any) -> VmSettings:
    return VmSettings(**{**SETTINGS.__dict__, **changes})


def new_session(harness: Harness, wg: str = WG_A) -> str:
    """A session in `vm_assigning` without a VM yet (the start's row before step 1)."""
    session_id = str(uuid.uuid4())
    harness.sql(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, created_at)"
        " VALUES (%s, %s, %s, %s, 'vm_assigning', %s)",
        (session_id, str(uuid.uuid4()), ORG, wg, NOW),
    )
    return session_id


def vm_of(harness: Harness, session_id: str) -> str | None:
    found = harness.sql("SELECT vm_id FROM runner.session WHERE id = %s", (session_id,))[0]["vm_id"]
    return None if found is None else str(found)


def end(harness: Harness, session_id: str) -> None:
    harness.sql("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (session_id,))


async def add_row(manager: VmManager, vm_id: str, *, state: str = "running", wg: str = WG_A) -> None:
    """A VM row without an instance (only for choices among rows that need no Lima call)."""
    await records.insert(
        manager.env.db,
        vm_id=vm_id,
        lima_name=f"row-{vm_id}",
        golden_version=GOLDEN,
        state=state,
        token_sha256="0" * 64,
        cpus=4,
        memory_mib=8192,
        created_at=NOW,
        org_id=ORG,
        wg_id=wg,
    )


def rows_only(body: Any) -> Any:
    """`body(manager)` without the startup reconciliation (it would delete rows without an instance)."""

    async def run(manager: VmManager) -> Any:
        manager._reconciled.set()
        return await body(manager)

    return run


def judged(fits: bool) -> Room:
    """A measured room: 1 GiB free of what one more session needs, at a load of 50 % or 95 % per vCPU."""
    return Room(fits, 4096, 512, 0.5 if fits else 0.95)


def measured(manager: VmManager, full: set[str], unmeasured: frozenset[str] = frozenset()) -> None:
    """The VMs' measured room (`vm.room`, ADR-075 addendum 2): no room on the VMs of `full`, no measurement on those
    of `unmeasured`."""

    async def session_room(row: Any) -> Room:
        return Room(False) if row.id in unmeasured else judged(row.id not in full)

    manager.env.session_room = session_room


def holds_one(harness: Harness, manager: VmManager) -> None:
    """The measured room of a VM that takes exactly one session (a session booked on it uses it up)."""

    async def session_room(row: Any) -> Room:
        booked = harness.sql("SELECT count(*) AS n FROM runner.session WHERE vm_id = %s", (row.id,))
        return judged(int(booked[0]["n"]) == 0)

    manager.env.session_room = session_room


def test_a_full_vm_gets_a_second_vm_and_the_choice_is_deterministic(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    sessions = [new_session(harness) for _ in range(5)]
    full: set[str] = set()

    async def body(manager: VmManager) -> Any:
        measured(manager, full)
        first = await manager.ensure_vm(ORG, WG_A, session_id=sessions[0])
        second = await manager.ensure_vm(ORG, WG_A, session_id=sessions[1])
        full.add(first.id)  # its measured resources take no further session
        third = await manager.ensure_vm(ORG, WG_A, session_id=sessions[2])
        return first, second, third

    first, second, third = harness.run(body)
    assert first.id == second.id != third.id
    assert [vm_of(harness, sid) for sid in sessions[:3]] == [first.id, first.id, third.id]
    assert [argv[0] for argv, _ in harness.fake.calls].count("clone") == 2
    # room on both VMs: the smallest VM ID
    full.clear()

    async def again(manager: VmManager, session: str) -> Any:
        measured(manager, full)
        return await manager.ensure_vm(ORG, WG_A, session_id=session)

    fourth = harness.run(lambda manager: again(manager, sessions[3]))
    assert fourth.id == min(first.id, third.id)
    full.add(min(first.id, third.id))
    fifth = harness.run(lambda manager: again(manager, sessions[4]))
    assert fifth.id == max(first.id, third.id)
    deleted = harness.run(lambda manager: manager.delete_workgroup(WG_A))
    assert sorted(row.id for row in deleted) == sorted([first.id, third.id])
    assert harness.live() == []


def test_two_concurrent_starts_never_share_the_last_place(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    one, two = new_session(harness), new_session(harness)

    async def body(manager: VmManager) -> Any:
        holds_one(harness, manager)
        return await asyncio.gather(
            manager.ensure_vm(ORG, WG_A, session_id=one), manager.ensure_vm(ORG, WG_A, session_id=two)
        )

    first, second = harness.run(body)
    assert first.id != second.id
    assert {vm_of(harness, one), vm_of(harness, two)} == {first.id, second.id}


def test_the_smallest_id_with_measured_room_first_and_no_number_of_sessions(harness: Harness) -> None:
    full: set[str] = set()

    async def body(manager: VmManager) -> Any:
        measured(manager, full)
        await add_row(manager, "vm-00000002")
        await add_row(manager, "vm-00000001")
        for _ in range(11):  # e.g. eleven tasks on one VM: no number refuses the twelfth
            harness.session("vm-00000001", WG_A, "working")
        first = await manager.ensure_vm(ORG, WG_A)
        full.add("vm-00000001")
        second = await manager.ensure_vm(ORG, WG_A)
        return first.id, second.id

    assert harness.run(rows_only(body), reconcile=False) == ("vm-00000001", "vm-00000002")


def test_without_room_the_existing_order_goes_on(harness: Harness) -> None:
    """No fixed number of sessions per VM: a running VM whose measured resources take no more session is passed over;
    then the existing order of 05 section 3.3 applies (here: no stopped VM and no ready golden for a new VM)."""
    full = {"vm-00000001", "vm-00000002"}

    async def body(manager: VmManager) -> Any:
        measured(manager, full)
        await add_row(manager, "vm-00000001")
        await add_row(manager, "vm-00000002")
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, caught.value.name

    assert harness.run(rows_only(body), reconcile=False) == ("capacity_exhausted", "golden")


def test_preferences_come_first_and_only_vms_of_the_workgroup_count(harness: Harness) -> None:
    full = {"vm-00000001"}

    async def body(manager: VmManager) -> Any:
        measured(manager, full)
        await add_row(manager, "vm-00000001")
        await add_row(manager, "vm-00000002")
        await add_row(manager, "vm-00000003", wg=WG_B)
        await add_row(manager, "vm-00000004", state="assigning")
        harness.session("vm-00000001", WG_A, "working")
        booked = new_session(harness)
        # a caller that names no bond is a new session: it leaves a full preferred VM like one (ADR-364 addendum 1),
        # even with a session working there, and is booked on the VM with room
        chosen = await manager.ensure_vm(ORG, WG_A, session_id=booked, prefer=["vm-00000001"])
        # a VM of another workgroup, an unknown VM and one that is not running or stopped are skipped
        skipped = await manager.ensure_vm(ORG, WG_A, prefer=["vm-00000003", "vm-0000dead", "vm-00000004"])
        return chosen.id, vm_of(harness, booked), skipped.id

    assert harness.run(rows_only(body), reconcile=False) == ("vm-00000002", "vm-00000002", "vm-00000002")
    skips = [fields["vm_id"] for name, fields in harness.logs if name == "vm.preference_skipped"]
    assert skips == ["vm-00000003", "vm-0000dead", "vm-00000004"]
    first = next(fields for name, fields in harness.logs if name == "vm.placement")
    assert (first["reason"], first["from"], first["via"], first.get("stay")) == ("moved", "vm-00000001", "room", None)


def test_a_preferred_stopped_vm_is_restarted_even_with_an_older_golden(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def stopped(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    newer = "g2"
    harness.add_golden(newer, minute=5)
    kept = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[old.id]))
    assert (kept.id, kept.state, kept.golden_version) == (old.id, "running", GOLDEN)
    harness.run(lambda manager: manager.stop_vm(old.id))
    # without the preference the older golden is replaced
    replaced = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    assert replaced.id != old.id
    assert replaced.golden_version == newer
    assert [row["id"] for row in harness.live()] == [replaced.id]


def test_the_capacity_report(harness: Harness) -> None:
    async def body(manager: VmManager) -> Any:
        await add_row(manager, "vm-00000001")
        await add_row(manager, "vm-00000002", state="stopped")
        harness.session("vm-00000001", WG_A, "working")
        harness.session("vm-00000001", WG_A, "suspended")

        async def work_vms() -> Usage:
            return Usage(vms=1, memory_mib=4096)

        manager.env.other_usage = work_vms
        manager.env.cpus = lambda: 8
        without_disk = await manager.report()
        manager.env.disk_free_mib = lambda: 51200
        return without_disk, await manager.report()

    without_disk, report = harness.run(rows_only(body), reconcile=False)
    assert without_disk == {
        "vm_memory_budget_mib": 4 * 8400,
        "vm_memory_used_mib": 8400 + 4096 + 208,
        "vm_slots_total": 4,  # the memory budget alone (no fixed number of VMs)
        "vm_slots_free": 2,
        "pool_ready": 0,
        "vm_pool_cpus": 4,  # the cores of the pool VMs (#1855: a session VM of these cores takes one without new disk)
        "cpus": 8,
        "memory_total_mib": 32768 + 4 * 8400,
        "vms_running": 1,
        "sessions_active": 1,
        "work_vms_running": 1,
        # the input of the capacity warning (DEVICE-CPU): the room as far as the memory goes
        "memory_free_mib": 4 * 8400 - 8400 - 4096 - 208,
        # its inputs on their own (CAPACITY-STATE): measured free (the promise without a measurement), the promise of
        # the VM and the work VM with their host shares, its bound, and no queue
        "memory_measured_free_mib": 4 * 8400 - 8400 - 4096 - 208,
        "memory_promised_mib": 8400 + 4096 + 208,
        "memory_promise_max_mib": 2 * 4 * 8400,
        "memory_queued_mib": 0,
        "vms_queued": 0,
        # no load measurement in this harness (`VmEnv.host_load` measures nothing by default), and neither the load
        # average nor the admission's bound: `cpu_load_pct` and `cpu_load_max_pct` left the heartbeat (ADR-819)
    }
    assert report == {**without_disk, "disk_free_mib": 51200}


def test_a_busy_cpu_is_measured_and_reported_and_takes_no_slot(harness: Harness) -> None:
    """ADR-819 sections 2 and 8 (the finding of 2026-12-02 was a load of 60 on 36 cores): the runner reports the CPU
    and RAM use it measured and compares neither with a bound. With the load average over the bound of the work VM
    queue and no core idle, the free slots still say only what the RAM holds, and the heartbeat carries neither the
    load average nor that bound."""
    harness.add_golden()
    asked: list[tuple[int, int | None]] = []

    async def body(manager: VmManager) -> Any:
        async def load() -> float:
            return 60 / 36

        async def sample() -> CpuSample:
            return CpuSample(0.0, 36, "top")

        def measure(physical_mib: int, used_mib: int | None) -> dict[str, int]:
            asked.append((physical_mib, used_mib))
            return {"cpu_use_pct": 100, "memory_use_pct": 37}

        manager.env.admission.cpu_load = load
        manager.env.admission.cpu_load_max = 34 / 36
        manager.env.admission.cpu_sample = sample
        manager.env.admission.sample = None
        calm = await manager.report()
        manager.env.host_load = measure
        manager.env.measured_now_mib = lambda: 4096
        return calm, await manager.report(), manager.env.physical_mib()

    calm, report, physical = harness.run(rows_only(body), reconcile=False)
    assert (report["cpu_use_pct"], report["memory_use_pct"]) == (100, 37)
    # the measurement is taken from the installed RAM and the reading of this heartbeat's own memory probe
    assert asked == [(physical, 4096)]
    assert report["vm_slots_free"] == report["vm_slots_total"] > 0
    assert report["memory_free_mib"] == report["vm_memory_budget_mib"] > 0
    assert not {"cpu_load_pct", "cpu_load_max_pct"} & set(report)
    # a heartbeat without a measurement carries neither figure (both or neither)
    assert not {"cpu_use_pct", "memory_use_pct"} & set(calm)
    assert {key: value for key, value in report.items() if key not in ("cpu_use_pct", "memory_use_pct")} == calm


def test_an_early_heartbeat_reads_no_counters_and_the_regular_one_covers_its_whole_period(harness: Harness) -> None:
    """ADR-819 section 2: the device measures with its regular heartbeat, every 15 s. The report of an early heartbeat
    (`measure` False) carries no measurement and does not read the CPU counters, so the next regular one still takes
    the difference to the previous regular reading - the whole 15 s, not the fraction since the early heartbeat."""
    harness.add_golden()
    readings = [CpuTicks(idle=1000, total=2000), CpuTicks(idle=1600, total=3500)]
    read: list[CpuTicks] = []

    def cpu() -> CpuTicks:
        read.append(readings[len(read)])
        return read[-1]

    async def body(manager: VmManager) -> Any:
        manager.env.host_load = HostLoad(cpu=cpu, memory=lambda: 37, platform="linux").measure
        first = await manager.report()  # the first regular heartbeat: a reading, no figure yet
        early = await manager.report(measure=False)
        return first, early, len(read), await manager.report()

    first, early, read_before, regular = harness.run(rows_only(body), reconcile=False)
    keys = {"cpu_use_pct", "memory_use_pct"}
    assert not keys & set(first)
    assert (early, read_before) == (first, 1)
    # 1500 ticks since the previous regular reading, 600 of them idle: 60 % busy
    assert {key: regular[key] for key in keys} == {"cpu_use_pct": 60, "memory_use_pct": 37}
    assert {key: value for key, value in regular.items() if key not in keys} == first
    assert len(read) == 2


def test_a_device_with_waiting_work_vms_reports_their_ram_beside_the_free_ram(harness: Harness) -> None:
    """Owner, 2026-12-03 (a full device makes the start go elsewhere) and 2026-12-04 (the M6 showed "Kapazität knapp:
    Arbeitsspeicher" with 12 GB free and a free VM slot): the work VMs waiting in this device's queue will take their
    RAM, so the heartbeat reports them on their own (`memory_queued_mib`, `vms_queued`) for the hub's order of the
    devices and its reason `queued`; `memory_free_mib` stays the room `vm_slots_free` is derived from, so the two never
    contradict each other. The hold of a refused session is not counted (its next attempt is placed by the hub)."""
    harness.add_golden()
    keys = ("memory_free_mib", "vm_slots_free", "memory_queued_mib", "vms_queued")

    async def body(manager: VmManager) -> list[tuple[int, ...]]:
        admission = manager.env.admission

        async def report() -> tuple[int, ...]:
            found = await manager.report()
            return tuple(int(cast(int, found[key])) for key in keys)

        found = [await report()]
        await admission.refused("session", 8192)
        found.append(await report())
        async with admission.waits("work", 2 * 8400):
            found.append(await report())
            async with admission.waits("work", 1_000_000):
                found.append(await report())
        return found

    free, with_hold, queued, overfull = harness.run(rows_only(body), reconcile=False)
    assert free[0] > 2 * 8400
    assert free[1] == free[0] // 8400 > 0
    assert free[2:] == (0, 0)
    assert with_hold == free
    assert queued == (*free[:2], 2 * 8400, 1)
    assert overfull == (*free[:2], 2 * 8400 + 1_000_000, 2)


def test_a_device_without_a_ready_golden_reports_no_room(harness: Harness) -> None:
    """KOR-67: a device that still builds its first golden (no VM either) offers no slot, so the hub places nothing on
    it and the task waits or runs elsewhere; once the golden is ready its slots count again."""

    async def body(manager: VmManager) -> Any:
        return await manager.report()

    before = harness.run(rows_only(body), reconcile=False)
    assert (before["vm_slots_free"], before["pool_ready"], before["vm_slots_total"]) == (0, 0, 4)
    harness.add_golden()
    assert harness.run(rows_only(body), reconcile=False)["vm_slots_free"] == 4
