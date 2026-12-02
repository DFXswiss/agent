"""VM capacity of the runner device (docs/platform/spec/05-runner.md section 3.4, 03-api.md section 4.6.2, ADR-009,
ADR-364: the real host is the only limit).

    budget_mib   = physical RAM - host base need   (4 GiB measured, or MEMORY_RESERVE_MIB when set)
    promised_mib = what the VMs of every kind were given: their memory plus their host share (pool, assigning,
                   running, stopping workgroup VMs, VMs in flight, the VMs other areas report as `Usage`)
    real room    = physical RAM - memory the host really uses now (`vm_stat`: active + wired + compressor)
                   - host base need - VMs in flight      (the hard floor: what is really free beyond the reserve)
    promise room = MEMORY_OVERCOMMIT x budget_mib - promised_mib   (the bounded overcommit)
    room_mib     = min(real room, promise room)       the RAM a new VM of any size may take now

    vcpu budget  = the host's cores - HOST_CPU_RESERVE          (ADR-364 addendum 1: no CPU overcommit)
    reserved     = the vCPUs of every VM that is not stopped (workgroup and pool VMs, VMs in flight, the vCPUs other
                   areas report in their `Usage`: work, login, browser, test and CI VMs and their warm pool)
    vcpu room    = vcpu budget - reserved                        (`CpuBook`; never below 0 for a new VM)

A new VM is admitted when its vCPUs fit into the vCPU room and its memory plus its host share fits into `room_mib`:
the sum of the vCPUs of all VMs that run or start never exceeds the cores minus the host reserve, so a VM never waits
for a core another VM holds (each vCPU is one host thread, a VM can never use more cores than it has vCPUs). The load
of the host is no input of the admission any more; it is reported for the monitoring only. A host whose cores cannot be
read (`os.cpu_count()` None, which macOS never answers) has no `CpuBook` and is judged by its memory alone. There is
no count of slots. When the
host's memory cannot be measured (`measured_used_mib` None: not macOS, the probe failed for longer than
`VM_STAT_HOLD_S`) or the reading cannot be true (below 0 or above the RAM, `plausible_used_mib`) the real use is taken
to be the promise: the room is never larger than without measurement, and a broken probe never refuses every VM.
Stopped VMs hold nothing (the host gets their RAM
back on stop). VMs of other runner areas (e.g. work VMs) are reported by their `<area>/capacity.py:USAGE` providers as
a `Usage`; the part they report as yielding (the work VM pool and the idle work VMs, ADR-059 addendum 4) is given back
at once through the areas' `RECLAIM` when a VM needs the room, so it counts as room for a workgroup VM (`room_mib`)
but not for a speculative start (`room_now_mib`: the pool refill).

The counters `vm_slots_total` and `vm_slots_free` of the heartbeat stay for the hub's placement (contract
`common.json#/$defs/capacity`, no schema change): they now say how many VMs of the default size (`VM_MEMORY_MIB`) the
RAM above the reserve holds and how many fit into `room_mib` and the vCPU room now - derived from the bytes and the
cores, no number of their own. `vm_memory_used_mib` is the measured use. `capacity_low` is the true warning: less than
10 % of the RAM above the reserve is really free, or less than 10 % of the vCPU budget (`CpuBook.short`). The heartbeat
names the inputs of that warning as optional counters (contracts/changes/DEVICE-CPU.md, DEVICE-VCPU.md):
`memory_free_mib` (`Capacity.memory_free_mib`, the room whatever the CPU), `vcpus_total` and `vcpus_reserved`
(`CpuBook.heartbeat`), so the hub and the web show which one is short; `cpu_load_pct` is the measured load, shown only.

`lru_victim(...)` picks the VM to stop when a session needs a slot and none is free: the least recently used
running VM of *another* workgroup that has no active session and no suspended session younger than
`VM_IDLE_SECONDS`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_runner.metrics.parsers import ProbeError, parse_vm_stat

# VM states that occupy a slot (05 section 3.4).
SLOT_STATES = frozenset({"pool", "assigning", "running", "stopping"})
LOW_FRACTION = 0.1
MIB = 1024 * 1024
MEMORY_OVERCOMMIT = 2
"""How far the memory promised to VMs may exceed the RAM above the reserve (ADR-364): guests use far less than they
are given (2026-12-01: 134 GiB of 512 GiB in use with 54 VMs admitted); the hard floor of really free memory and the
pressure pass (`WorkVms.pressure_pass`) protect the host."""
VM_STAT = "/usr/bin/vm_stat"
VM_STAT_TIMEOUT_S = 2.0
VM_STAT_HOLD_S = 120.0
"""How long the last readable `vm_stat` reading stands in for a failed probe (two heartbeats and pressure passes)."""


@dataclass(frozen=True)
class Usage:
    """VMs and memory held by another runner area (`<area>/capacity.py:USAGE`)."""

    vms: int = 0
    memory_mib: int = 0
    yielding_vms: int = 0
    """Of `vms`, those the area gives back when a workgroup VM needs the room (its `RECLAIM`, ADR-059 addendum 4)."""
    yielding_mib: int = 0
    """Their memory (part of `memory_mib`)."""
    cpus: int = 0
    """The vCPUs those VMs reserve (ADR-364 addendum 1)."""
    yielding_cpus: int = 0
    """The vCPUs of the yielding VMs (part of `cpus`)."""

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.vms + other.vms,
            self.memory_mib + other.memory_mib,
            self.yielding_vms + other.yielding_vms,
            self.yielding_mib + other.yielding_mib,
            self.cpus + other.cpus,
            self.yielding_cpus + other.yielding_cpus,
        )


NO_USAGE = Usage()

HOST_CPU_RESERVE = 2
"""Cores of every device that no VM may reserve (ADR-364 addendum 1). Outside every vCPU the host runs macOS and its
services, the runner with its PostgreSQL store, and per running VM its Lima host agent and the Virtualization
framework's device threads (virtio disk, network, console): the work of the host that a VM's guest waits for. ADR-364
kept "about 1-2 cores" free for exactly this (an eighth of the cores, at most 2); 2 is that bound on the platform
device, and on a smaller device it costs one VM of 2 vCPUs at most. A fixed number of cores, not a share: the host's own
need does not grow with the cores."""


def vcpu_budget(cores: int | None) -> int | None:
    """The vCPUs the VMs of a device may reserve together: its cores minus `HOST_CPU_RESERVE` (never below 0); None when
    the cores are unknown."""
    return None if cores is None else max(cores - HOST_CPU_RESERVE, 0)


@dataclass(frozen=True)
class CpuBook:
    """The vCPUs of a device (ADR-364 addendum 1): `budget` its cores minus the host reserve, `reserved` the vCPUs of
    every VM that is not stopped (of every kind, VMs in flight included), `yielding` of those the vCPUs the idle work
    VMs and the warm work VM pool give back on `RECLAIM`. `reserved` may exceed `budget` after a deploy onto a device
    that ran more (nothing running is ended; new VMs wait until the sum is back under the budget)."""

    budget: int
    reserved: int
    yielding: int = 0

    @property
    def free(self) -> int:
        """The vCPUs no VM holds (negative while the device runs above its budget)."""
        return self.budget - self.reserved

    def room(self, *, now: bool = False) -> int:
        """The vCPUs a new VM may reserve: what is free, plus what the yielding VMs give back unless `now`."""
        return max(self.free + (0 if now else self.yielding), 0)

    @property
    def short(self) -> bool:
        """Less than 10 % of the budget is free (`LOW_FRACTION` in whole numbers); a device without a budget is short.
        The vCPUs idle work VMs would give back still count as reserved: they are, until those VMs stop, and the hub
        and the web judge the same two counters of the heartbeat (`vcpus_total`, `vcpus_reserved`) by the same rule."""
        return self.budget == 0 or self.room(now=True) * 10 < self.budget

    def heartbeat(self) -> dict[str, int]:
        """The heartbeat's `vcpus_total` and `vcpus_reserved` (contracts/changes/DEVICE-VCPU.md)."""
        return {"vcpus_total": self.budget, "vcpus_reserved": self.reserved}


