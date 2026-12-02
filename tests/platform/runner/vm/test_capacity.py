"""U-RUN-vm capacity: the room by the real host (ADR-364), heartbeat object, low-capacity flag and LRU choice
(05-runner.md section 3.4)."""

from __future__ import annotations

import asyncio
import subprocess
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from agent_runner.vm import capacity, pool
from agent_runner.vm.capacity import Candidate, compute, lru_victim

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
HOST = capacity.VM_HOST_MIB
VM = capacity.vm_footprint_mib(8192)
"""A VM of 8 GiB costs the host its memory plus its host share (ADR-075 addendum 4)."""


def test_budget_and_slot_formula() -> None:
    # 512 GiB host, 32 GiB reserve, 8 GiB per VM plus its host share: floor(491520 / 8400) slots.
    result = compute(physical_mib=512 * 1024, reserve_mib=32768, vm_memory_mib=8192, vms=[])
    assert (result.budget_mib, result.slots_total, result.slots_free, result.used_mib) == (491520, 58, 58, 0)
    # The slot count is rounded down.
    assert compute(physical_mib=32768 + 3 * VM + VM - 1, reserve_mib=32768, vm_memory_mib=8192, vms=[]).slots_total == 3


def test_slot_states_and_stopped_vms() -> None:
    vms = [("pool", 8192), ("assigning", 8192), ("running", 4096), ("stopping", 8192), ("stopped", 8192)]
    result = compute(physical_mib=32768 + 10 * VM, reserve_mib=32768, vm_memory_mib=8192, vms=vms)
    assert result.slots_total == 10
    # Stopped VMs give their RAM back (Spike A): four VMs occupy slots, each with its host share.
    assert result.slots_free == 6
    assert result.used_mib == 8192 * 3 + 4096 + 4 * HOST
    assert result.pool_ready == 1
    assert result.heartbeat() == {
        "vm_memory_budget_mib": 10 * VM,
        "vm_memory_used_mib": 28672 + 4 * HOST,
        "vm_slots_total": 10,
        "vm_slots_free": 6,
        "pool_ready": 1,
    }


def test_in_flight_clones_count_and_free_never_negative() -> None:
    result = compute(
        physical_mib=32768 + 2 * VM, reserve_mib=32768, vm_memory_mib=8192, vms=[("running", 8192)], in_flight=3
    )
    assert result.slots_free == 0
    assert result.used_mib == 4 * VM
    tiny = compute(physical_mib=1024, reserve_mib=32768, vm_memory_mib=8192, vms=[])
    assert (tiny.budget_mib, tiny.slots_total, tiny.slots_free) == (0, 0, 0)


def test_capacity_low_is_true_only_when_the_host_is_really_short() -> None:
    """ADR-364: the warning follows the really free memory (under 10 % of the RAM above the reserve) and the free vCPUs
    (under 10 % of the vCPU budget, addendum 1), not a share of VM slots."""

    def low(room: int, budget: int = 100_000, *, cpu: capacity.CpuBook | None = None) -> bool:
        return capacity.Capacity(
            budget_mib=budget, used_mib=0, slots_total=0, slots_free=0, pool_ready=0, room_mib=room, cpu=cpu
        ).capacity_low

    assert low(10_000) is False
    assert low(9_999) is True
    assert low(0, 0) is True  # a device without memory for VMs
    assert low(50_000, cpu=capacity.CpuBook(34, 31)) is True  # 3 of 34 vCPUs free: under a tenth
    assert low(50_000, cpu=capacity.CpuBook(34, 30)) is False  # 4 of 34 free
    # vCPUs idle work VMs would give back are still reserved: the hub sees the same two counters and the same rule
    assert low(50_000, cpu=capacity.CpuBook(34, 31, yielding=4)) is True
    assert low(50_000, cpu=capacity.CpuBook(0, 0)) is True  # a device without cores for VMs


PRODUCTION_MIB = 512 * 1024
"""The host of the finding (2026-12-01): 512 GiB, 36 CPUs; 134 GiB (26 %) really in use."""
WORK_MIB = 12 * 8192 + 16384 + 7 * 32768
"""Its 20 running work VMs: 12 standard, 1 large, 7 xlarge."""


