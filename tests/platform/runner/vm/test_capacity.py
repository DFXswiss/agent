"""U-RUN-vm capacity: the room by the real host (ADR-364), heartbeat object, low-capacity flag and LRU choice
(05-runner.md section 3.4)."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
    """ADR-364: the warning follows the really free memory (under 10 % of the RAM above the reserve), not a share of
    VM slots - and not the CPU: the runner compares its CPU with no bound for the report (ADR-819 section 8)."""

    def low(room: int, budget: int = 100_000) -> bool:
        return capacity.Capacity(
            budget_mib=budget, used_mib=0, slots_total=0, slots_free=0, pool_ready=0, room_mib=room
        ).capacity_low

    assert low(10_000) is False
    assert low(9_999) is True
    assert low(0, 0) is True  # a device without memory for VMs
    assert "cpu_short" not in {item.name for item in dataclasses.fields(capacity.Capacity)}
    assert not hasattr(capacity.Capacity, "measured_short")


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


def test_the_measured_room_decides_and_the_real_floor_holds() -> None:
    """ADR-364 addendum of 2026-12-15: while the host's memory is measured, what is really free beyond the reserve
    decides alone - the sizes the VMs were given are no limit, however far they pass `MEMORY_OVERCOMMIT` times the
    RAM above the reserve; the balance says by how much the real room is short."""
    host = 4096 + 10 * VM
    promised = [("running", 8192)] * (10 * capacity.MEMORY_OVERCOMMIT)
    over = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=promised, measured_used_mib=0)
    assert (over.room_mib, over.balance_mib, over.fits(VM)) == (10 * VM, 10 * VM, True)
    # without a measurement the promise is the use: twice the RAM promised leaves nothing
    unmeasured = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=promised)
    assert (unmeasured.room_mib, unmeasured.fits(VM)) == (0, False)
    one_less = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=promised[1:], measured_used_mib=0)
    assert one_less.fits(VM)
    assert one_less.room_mib == 10 * VM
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
    # the free slots say only what the RAM holds: `compute` takes no CPU verdict any more (ADR-819 section 8)
    assert "cpu_short" not in inspect.signature(compute).parameters
    assert (tight.memory_free_mib, full.memory_free_mib, one_less.memory_free_mib) == (2 * VM, 0, 10 * VM)
    # measured, stopping idle work VMs frees what the host really uses, not their configured size: idle VMs that use
    # nothing give no room, and the room never passes the RAM above the reserve
    empty = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=idle, measured_used_mib=0)
    assert (empty.room_mib, empty.memory_free_mib, empty.budget_mib) == (10 * VM, 10 * VM, 10 * VM)
    some = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=idle, measured_used_mib=VM)
    assert (some.room_now_mib, some.room_mib) == (9 * VM, 10 * VM)
    # CAPACITY-STATE: the real room on its own and the bound of the promise stay figures of the heartbeat; measured,
    # the free memory is the real room, so the hub names no `promised` shortage while the RAM is really free (`over`)
    assert (over.measured_free_mib, over.memory_free_mib, over.promise_max_mib) == (10 * VM, 10 * VM, 20 * VM)
    assert over.promised_mib == 20 * VM
    assert (full.measured_free_mib, full.memory_free_mib) == (0, 0)
    assert (tight.measured_free_mib, empty.measured_free_mib) == (2 * VM, 10 * VM)
    assert cloning.measured_free_mib == 8 * VM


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


def test_a_standard_work_vm_fits_a_32_gib_device_whose_file_cache_is_large() -> None:
    """ADR-953, a 32 GiB platform device (2026-12-11): `Pages active` + wired + compressor read about 20 GiB used, so
    a standard work VM (8192 MiB + 208 MiB host share = 8400 MiB) found only about 8300 MiB free and waited 30 minutes,
    while macOS counted about 10 GiB used (`memory_pressure`: 70 % free). Read as macOS counts it, the VM fits."""
    pages = 64  # pages of 16 KiB per MiB
    text = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        f"Pages active: {17812 * pages}.\n"  # mostly file cache
        f"Pages wired down: {2048 * pages}.\n"
        "Pages purgeable: 0.\n"
        f"File-backed pages: {12000 * pages}.\n"
        f"Anonymous pages: {7440 * pages}.\n"
        f"Pages occupied by compressor: {512 * pages}.\n"
    )
    former = 17812 + 2048 + 512
    need = capacity.vm_footprint_mib(8192)

    def device(used_mib: int | None) -> capacity.Capacity:
        return capacity.compute(
            physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=used_mib
        )

    before = device(former)
    assert (need, before.room_mib, before.fits(need)) == (8400, 8300, False)
    used = capacity.parse_vm_stat_mib(text)
    assert used == 7440 + 2048 + 512 == 10000
    after = device(used)
    assert (after.room_mib, after.fits(need)) == (18672, True)


def test_a_32_gib_device_with_its_room_promised_still_admits_on_what_is_really_free() -> None:
    """dfx26001 (32 GiB), 2026-12-15: work VMs waited over an hour with `free_mib=5286 need_mib=8400` while macOS
    reported 85 % free (13 GiB free pages, `memory_pressure`). The promise of the configured sizes (three workgroup VMs
    and further VMs of 8 GiB) had used up twice the RAM above the reserve; the host itself used about 5 GiB. Measured,
    the real room decides and the work VM starts; unmeasured, the promise still holds it back."""
    vms = [("running", 8192)] * 3
    work = capacity.Usage(vms=3, memory_mib=3 * 8192)
    need = capacity.vm_footprint_mib(8192)
    measured = compute(
        physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=vms, other=work, measured_used_mib=5 * 1024
    )
    assert measured.promised_mib == 6 * need > measured.promise_max_mib - need
    assert (measured.room_now_mib, measured.fits(need, now=True)) == (32768 - 5 * 1024 - 4096, True)
    assert measured.capacity_low is False
    unmeasured = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=vms, other=work)
    assert unmeasured.fits(need, now=True) is False


def test_settling_vms_are_taken_off_the_measured_room() -> None:
    """Review of DFXswiss/agent#1313: a guest touches its memory lazily, so a VM that just started is not in the
    reading yet. While measured, the VMs another area reports as settling count with their whole size, so two
    admissions in a row do not both see the same room; without a measurement the promise counts them already."""
    need = capacity.vm_footprint_mib(8192)
    host = 4096 + 3 * need
    nothing = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=0)
    assert nothing.fits(need, now=True)
    first = capacity.Usage(vms=1, memory_mib=8192, settling_mib=need)
    second = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=first, measured_used_mib=0)
    assert (second.room_now_mib, second.fits(need, now=True)) == (2 * need, True)
    both = first + capacity.Usage(vms=1, memory_mib=8192, settling_mib=need)
    assert both.settling_mib == 2 * need
    third = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=both, measured_used_mib=0)
    assert (third.room_now_mib, third.fits(need, now=True)) == (need, True)
    full = both + capacity.Usage(vms=1, memory_mib=8192, settling_mib=need)
    fourth = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=full, measured_used_mib=0)
    assert fourth.fits(need, now=True) is False
    unmeasured = compute(physical_mib=host, reserve_mib=None, vm_memory_mib=8192, vms=[], other=first)
    assert unmeasured.room_now_mib == 3 * need - (8192 + capacity.VM_HOST_MIB)


def test_a_measured_host_keeps_the_count_ceiling_the_open_files_are_sized_for() -> None:
    """Review of DFXswiss/agent#1313: the measured room has no bound of the configured sizes, but the daemon's open
    files are sized for `max_vms` VMs (HOT-61): at that count the room is what idle VMs give back, nothing more."""
    ceiling = capacity.max_vms(32768)
    assert ceiling == 32768 * capacity.MEMORY_OVERCOMMIT // capacity.vm_footprint_mib(capacity.MIN_VM_MIB) == 29
    small = [("running", capacity.MIN_VM_MIB)]
    below = compute(
        physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=small * (ceiling - 1), measured_used_mib=0
    )
    assert below.fits(VM, now=True)
    at = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=small * ceiling, measured_used_mib=0)
    assert (at.room_now_mib, at.room_mib, at.fits(1)) == (0, 0, False)
    others = capacity.Usage(vms=1, memory_mib=capacity.MIN_VM_MIB)
    mixed = compute(
        physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=small * (ceiling - 1), other=others,
        measured_used_mib=0,
    )  # fmt: skip
    assert mixed.fits(1) is False


def test_every_started_vm_settles_in_the_admission_for_a_while() -> None:
    """Review of DFXswiss/agent#1313: a VM settles from its real start - a new VM and a stopped one started again alike,
    of every kind - for the window a booting VM holds its core in, `START_S` (`Admission.started`,
    `Admission.settling_mib`; no window of its own, E-76); the warm pool entries of the work VMs, which start without
    the admission, settle while they boot (`workvm.records.settling_mib`)."""
    from agent_runner import admission  # noqa: PLC0415 - the device's admission, only here
    from agent_runner.workvm import records as workvm_records  # noqa: PLC0415 - the work VM area, only here

    now = [1000.0]
    window = admission.START_S
    step = window / 4

    async def idle() -> float:
        return 0.0

    gate = admission.Admission(cpu_load=idle, clock=lambda: now[0])
    alive = {"vm-a", "wvm-b", "vm-c"}
    asyncio.run(gate.started(admission.SESSION, memory_mib=VM, key="vm-a"))
    now[0] += step
    asyncio.run(gate.started(admission.WORK, memory_mib=VM, key="wvm-b"))  # e.g. a stopped work VM started again
    asyncio.run(gate.started(admission.WORK, key="wvm-x"))  # a start that names no memory settles nothing
    asyncio.run(gate.started(admission.WORK, memory_mib=VM))  # nor one without a key
    assert gate.settling_mib(alive) == 2 * VM
    # a VM deleted or stopped meanwhile gives its entry up at once, before its window ends
    assert gate.settling_mib({"vm-a"}) == VM
    now[0] += window - step
    assert gate.settling_mib(alive) == VM  # the first one settled
    now[0] += step
    assert gate.settling_mib(alive) == 0
    gate.settle(VM, "vm-c")  # a warm pool VM handed to a session (`Pool.take`) or a new one (`Pool.fill_one`)
    gate.settle(0, "vm-c")
    now[0] += step
    gate.settle(VM, "vm-c")  # handed over after it was added: one entry, from the newer start
    assert gate.settling_mib(alive) == VM
    now[0] += window - 1
    assert gate.settling_mib(alive) == VM
    now[0] += 1
    assert gate.settling_mib(alive) == 0

    def entry(state: str) -> SimpleNamespace:
        return SimpleNamespace(state=state, created_at=NOW, memory_mib=8192)

    pooled: Any = [entry("starting"), entry("running"), entry("starting")]
    assert workvm_records.settling_mib(pooled) == 2 * VM
    assert workvm_records.settling_mib([]) == 0


def test_the_host_memory_is_read_from_vm_stat() -> None:
    """The same reading as the device sample: app memory (anonymous less purgeable) + wired + compressor pages, the
    file cache free (ADR-953); a `vm_stat` without anonymous pages the former active + wired + compressor; None when
    unreadable."""
    text = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                               100.\n"
        "Pages active:                            1024.\n"
        "Pages wired down:                         512.\n"
        "Pages occupied by compressor:             512.\n"
    )
    assert capacity.parse_vm_stat_mib(text) == 2048 * 16384 // capacity.MIB == 32
    cached = text + "File-backed pages:                        1000.\nAnonymous pages:                           128.\n"
    assert capacity.parse_vm_stat_mib(cached) == (128 + 512 + 512) * 16384 // capacity.MIB == 18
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
    assert capacity.fresh_used_mib() is None
    assert capacity.measured_used_mib(good, lambda: 1000.0) == 16
    assert capacity.fresh_used_mib() == 16
    assert capacity.measured_used_mib(failing, lambda: 1000.0 + capacity.VM_STAT_HOLD_S) == 16
    # ADR-819 section 2: the load measurement never takes that stand-in - an old figure is no measurement
    assert capacity.fresh_used_mib() is None
    assert capacity.measured_used_mib(failing, lambda: 1001.0 + capacity.VM_STAT_HOLD_S) is None
    assert capacity.fresh_used_mib() is None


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


def test_the_report_carries_no_cpu_verdict_of_the_runner() -> None:
    """ADR-819 section 8: the load average per core and the admission's bound left the heartbeat (`cpu_percents`); the
    load per core stays for the queue of the work and CI VMs and for `agent-runner doctor`."""
    assert not hasattr(capacity, "cpu_percents")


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


def test_about_one_or_two_cores_stay_free() -> None:
    """No fixed CPU reserve: an eighth of the cores, at least 1, at most 2, at least half of them admitted."""
    assert capacity.host_cpu_ratio(8) == 7 / 8
    assert capacity.host_cpu_ratio(24) == 22 / 24
    assert capacity.host_cpu_ratio(12) == 11 / 12
    assert capacity.host_cpu_ratio(1) == 0.5
    assert capacity.host_cpu_ratio(None) == 0.5


def test_own_usage_and_disk_free() -> None:
    assert asyncio.run(capacity.USAGE(None)) == capacity.NO_USAGE
    assert asyncio.run(capacity.RECLAIM(None, 8192)) == 0
    assert asyncio.run(pool._no_reclaim(8192)) == 0  # a `VmEnv` without other areas
    assert asyncio.run(pool._no_usage()) == capacity.NO_USAGE

    def usage(path: str) -> SimpleNamespace:
        if path == "/missing":
            raise FileNotFoundError(path)
        return SimpleNamespace(free=3 * 1024 * 1024 + 5)

    assert capacity.disk_free_mib("/lima", usage) == 3
    assert capacity.disk_free_mib("/missing", usage) is None
    assert isinstance(capacity.disk_free_mib("/"), int)


def test_the_disks_a_device_hands_out_fit_its_volume_less_the_host_reserve() -> None:
    """ADR-1085 D3: the disks of every VM that is not deleted never add up to more than the VM volume less
    `HOST_DISK_RESERVE_GIB`; the room is what a new VM may still be promised."""

    def usage(path: str) -> SimpleNamespace:
        if path == "/missing":
            raise FileNotFoundError(path)
        return SimpleNamespace(total=228 * capacity.GIB + 5)

    assert capacity.disk_total_gib("/lima", usage) == 228
    assert capacity.disk_total_gib("/missing", usage) is None
    assert isinstance(capacity.disk_total_gib("/"), int)
    assert capacity.disk_room_gib(None, 500) is None  # an unknown volume holds nothing back
    assert capacity.disk_room_gib(300, 100) == 300 - capacity.HOST_DISK_RESERVE_GIB - 100
    assert capacity.disk_room_gib(100, 100) == -capacity.HOST_DISK_RESERVE_GIB  # more promised than there is


def test_the_smallest_sold_device_always_holds_its_twelve_packages() -> None:
    """The reserve's reason (`HOST_DISK_RESERVE_GIB`): a Mac mini M6 with a 256 GB SSD (an APFS container of about
    245 GB, 228 GiB) holds 12 packages of 15 GiB; an M5 Mac Studio with 1 TB (931 GiB) its 36 cores of 24 GiB."""
    mini = capacity.disk_room_gib(245_000_000_000 // capacity.GIB, 0)
    studio = capacity.disk_room_gib(1_000_000_000_000 // capacity.GIB, 0)
    assert mini is not None
    assert studio is not None
    assert mini >= 12 * 15
    assert studio >= 36 * 24


def test_a_stopped_vm_books_what_it_really_allocated() -> None:
    """ADR-1085 D3 addendum of 2026-12-15: a VM that may grow books its whole disk; a stopped one, which cannot grow,
    only the GiB it really allocated, never more than its disk; without a measurement its whole disk."""
    for state in ("pool", "assigning", "running", "stopping"):
        assert capacity.booked_disk_gib(state, 60, 9) == 60
    assert capacity.booked_disk_gib("stopped", 60, 9) == 9
    assert capacity.booked_disk_gib("stopped", 60, 75) == 60  # never more than its disk
    assert capacity.booked_disk_gib("stopped", 60, None) == 60  # not measured


def test_the_allocated_gib_of_a_sparse_instance(tmp_path: Path) -> None:
    """A sparse disk image counts with the blocks it really has, rounded up to whole GiB, not with its size."""
    instance = tmp_path / "vm-a"
    instance.mkdir()
    with (instance / "diffdisk").open("wb") as disk:
        disk.truncate(60 * capacity.GIB)  # a 60 GiB disk that holds nothing yet
        disk.write(b"x" * 4096)
    found = capacity.allocated_gib(tmp_path, "vm-a")
    assert found is not None
    assert 1 <= found < 60
    assert capacity.allocated_gib(tmp_path, "vm-missing") is None


def test_the_disks_of_the_areas_add_up() -> None:
    total = capacity.Usage(vms=1, memory_mib=2048, disk_gib=15) + capacity.Usage(vms=2, memory_mib=4096, disk_gib=30)
    assert (total.vms, total.memory_mib, total.disk_gib) == (3, 6144, 45)
    assert capacity.NO_USAGE.disk_gib == 0