def cpu_book(
    cores: int | None, vms: Iterable[tuple[str, int]], *, in_flight_cpus: int = 0, other: Usage = NO_USAGE
) -> CpuBook | None:
    """The `CpuBook` of the VM rows `(state, cpus)` (those of `SLOT_STATES` reserve), the vCPUs admitted and in flight
    and the VMs of the other areas; None when the cores are unknown."""
    budget = vcpu_budget(cores)
    if budget is None:
        return None
    reserved = sum(cpus for state, cpus in vms if state in SLOT_STATES) + in_flight_cpus + other.cpus
    return CpuBook(budget, reserved, other.yielding_cpus)


@dataclass(frozen=True)
class Capacity:
    budget_mib: int
    used_mib: int
    slots_total: int
    slots_free: int
    pool_ready: int
    other_vms: int = 0
    """VMs of other runner areas (`work_vms_running`)."""
    slots_yielding: int = 0
    """Of `slots_free`, the VMs of the default size that fit only once other areas gave back what they yield (work VMs,
    ADR-059 addendum 4): a workgroup VM may take them after `RECLAIM`; a speculative start uses `slots_free_now`."""
    room_mib: int = 0
    """RAM a new VM (its memory and host share) may take now, the yielding VMs given back (module docstring)."""
    room_now_mib: int = 0
    """The same without asking another area to give room back."""
    balance_mib: int = 0
    """`room_now_mib` before it is cut at 0 and without the CPU: negative by as much as the host is under its reserve
    of really free memory or the promise over its bound (the work VMs' admission and pressure pass)."""
    promised_mib: int = 0
    """Memory promised to the VMs of every kind (their memory and host share)."""
    cpu: CpuBook | None = None
    """The vCPUs of the device (ADR-364 addendum 1); None when its cores are unknown (judged by memory alone)."""
    memory_free_mib: int = 0
    """`room_mib` at most `budget_mib`: the RAM a new VM may take as far as the memory goes, the heartbeat's
    `memory_free_mib`."""

    @property
    def slots_free_now(self) -> int:
        """VMs of the default size that fit without asking another area to give room back."""
        return max(self.slots_free - self.slots_yielding, 0)

    @property
    def cpu_short(self) -> bool:
        """Less than 10 % of the vCPU budget is free (`CpuBook.short`); False when the cores are unknown."""
        return self.cpu is not None and self.cpu.short

    @property
    def capacity_low(self) -> bool:
        """True when the host is really short (UI badge, alert rule): less than 10 % of the RAM above the reserve is
        really free (counting what idle VMs give back), or less than 10 % of the vCPU budget."""
        return self.cpu_short or self.budget_mib == 0 or self.room_mib < self.budget_mib * LOW_FRACTION

    def cpu_room(self, *, now: bool = False) -> int | None:
        """The vCPUs a new VM may reserve (`CpuBook.room`); None when the cores are unknown."""
        return None if self.cpu is None else self.cpu.room(now=now)

    def cpus_fit(self, cpus: int, *, now: bool = False) -> bool:
        """Whether a new VM of `cpus` vCPUs fits into the vCPU room (always when the cores are unknown)."""
        room = self.cpu_room(now=now)
        return room is None or room >= cpus

    def fits(self, need_mib: int, *, cpus: int = 0, now: bool = False) -> bool:
        """Whether a new VM of `need_mib` (memory plus host share) and `cpus` vCPUs fits; `now`: without what other
        areas yield."""
        return (self.room_now_mib if now else self.room_mib) >= need_mib and self.cpus_fit(cpus, now=now)

    def heartbeat(self) -> dict[str, int]:
        return {
            "vm_memory_budget_mib": self.budget_mib,
            "vm_memory_used_mib": self.used_mib,
            "vm_slots_total": self.slots_total,
            "vm_slots_free": self.slots_free,
            "pool_ready": self.pool_ready,
        }