def test_slots_all_taken_at_26_percent_real_use_still_admit_a_vm() -> None:
    """HOT-50: the old count gave 61 slots for 512 GiB; 19 workgroup VMs and the 20 work VMs (42 slots) took them
    all and other organizations were refused at 26 % real use. Measured, the host admits; without a measurement the
    promise counts (never more room than before)."""
    vms = [("running", 8192)] * 19
    work = capacity.Usage(vms=20, memory_mib=WORK_MIB)
    found = compute(
        physical_mib=PRODUCTION_MIB, reserve_mib=None, vm_memory_mib=8192, vms=vms, other=work, measured_used_mib=137216
    )
    assert found.fits(VM)
    assert found.fits(VM, now=True)
    assert found.fits(capacity.vm_footprint_mib(32768))  # an xlarge VM as well
    assert found.room_mib == PRODUCTION_MIB - 137216 - 4096
    assert found.used_mib == 137216
    assert found.promised_mib == 19 * VM + WORK_MIB + 20 * HOST
    assert found.slots_free == found.room_mib // VM > 0
    assert found.capacity_low is False
    unmeasured = compute(physical_mib=PRODUCTION_MIB, reserve_mib=None, vm_memory_mib=8192, vms=vms, other=work)
    assert unmeasured.room_mib == found.budget_mib - found.promised_mib


def test_the_promise_is_bounded_and_the_real_floor_holds() -> None:
    """ADR-364: the promised memory may exceed the RAM above the reserve up to `MEMORY_OVERCOMMIT` times; and what is
    really free beyond the reserve must cover the new VM. Either one refuses; the balance says by how much."""
    host = 4096 + 10 * VM
    promised = [("running", 8192)] * (10 * capacity.MEMORY_OVERCOMMIT)
    over = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=promised, measured_used_mib=0)
    assert (over.room_mib, over.balance_mib, over.fits(VM)) == (0, 0, False)
    one_less = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=promised[1:], measured_used_mib=0)
    assert one_less.fits(VM)
    assert one_less.room_mib == VM
    full = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=10 * VM + 1)
    assert (full.room_mib, full.balance_mib, full.fits(1), full.capacity_low) == (0, -1, False, True)
    # VMs being cloned are not measured yet: their promise is taken off the real room
    cloning = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], in_flight=2, measured_used_mib=0)
    assert cloning.room_mib == 8 * VM
    # what idle work VMs give back counts for a workgroup VM, not for a speculative start
    idle = capacity.Usage(vms=2, memory_mib=2 * 8192, yielding_vms=2, yielding_mib=2 * 8192)
    tight = compute(
        physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=idle, measured_used_mib=10 * VM
    )
    assert (tight.room_now_mib, tight.room_mib, tight.slots_free, tight.slots_free_now) == (0, 2 * VM, 2, 0)
    # every vCPU reserved (ADR-364 addendum 1): no VM of the default size fits, the memory room stays what it is
    busy = compute(
        physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[("running", 8192, 34)], cores=36, vm_cpus=4
    )
    assert (busy.room_mib, busy.slots_free, busy.balance_mib, busy.capacity_low) == (9 * VM, 0, 9 * VM, True)
    assert (busy.fits(VM), busy.fits(VM, cpus=1), busy.cpu_short) == (True, False, True)
    # the heartbeat still says how much memory is free: the warning names the CPU, not the memory (DEVICE-CPU)
    assert busy.memory_free_mib == 9 * VM
    assert (tight.memory_free_mib, full.memory_free_mib, one_less.memory_free_mib) == (2 * VM, 0, VM)
    # idle work VMs that really use nothing yet still give back what they were promised: the room may pass the RAM
    # above the reserve, the free memory the heartbeat reports does not
    empty = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=idle, measured_used_mib=0)
    assert (empty.room_mib, empty.memory_free_mib, empty.budget_mib) == (12 * VM, 10 * VM, 10 * VM)


