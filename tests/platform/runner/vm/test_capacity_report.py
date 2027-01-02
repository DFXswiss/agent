"""U-RUN-vm the capacity report of the heartbeat (KOR-41, ADR-075 section 4; 05-runner.md section 3.4): what the device
measures and reports, in no form a number of VM places.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database. Tests that
only read rows insert them directly and skip the startup reconciliation.
"""

from __future__ import annotations

from typing import Any, cast

from agent_runner.admission import CpuSample
from agent_runner.vm import records
from agent_runner.vm.capacity import Usage
from agent_runner.vm.hostload import CpuTicks, HostLoad
from agent_runner.vm.lifecycle import VmManager

from .guests import GOLDEN, NOW, ORG, WG_A, Harness


async def add_row(manager: VmManager, vm_id: str, *, state: str = "running", wg: str = WG_A) -> None:
    """A VM row without an instance (for tests that need no Lima call)."""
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
    # no number of VM places, in no form (contracts/changes/VM-SLOTS.md)
    assert not {"vm_slots_total", "vm_slots_free", "sessions_per_vm", "vms_max"} & set(report)


def test_a_busy_cpu_is_measured_and_reported_and_takes_no_room(harness: Harness) -> None:
    """ADR-819 sections 2 and 8 (the finding of 2026-12-02 was a load of 60 on 36 cores): the runner reports the CPU
    and RAM use it measured and compares neither with a bound. With the load average over the bound of the work VM
    queue and no core idle, the free RAM still says only what the RAM holds, and the heartbeat carries neither the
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
    Arbeitsspeicher" with 12 GB free): the work VMs waiting in this device's queue will take their RAM, so the
    heartbeat reports them on their own (`memory_queued_mib`, `vms_queued`) for the hub's order of the devices and its
    reason `queued`; `memory_free_mib` stays the free room itself. The hold of a refused session is not counted (its
    next attempt is placed by the hub)."""
    harness.add_golden()
    keys = ("memory_free_mib", "memory_queued_mib", "vms_queued")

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
    assert free[1:] == (0, 0)
    assert with_hold == free
    assert queued == (free[0], 2 * 8400, 1)
    assert overfull == (free[0], 2 * 8400 + 1_000_000, 2)


def test_a_device_without_a_ready_golden_reports_no_room(harness: Harness) -> None:
    """KOR-67: a device that still builds its first golden (no VM either) reports no free RAM, so the hub places
    nothing on it and the task waits or runs elsewhere; once the golden is ready its RAM counts again."""

    async def body(manager: VmManager) -> Any:
        return await manager.report()

    before = harness.run(rows_only(body), reconcile=False)
    assert (before["memory_free_mib"], before["pool_ready"], before["vm_memory_budget_mib"]) == (0, 0, 4 * 8400)
    harness.add_golden()
    assert harness.run(rows_only(body), reconcile=False)["memory_free_mib"] == 4 * 8400