def compute(
    *,
    physical_mib: int,
    reserve_mib: int | None,
    vm_memory_mib: int,
    vms: Sequence[tuple[str, int] | tuple[str, int, int]],
    in_flight: int = 0,
    other: Usage = NO_USAGE,
    measured_used_mib: int | None = None,
    cores: int | None = None,
    vm_cpus: int = 1,
    in_flight_cpus: int = 0,
    in_flight_mib: int = 0,
) -> Capacity:
    """Capacity from the VM rows `(state, memory_mib[, cpus])` plus `in_flight` VMs of the default size being created
    (with `in_flight_mib` and `in_flight_cpus` more or less when one of them has another size), the VMs of `other`
    areas and the memory the host really uses (`measured_used_mib`, None: unknown) - module docstring.
    Every VM costs its memory plus its host share (`VM_HOST_MIB`); `reserve_mib` None: the host's own base need
    (`host_reserve_mib`). With the host's `cores` every VM also reserves its vCPUs (a row without them none; the VMs in
    flight `in_flight` x `vm_cpus` plus `in_flight_cpus`): the slots count only VMs of the default size
    (`vm_memory_mib`, `vm_cpus`) whose memory and vCPUs both fit. The default size only converts the room into VMs for
    the heartbeat; it never bounds what runs."""
    reserve = host_reserve_mib(reserve_mib)
    budget = max(physical_mib - reserve, 0)
    measured_used_mib = plausible_used_mib(measured_used_mib, physical_mib)
    size = vm_footprint_mib(vm_memory_mib)
    occupying = [row[1] for row in vms if row[0] in SLOT_STATES]
    pool_ready = sum(1 for row in vms if row[0] == "pool")
    cpu = cpu_book(
        cores,
        [(row[0], row[2] if len(row) > 2 else 0) for row in vms],
        in_flight_cpus=in_flight * vm_cpus + in_flight_cpus,
        other=other,
    )
    flight = in_flight * size + in_flight_mib
    promised = sum(vm_footprint_mib(memory) for memory in occupying) + flight + other.memory_mib
    promised += other.vms * VM_HOST_MIB
    yielding = other.yielding_mib + other.yielding_vms * VM_HOST_MIB
    used = promised if measured_used_mib is None else measured_used_mib
    real = physical_mib - used - reserve - (0 if measured_used_mib is None else flight)
    promise_room = budget * MEMORY_OVERCOMMIT - promised
    balance = min(real, promise_room)
    room_now = max(balance, 0)
    room = max(min(real + yielding, promise_room + yielding), 0)
    # what idle work VMs give back may count beyond what they really use: never more free than the RAM above the reserve
    memory_free = min(room, budget)
    free, now = room // size, room_now // size
    if cpu is not None:
        per_vm = max(vm_cpus, 1)
        free, now = min(free, cpu.room() // per_vm), min(now, cpu.room(now=True) // per_vm)
    return Capacity(
        budget_mib=budget,
        used_mib=used,
        slots_total=budget // size,
        slots_free=free,
        pool_ready=pool_ready,
        other_vms=other.vms,
        slots_yielding=free - now,
        room_mib=room,
        room_now_mib=room_now,
        balance_mib=balance,
        promised_mib=promised,
        cpu=cpu,
        memory_free_mib=memory_free,
    )


def parse_vm_stat_mib(text: str) -> int | None:
    """The memory the host really uses in MiB from `vm_stat`: active + wired + occupied by the compressor (the same
    reading as the device sample, `metrics.parsers.parse_vm_stat`), None when the output is not readable."""
    try:
        return parse_vm_stat(text) // MIB
    except ProbeError:
        return None


@dataclass
class HeldReading:
    """The last readable `vm_stat` reading: a single failed probe (a timeout on a busy host) does not turn the
    admission back to the promise (ADR-364 section 3, fail safe)."""

    at: float = 0.0
    mib: int | None = None


HELD = HeldReading()


def measured_used_mib(
    run: Callable[..., Any] = subprocess.run, clock: Callable[[], float] = time.monotonic
) -> int | None:
    """The memory the host really uses now in MiB (`vm_stat`). When the probe fails, the last reading of at most
    `VM_STAT_HOLD_S` ago stands in; else None (not macOS, a lasting failure: the promise counts)."""
    now = clock()
    try:
        done = run([VM_STAT], capture_output=True, text=True, check=False, timeout=VM_STAT_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        done = None
    found = parse_vm_stat_mib(done.stdout) if done is not None and done.returncode == 0 else None
    if found is not None:
        HELD.at, HELD.mib = now, found
        return found
    return HELD.mib if HELD.mib is not None and now - HELD.at <= VM_STAT_HOLD_S else None


def plausible_used_mib(measured_mib: int | None, physical_mib: int) -> int | None:
    """The measurement when it can be true, else None (the promise counts, ADR-364 section 3): a host never uses less
    than nothing nor more than its RAM, so such a reading is a broken probe and must not refuse every VM."""
    if measured_mib is None or physical_mib <= 0 or not 0 <= measured_mib <= physical_mib:
        return None
    return measured_mib


async def own_usage(context: Any) -> Usage:
    """The VM area's own `USAGE` beyond its `runner.vm` rows (which `compute` counts itself): the build VMs of the
    granted holds (`vm.holds`, ADR-364 addendum 1)."""
    from agent_runner.vm import holds  # noqa: PLC0415 - `holds` builds on this module

    return await holds.granted_usage(context.pool)


USAGE = own_usage


async def own_reclaim(_context: Any, _need_mib: int, _need_cpus: int = 0) -> int:
    """The VM area's own `RECLAIM`: its VMs are the ones the room is given back to."""
    return 0


RECLAIM = own_reclaim


def disk_free_mib(path: str, usage: Callable[[str], Any] = shutil.disk_usage) -> int | None:
    """Free MiB of the volume holding `path` (`$LIMA_HOME`), None when it cannot be read."""
    try:
        return int(usage(path).free) // MIB
    except OSError:
        return None


def physical_memory_mib(sysconf: Callable[[str], int] = os.sysconf) -> int:
    """Installed RAM of this machine in MiB."""
    return sysconf("SC_PHYS_PAGES") * sysconf("SC_PAGE_SIZE") // MIB


HOST_BASE_MIB = 4096
"""The host's own need without VMs (05-runner.md section 1.3, measured on the platform device under load, 2026-11-26):
macOS services about 1 GB, the runner's store (PostgreSQL) 1.73 GB, the runner 0.23 GB - about 3 GB, so 4 GiB."""
VM_HOST_MIB = 208
"""The host share of every running VM: its Lima helper (`limactl`), measured 1.96 GB for 9 VMs (about 0.2 GiB each)."""


def host_reserve_mib(setting: int | None = None) -> int:
    """The host reserve of every device: its base need `HOST_BASE_MIB`, the same on every device whatever its RAM
    (the VMs' own host share is counted with each VM, `vm_footprint_mib`) - unless `MEMORY_RESERVE_MIB` is set."""
    return HOST_BASE_MIB if setting is None else setting


def vm_footprint_mib(memory_mib: int) -> int:
    """What one VM is promised on the host: its memory plus its host share (counted when the VM is admitted)."""
    return memory_mib + VM_HOST_MIB


def cpu_load_per_core(
    loadavg: Callable[[], tuple[float, float, float]] = os.getloadavg, cpus: Callable[[], int | None] = os.cpu_count
) -> float:
    """The host's CPU load: the 1-minute load average per core (1.0 = every core busy). Monitoring only: since ADR-364
    addendum 1 the admission counts reserved vCPUs (`CpuBook`), not the load."""
    return loadavg()[0] / (cpus() or 1)


def cpu_load_pct(load: float) -> int:
    """The heartbeat's `cpu_load_pct`: the load per core in whole percent (shown, never judged)."""
    return max(round(load * 100), 0)


@dataclass(frozen=True)
class Candidate:
    """A running VM considered for an LRU stop."""

    vm_id: str
    wg_id: str | None
    last_used: datetime
    active_sessions: int
    newest_suspended: datetime | None


def lru_victim(
    candidates: Iterable[Candidate], *, exclude_wg: str | None, now: datetime, idle_seconds: int
) -> Candidate | None:
    """The least recently used idle VM of another workgroup, or None."""
    limit = now - timedelta(seconds=idle_seconds)
    eligible = [
        item
        for item in candidates
        if item.wg_id != exclude_wg
        and item.active_sessions == 0
        and (item.newest_suspended is None or item.newest_suspended <= limit)
    ]
    return min(eligible, key=lambda item: (item.last_used, item.vm_id), default=None)