def test_the_default_vm_size_does_not_cut_what_the_host_runs() -> None:
    """HOT-50, point 4: raising `VM_MEMORY_MIB` from 8 to 32 GiB cut 59 slots to 15, all taken at 21 % real use.
    The default size only converts the room into VMs of that size for the heartbeat; the room itself, and whether a
    VM of any size fits, stay the same (`VM_CPUS` is no input of the capacity at all)."""
    vms = [("running", 8192)] * 30
    small, large = (
        compute(
            physical_mib=PRODUCTION_MIB, reserve_mib=None, vm_memory_mib=size, vms=vms, measured_used_mib=110 * 1024
        )
        for size in (8192, 32768)
    )
    assert small.room_mib == large.room_mib > 0
    assert small.fits(VM)
    assert large.fits(VM)
    assert large.fits(capacity.vm_footprint_mib(32768))
    assert large.slots_free == large.room_mib // capacity.vm_footprint_mib(32768) > 0


def test_the_host_memory_is_read_from_vm_stat() -> None:
    """The same reading as the device sample: active + wired + compressor pages; None when unreadable."""
    text = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                               100.\n"
        "Pages active:                            1024.\n"
        "Pages wired down:                         512.\n"
        "Pages occupied by compressor:             512.\n"
    )
    assert capacity.parse_vm_stat_mib(text) == 2048 * 16384 // capacity.MIB == 32
    assert capacity.parse_vm_stat_mib("garbage") is None

    def answer(code: int, out: str) -> Any:
        def run(argv: list[str], **_kwargs: Any) -> SimpleNamespace:
            assert argv == [capacity.VM_STAT]
            return SimpleNamespace(returncode=code, stdout=out)

        return run

    def raising(error: BaseException) -> Any:
        def run(_argv: list[str], **_kwargs: Any) -> SimpleNamespace:
            raise error

        return run

    assert capacity.measured_used_mib(answer(0, text)) == 32
    capacity.HELD.mib = None  # no earlier reading stands in (`test_a_failed_probe_holds_the_last_reading_for_a_while`)
    assert capacity.measured_used_mib(answer(1, text)) is None
    assert capacity.measured_used_mib(raising(FileNotFoundError("vm_stat"))) is None
    assert capacity.measured_used_mib(raising(subprocess.TimeoutExpired("vm_stat", 2.0))) is None
    assert capacity.measured_used_mib() is None  # the runner's tests read no host (`conftest`)


def test_a_failed_probe_holds_the_last_reading_for_a_while() -> None:
    """A single `vm_stat` that fails (a timeout on a busy host) keeps the last reading for `VM_STAT_HOLD_S`; after that
    the promise counts again (ADR-364 section 3)."""
    text = "Mach Virtual Memory Statistics: (page size of 1048576 bytes)\nPages active: 10.\nPages wired down: 5.\n"
    text += "Pages occupied by compressor: 1.\n"

    def good(_argv: list[str], **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=text)

    def failing(_argv: list[str], **_kwargs: Any) -> SimpleNamespace:
        raise subprocess.TimeoutExpired("vm_stat", 2.0)

    assert capacity.measured_used_mib(failing, lambda: 0.0) is None  # nothing read yet
    assert capacity.measured_used_mib(good, lambda: 1000.0) == 16
    assert capacity.measured_used_mib(failing, lambda: 1000.0 + capacity.VM_STAT_HOLD_S) == 16
    assert capacity.measured_used_mib(failing, lambda: 1001.0 + capacity.VM_STAT_HOLD_S) is None


def test_an_implausible_reading_never_refuses_every_vm() -> None:
    """A reading below 0 or above the RAM is a broken probe: the promise counts as without a measurement, so the
    admission goes on with the old room instead of refusing everything (ADR-364 section 3)."""
    host = 4096 + 10 * VM
    vms = [("running", 8192)] * 3
    unmeasured = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=vms)
    for reading in (-1, host + 1, 10 * host):
        broken = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=vms, measured_used_mib=reading)
        assert broken == unmeasured
        assert broken.room_mib == 7 * VM
        assert broken.fits(VM)
    assert capacity.plausible_used_mib(host, host) == host  # a host that uses all of its RAM is full, not broken
    assert capacity.plausible_used_mib(1, 0) is None
    assert capacity.plausible_used_mib(None, host) is None


def test_a_really_full_host_refuses_and_says_so() -> None:
    """A plausible reading that leaves less than a VM above the reserve: nothing fits and the warning is up."""
    host = 4096 + 10 * VM
    full = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=host - 4096)
    assert (full.room_mib, full.slots_free, full.fits(VM), full.capacity_low) == (0, 0, False, True)


def test_physical_memory_from_sysconf() -> None:
    values = {"SC_PHYS_PAGES": 131072, "SC_PAGE_SIZE": 16384}
    assert capacity.physical_memory_mib(values.__getitem__) == 2048
    assert capacity.physical_memory_mib() > 0


def candidate(vm_id: str, wg: str, minutes_ago: int, active: int = 0, suspended_ago: int | None = None) -> Candidate:
    return Candidate(
        vm_id=vm_id,
        wg_id=wg,
        last_used=NOW - timedelta(minutes=minutes_ago),
        active_sessions=active,
        newest_suspended=None if suspended_ago is None else NOW - timedelta(minutes=suspended_ago),
    )


def test_lru_victim_rules() -> None:
    items = [
        candidate("vm-00000001", "wg-a", 50),  # the requesting workgroup itself
        candidate("vm-00000002", "wg-b", 40, active=1),  # busy
        candidate("vm-00000003", "wg-c", 30, suspended_ago=10),  # suspended session younger than the idle time
        candidate("vm-00000004", "wg-d", 5, suspended_ago=31),  # suspended long ago
        candidate("vm-00000005", "wg-e", 20),
    ]
    chosen = lru_victim(items, exclude_wg="wg-a", now=NOW, idle_seconds=1800)
    assert chosen is not None
    assert chosen.vm_id == "vm-00000005"
    assert lru_victim(items[:3], exclude_wg="wg-a", now=NOW, idle_seconds=1800) is None
    # Ties are broken by the VM ID.
    tied = [candidate("vm-0000000b", "wg-x", 9), candidate("vm-0000000a", "wg-y", 9)]
    assert lru_victim(tied, exclude_wg=None, now=NOW, idle_seconds=1800) == tied[1]


def test_the_budget_alone_gives_the_slots_and_other_areas_hold_slots_and_memory() -> None:
    """ADR-075 addendum 2: no fixed number of VMs, the memory budget alone; the VMs of other areas count against it."""
    host = 32768 + 10 * VM
    found = compute(physical_mib=host, reserve_mib=32768, vm_memory_mib=8192, vms=[("running", 8192)])
    assert (found.slots_total, found.slots_free) == (10, 9)
    # two work VMs of 4 GiB: two slots by count, two by memory with their host shares -> two slots
    other = capacity.Usage(vms=2, memory_mib=8192)
    shared = compute(physical_mib=host, reserve_mib=32768, vm_memory_mib=8192, vms=[], other=other)
    assert (shared.slots_free, shared.used_mib, shared.other_vms) == (8, 8192 + 2 * HOST, 2)
    # one large work VM of 20 GiB: three slots by memory
    large = compute(physical_mib=host, reserve_mib=32768, vm_memory_mib=8192, vms=[], other=capacity.Usage(1, 20480))
    assert large.slots_free == 7
    assert capacity.Usage(1, 2) + capacity.Usage(3, 4) == capacity.Usage(4, 6)
    assert capacity.Usage() == capacity.NO_USAGE


def test_yielding_usage_takes_no_slot_of_a_workgroup_vm() -> None:
    """ADR-059 addendum 4: work VMs that give way on demand leave `slots_free` alone; `slots_free_now` counts them."""
    host = 32768 + 4 * VM
    work = capacity.Usage(vms=3, memory_mib=3 * 8192, yielding_vms=2, yielding_mib=2 * 8192)  # one run VM is firm
    found = compute(physical_mib=host, reserve_mib=32768, vm_memory_mib=8192, vms=[("running", 8192)], other=work)
    assert (found.slots_free, found.slots_yielding, found.slots_free_now) == (2, 2, 0)
    assert (found.used_mib, found.other_vms) == (4 * VM, 3)
    full = compute(physical_mib=host, reserve_mib=32768, vm_memory_mib=8192, vms=[("running", 8192)] * 4, other=work)
    assert (full.slots_free, full.slots_free_now) == (0, 0)
    assert capacity.Usage(1, 2, 1, 2) + capacity.Usage(3, 4) == capacity.Usage(4, 6, 1, 2)


def test_cpu_load_per_core() -> None:
    assert capacity.cpu_load_per_core(lambda: (6.0, 1.0, 1.0), lambda: 8) == 0.75
    assert capacity.cpu_load_per_core(lambda: (2.0, 1.0, 1.0), lambda: None) == 2.0
    assert capacity.cpu_load_per_core() >= 0.0


def test_the_cpu_load_is_reported_in_whole_percent_for_the_monitoring_only() -> None:
    """DEVICE-VCPU: the load per core in whole percent (the finding of 2026-12-02: load 60 on 36 cores is 167 %); it is
    no input of the admission any more, so it is rounded plainly."""
    assert capacity.cpu_load_pct(60 / 36) == 167
    assert capacity.cpu_load_pct(0.9445) == 94
    assert capacity.cpu_load_pct(0.0) == 0
    assert capacity.cpu_load_pct(-0.2) == 0  # never below 0 (`count` of the contract)


def test_no_cpu_overcommit_on_the_platform_device() -> None:
    """ADR-364 addendum 1 with the numbers of the 36-core device: the VMs may reserve 34 vCPUs together (2 cores stay
    with the host). Before the rule 152 vCPUs ran there (about 4x overcommit); now a VM is admitted only while its
    vCPUs fit beside every other VM's."""
    assert capacity.HOST_CPU_RESERVE == 2
    assert capacity.vcpu_budget(36) == 34
    assert capacity.vcpu_budget(8) == 6
    assert capacity.vcpu_budget(1) == 0  # never below 0
    assert capacity.vcpu_budget(None) is None
    host = 4096 + 60 * VM
    # 7 workgroup VMs of 4 vCPUs (one in the pool, one stopping) and 2 work VMs of 2 vCPUs: 32 of 34 reserved
    rows: list[tuple[str, int, int]] = [("running", 8192, 4)] * 5 + [("pool", 8192, 4), ("stopping", 8192, 4)]
    rows.append(("stopped", 8192, 4))  # a stopped VM holds no core
    work = capacity.Usage(vms=2, memory_mib=2 * 8192, cpus=4)
    found = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=rows, other=work, cores=36, vm_cpus=4)
    assert found.cpu == capacity.CpuBook(34, 32)
    assert found.cpu.free == 2
    assert found.cpu_room() == 2
    assert (found.cpus_fit(2), found.cpus_fit(3), found.fits(VM, cpus=4)) == (True, False, False)
    assert found.slots_free == 0  # memory for 50 more, but no 4 vCPUs: the hub places elsewhere
    assert found.cpu.heartbeat() == {"vcpus_total": 34, "vcpus_reserved": 32}
    assert found.capacity_low is True  # 2 of 34 free: under a tenth
    # a clone in flight reserves its vCPUs at once
    flying = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], in_flight=2, cores=36, vm_cpus=4)
    assert flying.cpu == capacity.CpuBook(34, 8)
    assert flying.slots_free == 6  # 26 vCPUs: six more of 4
    # work VMs of other kinds in flight (the admission's pending vCPUs)
    pending = compute(
        physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], cores=36, vm_cpus=4, in_flight_cpus=16
    )
    assert pending.cpu == capacity.CpuBook(34, 16)
    # rows without vCPUs reserve none (the memory-only form of the rows)
    assert compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[("running", 8192)], cores=36).cpu == (
        capacity.CpuBook(34, 0)
    )
    # without the cores the CPU is not judged: every count of vCPUs fits
    unknown = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=rows, other=work)
    assert (unknown.cpu, unknown.cpu_room(), unknown.cpus_fit(1000), unknown.cpu_short) == (None, None, True, False)


def test_a_device_above_its_vcpu_budget_admits_nothing_until_it_is_back_under() -> None:
    """Migration (ADR-364 addendum 1): a device that ran 152 vCPUs on 36 cores before the rule keeps them all - nothing
    is ended - and admits no VM until the sum is under the budget again; idle work VMs that give way count for a
    workgroup VM, not for a speculative start."""
    host = 4096 + 60 * VM
    over = compute(
        physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[("running", 8192, 4)] * 38, cores=36, vm_cpus=4
    )
    assert over.cpu == capacity.CpuBook(34, 152)
    assert (over.cpu.free, over.cpu_room(), over.cpus_fit(1), over.slots_free) == (-118, 0, False, 0)
    assert over.cpu.heartbeat() == {"vcpus_total": 34, "vcpus_reserved": 152}
    idle = capacity.Usage(vms=3, memory_mib=3 * 8192, yielding_vms=3, yielding_mib=3 * 8192, cpus=12, yielding_cpus=12)
    back = compute(
        physical_mib=host,
        reserve_mib=None,
        vm_memory_mib=8192,
        vms=[("running", 8192, 4)] * 6,
        other=idle,
        cores=36,
        vm_cpus=4,
    )
    assert back.cpu == capacity.CpuBook(34, 36, 12)
    assert (back.cpu_room(), back.cpu_room(now=True)) == (10, 0)
    assert (back.cpus_fit(4), back.cpus_fit(4, now=True)) == (True, False)
    assert (back.slots_free, back.slots_free_now) == (2, 0)
    assert capacity.cpu_book(None, []) is None
    assert capacity.Usage(cpus=1, yielding_cpus=1) + capacity.Usage(cpus=2) == capacity.Usage(cpus=3, yielding_cpus=1)


def test_the_host_reserve_is_a_base_need_plus_a_share_per_vm() -> None:
    """ADR-075 addendum 4: the host's measured base need (4 GiB) on every device, and every VM adds its host share (its
    Lima helper: 1.96 GB measured for 9 VMs); a set `MEMORY_RESERVE_MIB` replaces the base need."""
    assert capacity.host_reserve_mib() == capacity.HOST_BASE_MIB == 4096
    assert capacity.host_reserve_mib(1024) == 1024
    assert capacity.vm_footprint_mib(8192) == 8192 + capacity.VM_HOST_MIB == 8400
    assert abs(9 * capacity.VM_HOST_MIB * 1024 * 1024 - 1.96e9) < 0.01e9  # the measurement: about 0.2 GiB each
    mini = capacity.compute(physical_mib=32 * 1024, reserve_mib=None, vm_memory_mib=8192, vms=[])
    assert (mini.budget_mib, mini.slots_total) == (28 * 1024, 3)  # a Mac mini of 32 GB: 3 VMs of 8 GiB
    big = capacity.compute(physical_mib=512 * 1024, reserve_mib=None, vm_memory_mib=8192, vms=[("running", 8192)])
    assert (big.slots_total, big.used_mib) == (61, 8400)  # the platform device of 512 GB
    shared = capacity.compute(
        physical_mib=64 * 1024,
        reserve_mib=None,
        vm_memory_mib=8192,
        vms=[],
        other=capacity.Usage(vms=2, memory_mib=8192),
    )
    assert shared.used_mib == 8192 + 2 * capacity.VM_HOST_MIB  # VMs of other areas count their host share too


def test_own_usage_and_disk_free() -> None:
    assert asyncio.run(capacity.RECLAIM(None, 8192)) == 0  # its `USAGE` (the holds of builds): `test_holds`
    assert asyncio.run(capacity.RECLAIM(None, 8192, 4)) == 0
    assert asyncio.run(pool._no_reclaim(8192)) == 0  # a `VmEnv` without other areas
    assert asyncio.run(pool._no_reclaim(8192, 4)) == 0
    assert asyncio.run(pool._no_usage()) == capacity.NO_USAGE

    def usage(path: str) -> SimpleNamespace:
        if path == "/missing":
            raise FileNotFoundError(path)
        return SimpleNamespace(free=3 * 1024 * 1024 + 5)

    assert capacity.disk_free_mib("/lima", usage) == 3
    assert capacity.disk_free_mib("/missing", usage) is None
    assert isinstance(capacity.disk_free_mib("/"), int)
