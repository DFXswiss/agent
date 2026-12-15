"""VM capacity of the runner device (docs/platform/spec/05-runner.md section 3.4, 03-api.md section 4.6.2, ADR-009,
ADR-364: the real host is the only limit).

    budget_mib   = physical RAM - host base need   (4 GiB measured, or MEMORY_RESERVE_MIB when set)
    promised_mib = what the VMs of every kind were given: their memory plus their host share (pool, assigning,
                   running, stopping workgroup VMs, VMs in flight, the VMs other areas report as `Usage`)
    real room    = physical RAM - memory the host really uses now (`vm_stat`: anonymous - purgeable + wired +
                   compressor, what macOS counts as used; the file cache is free - ADR-953)
                   - host base need - VMs in flight - VMs still booting (`Usage.settling_mib`, `START_S`)
                                                        (the hard floor: what is really free beyond the reserve)
    promise room = MEMORY_OVERCOMMIT x budget_mib - promised_mib   (the bounded overcommit, only without a measurement)
    room_mib     = real room                          the RAM a new VM of any size may take now (measured; once
                                                      `max_vms` VMs run, the count ceiling, only what idle VMs give
                                                      back)
                 = min(real room, promise room)       (not measured)

A new VM is admitted when its memory plus its host share fits into `room_mib` - there is no count of slots. While the
host's memory is measured, the measured room alone decides (ADR-364 addendum of 2026-12-15): the sizes the VMs were
given are no limit, because guest memory is allocated lazily and a guest that touches its memory shows in the reading.
On dfx26001 (32 GiB) on 2026-12-15 work VMs waited over an hour for `free_mib=5286` of the promise while macOS reported
85 % of its memory free. When the host's memory cannot be measured (`measured_used_mib` None: not macOS, the probe
failed for longer than `VM_STAT_HOLD_S`) or the reading cannot be true (below 0 or above the RAM,
`plausible_used_mib`) the real use is taken to be the promise, which keeps the room under the bounded promise as well:
the room is never larger than without measurement, and a broken probe never refuses every VM. `promised_mib` and its
bound `promise_max_mib` stay in the heartbeat as figures.
Stopped VMs hold nothing (the host gets their RAM
back on stop). VMs of other runner areas (e.g. work VMs) are reported by their `<area>/capacity.py:USAGE` providers as
a `Usage`; the part they report as yielding (the work VM pool and the idle work VMs, ADR-059 addendum 4) is given back
at once through the areas' `RECLAIM` when a VM needs the room, so it counts as room for a workgroup VM (`room_mib`)
but not for a speculative start (`room_now_mib`: the pool refill). On a measured host that is an estimate - their
configured size, at most what the host really uses -, because stopping a VM frees its real use: after idle VMs gave way,
a workgroup VM's start reads the room again and is refused when it is still short (`VmManager._room_given`).

The counters `vm_slots_total` and `vm_slots_free` of the heartbeat stay for the hub's placement (contract
`common.json#/$defs/capacity`, no schema change): they now say how many VMs of the pool's size (`VM_POOL_CPUS`) the
RAM above the reserve holds and how many fit into `room_mib` now - derived from the bytes, no number of their own.
`vm_memory_used_mib` is the measured use. `capacity_low` is the runner's warning (its metric and alert): less than
10 % of the RAM above the reserve is free for a new VM - by the real room (without a measurement also by the promise
room, whichever is smaller).
The heartbeat names every input of that warning as optional counters
(contracts/changes/CAPACITY-STATE.md, `vm.lifecycle.VmManager.report`): `memory_free_mib`
(`Capacity.memory_free_mib`, the room - the figure `vm_slots_free` is derived from),
`memory_measured_free_mib` (`Capacity.measured_free_mib`, the real room alone), `memory_promised_mib` with its bound
`memory_promise_max_mib` (`Capacity.promised_mib`, `Capacity.promise_max_mib`) and the work and CI VMs waiting in the
device's queue (`memory_queued_mib`, `vms_queued`, `admission.Admission.queued`), so the hub names which of them is
short (really free RAM, the promise or the queue) and the web and the agent tool show it with its numbers. The CPU is
no part of the capacity (ADR-819 section 8): the free slots say only what the RAM holds, and the device's CPU use and
RAM use go to the hub as the load measurement of the heartbeat (`vm.hostload`), which the hub orders the devices by.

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
from pathlib import Path
from typing import Any

from agent_runner import spawner
from agent_runner.metrics.parsers import ProbeError, parse_vm_stat

# VM states that occupy a slot (05 section 3.4).
SLOT_STATES = frozenset({"pool", "assigning", "running", "stopping"})
LOW_FRACTION = 0.1
MIB = 1024 * 1024
MEMORY_OVERCOMMIT = 2
"""How far the memory promised to VMs may exceed the RAM above the reserve (ADR-364) while the host's memory cannot be
measured; with a measurement the real room alone decides (`compute`). Guests use far less than they are given
(2026-12-01: 134 GiB of 512 GiB in use with 54 VMs admitted); the hard floor of really free memory and the pressure
pass (`WorkVms.pressure_pass`) protect the host."""
MIN_VM_MIB = 2048
"""The smallest VM counted for the count ceiling (`max_vms`; below every size the runner starts)."""


def max_vms(memory_mib: int) -> int:
    """The most VMs a host of `memory_mib` may run at once (at least 1): the bound of the promise counted in VMs of
    `MIN_VM_MIB` with their host share. A measured host admits by its real room, but never more VMs than this - the
    open files of the daemon are sized for it (`files.need`, HOT-61)."""
    return max(1, memory_mib * MEMORY_OVERCOMMIT // vm_footprint_mib(MIN_VM_MIB))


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
    disk_gib: int = 0
    """The disks of every VM of the area that is not deleted - running, stopped or in a warm pool (`disk_room_gib`,
    ADR-1085 D3)."""
    settling_mib: int = 0
    """The memory and host share of the VMs not settled yet (still booting: started less than `admission.START_S` ago,
    `admission.Admission.settling_mib`, or a work VM pool entry that boots): a guest touches its memory lazily, so the
    measurement does not show them yet and the real room is cut by them while the host is measured (ADR-364 addendum
    of 2026-12-15)."""
    keys: frozenset[str] = frozenset()
    """The keys of the area's VMs that hold their memory (ids; a work VM pool entry: its Lima name): a settling entry of
    the device's admission counts only while its VM is among them (`admission.Admission.settling_mib`)."""

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.vms + other.vms,
            self.memory_mib + other.memory_mib,
            self.yielding_vms + other.yielding_vms,
            self.yielding_mib + other.yielding_mib,
            self.disk_gib + other.disk_gib,
            self.settling_mib + other.settling_mib,
            self.keys | other.keys,
        )


NO_USAGE = Usage()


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
    """`room_now_mib` before it is cut at 0: negative by as much as the host is under its reserve of really free memory
    (without a measurement: the promise over its bound) - the work VMs' admission and pressure pass."""
    promised_mib: int = 0
    """Memory promised to the VMs of every kind (their memory and host share)."""
    memory_free_mib: int = 0
    """`room_mib`, at most `budget_mib`: the RAM a new VM may take - `measured_free_mib` while the host is measured,
    without a measurement also bounded by the promise room (the heartbeat's `memory_free_mib`)."""
    measured_free_mib: int = 0
    """The real room alone (counting what idle VMs give back), whatever the promise, at most `budget_mib`:
    the RAM above the reserve the host really has free for a new VM (the heartbeat's `memory_measured_free_mib`)."""
    measured: bool = False
    """The host's memory was measured (a plausible `vm_stat` reading): the real room decides (module docstring)."""
    promise_max_mib: int = 0
    """`MEMORY_OVERCOMMIT` x `budget_mib`: the bound of the promise, which limits the room only while the host is not
    measured; reported as a figure (the heartbeat's `memory_promise_max_mib`)."""

    @property
    def slots_free_now(self) -> int:
        """VMs of the default size that fit without asking another area to give room back."""
        return max(self.slots_free - self.slots_yielding, 0)

    @property
    def capacity_low(self) -> bool:
        """True when a new VM is short of room (the runner's metric and alert rule): less than 10 % of the RAM above the
        reserve is free for it - really free (without a measurement: still to be promised), counting what idle VMs give
        back. Which of them it is, the hub names from the heartbeat's counters (module docstring)."""
        return self.budget_mib == 0 or self.room_mib < self.budget_mib * LOW_FRACTION

    def fits(self, need_mib: int, *, now: bool = False) -> bool:
        """Whether a new VM of `need_mib` (memory plus host share) fits; `now`: without what other areas yield."""
        return (self.room_now_mib if now else self.room_mib) >= need_mib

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
    vms: Sequence[tuple[str, int]],
    in_flight: int = 0,
    other: Usage = NO_USAGE,
    measured_used_mib: int | None = None,
) -> Capacity:
    """Capacity from the VM rows `(state, memory_mib)` plus `in_flight` VMs of the default size being created, the
    VMs of `other` areas and the memory the host really uses (`measured_used_mib`, None: unknown) - module docstring.
    Every VM costs its memory plus its host share (`VM_HOST_MIB`); `reserve_mib` None: the host's own base need
    (`host_reserve_mib`). `vm_memory_mib` only converts the room into VMs of the default size for the heartbeat; it
    never bounds what runs."""
    reserve = host_reserve_mib(reserve_mib)
    budget = max(physical_mib - reserve, 0)
    measured_used_mib = plausible_used_mib(measured_used_mib, physical_mib)
    size = vm_footprint_mib(vm_memory_mib)
    occupying = [memory for state, memory in vms if state in SLOT_STATES]
    pool_ready = sum(1 for state, _ in vms if state == "pool")
    flight = in_flight * size
    promised = sum(vm_footprint_mib(memory) for memory in occupying) + flight + other.memory_mib
    promised += other.vms * VM_HOST_MIB
    yielding = other.yielding_mib + other.yielding_vms * VM_HOST_MIB
    used = promised if measured_used_mib is None else measured_used_mib
    if measured_used_mib is not None:
        # stopping idle VMs frees what they really use, never more than the host uses: their configured size is no room
        yielding = min(yielding, measured_used_mib)
    # measured: the VMs admitted but not in the reading yet (clones in flight, VMs of other areas still settling)
    real = physical_mib - used - reserve - (0 if measured_used_mib is None else flight + other.settling_mib)
    # measured: the real room alone (module docstring) up to the count ceiling; the promise bounds only a host whose
    # memory is not measured
    if measured_used_mib is None:
        promise_room = budget * MEMORY_OVERCOMMIT - promised
    else:
        running = len(occupying) + in_flight + other.vms
        promise_room = real if running < max_vms(physical_mib) else 0
    balance = min(real, promise_room)
    room_now = max(balance, 0)
    room = max(min(real + yielding, promise_room + yielding), 0)
    # what idle work VMs give back may count beyond what they really use: never more free than the RAM above the reserve
    memory_free = min(room, budget)
    measured_free = min(max(real + yielding, 0), budget)
    free, now = room // size, room_now // size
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
        memory_free_mib=memory_free,
        measured_free_mib=measured_free,
        measured=measured_used_mib is not None,
        promise_max_mib=budget * MEMORY_OVERCOMMIT,
    )


def parse_vm_stat_mib(text: str) -> int | None:
    """The memory the host really uses in MiB from `vm_stat`: anonymous less purgeable + wired + occupied by the
    compressor (the same reading as the device sample, `metrics.parsers.parse_vm_stat`, ADR-953), None when the output
    is not readable."""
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
    fresh: bool = False
    """The newest probe succeeded: `mib` is its reading, not a stand-in for a failed one."""


HELD = HeldReading()


def fresh_used_mib() -> int | None:
    """The memory the host really uses by the newest `vm_stat` probe of `measured_used_mib`, None when that probe
    failed (or none ran yet): the reading for the device's load measurement (`vm.hostload`, ADR-819 section 2), which
    never takes the stand-in of `VM_STAT_HOLD_S` - an old figure is no measurement."""
    return HELD.mib if HELD.fresh else None


def measured_used_mib(run: Callable[..., Any] = spawner.run, clock: Callable[[], float] = time.monotonic) -> int | None:
    """The memory the host really uses now in MiB (`vm_stat`, started through `agent_runner.spawner`). When the probe
    fails, the last reading of at most `VM_STAT_HOLD_S` ago stands in; else None (not macOS, a lasting failure: the
    promise counts)."""
    now = clock()
    try:
        done = run([VM_STAT], capture_output=True, text=True, check=False, timeout=VM_STAT_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        done = None
    found = parse_vm_stat_mib(done.stdout) if done is not None and done.returncode == 0 else None
    HELD.fresh = found is not None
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


async def own_usage(_context: Any) -> Usage:
    """The VM area's own `USAGE`: nothing beyond its `runner.vm` rows, which `compute` counts itself."""
    return NO_USAGE


USAGE = own_usage


async def own_reclaim(_context: Any, _need_mib: int) -> int:
    """The VM area's own `RECLAIM`: its VMs are the ones the room is given back to."""
    return 0


RECLAIM = own_reclaim


def disk_free_mib(path: str, usage: Callable[[str], Any] = shutil.disk_usage) -> int | None:
    """Free MiB of the volume holding `path` (`$LIMA_HOME`), None when it cannot be read."""
    try:
        return int(usage(path).free) // MIB
    except OSError:
        return None


GIB = 1024 * MIB
HOST_DISK_RESERVE_GIB = 40
"""The disk of the VM volume (`$LIMA_HOME`) that no VM may be promised (ADR-1085 D3: the disks the device hands out
never add up to more than it has). It covers what the host itself keeps on that volume: macOS (about 20 GB), the golden
and work VM images (about 4 GiB each really used: ADR-539, and a work VM measured 2026-12-14), the runner's store, its
logs and context checkpoints, and room for a macOS update. The smallest sold device, a Mac mini M6 with a 256 GB SSD
(an APFS container of about 245 GB, 228 GiB), then keeps 188 GiB for VMs: its 12 packages need 12 x 15 = 180 GiB, so
they always fit. A device of class M5 is handed out several times over and is not held to this sum (ADR-1085 D15:
its disk checks stay those of before the packages, `vm_size.overcommit`)."""
LEGACY_VM_DISK_GIB = 20
"""The disk of a workgroup VM created before the packages (the former default of `VM_DISK_GIB`): a row without
`disk_gib` counts with it (ADR-1085: a running VM keeps its disk)."""


def disk_total_gib(path: str, usage: Callable[[str], Any] = shutil.disk_usage) -> int | None:
    """Size of the volume holding `path` (`$LIMA_HOME`) in whole GiB, None when it cannot be read."""
    try:
        return int(usage(path).total) // GIB
    except OSError:
        return None


def disk_room_gib(total_gib: int | None, promised_gib: int) -> int | None:
    """The disk a new VM may still be promised: the volume less `HOST_DISK_RESERVE_GIB` less the disks of every VM
    of the device that is not deleted - running, stopped, in a warm pool, of every kind (`promised_gib`; a stopped
    workgroup VM with what it really allocated, `booked_disk_gib`); negative when
    more is promised than there is, None when the volume's size is unknown (the check then holds nothing back)."""
    if total_gib is None:
        return None
    return total_gib - HOST_DISK_RESERVE_GIB - promised_gib


def booked_disk_gib(state: str, nominal_gib: int, allocated: int | None) -> int:
    """The disk one workgroup VM row books in `disk_room_gib` (ADR-1085 D3, addendum of 2026-12-15): a VM that may
    grow - in the pool, assigning, running, stopping - its whole disk; a `stopped` VM cannot grow, so the GiB it really
    has allocated on the volume (`allocated`, the sparse disk with what it really uses), never more than its disk; its
    restart books the rest (`VmManager._restart`). None (not measured): the whole disk."""
    if state != "stopped" or allocated is None:
        return nominal_gib
    return max(min(allocated, nominal_gib), 0)


BLOCK_BYTES = 512
"""`st_blocks` counts 512-byte units (POSIX)."""


def allocated_bytes(path: Path) -> int | None:
    """The allocated size of everything below `path` (links not followed); None when `path` is no directory or a part
    of it cannot be read. Here, not in `guest_stand` (which uses it from here): this module stays free of the store's
    driver, so the agent tool's import closure does not reach `psycopg` (#1283)."""
    if not path.is_dir() or path.is_symlink():
        return None
    total = 0
    try:
        for directory, dirnames, filenames in os.walk(path, onerror=_raise):
            for name in [*dirnames, *filenames]:
                total += os.lstat(os.path.join(directory, name)).st_blocks * BLOCK_BYTES
    except OSError:
        return None
    return total


def _raise(error: OSError) -> None:
    raise error


def allocated_gib(home: str | os.PathLike[str], lima_name: str) -> int | None:
    """The GiB the instance directory of `lima_name` below the Lima home `home` really has allocated, rounded up
    (`allocated_bytes`: the blocks of its sparse disk, not its size); None when it cannot be read."""
    found = allocated_bytes(Path(home) / lima_name)
    return None if found is None else -(-found // GIB)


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


CPU_RESERVE_DIVISOR = 8
CPU_RESERVE_FLOOR = 1
CPU_RESERVE_CEILING = 2
CPU_RATIO_FLOOR = 0.5


def host_cpu_ratio(cores: int | None) -> float:
    """The load per core up to which the admission starts new VMs when `CPU_LOAD_MAX_PERCENT` is not set: about 1-2
    cores stay free for macOS, the runner and the VMs' input and output (an eighth of the cores, at least 1, at most 2;
    no fixed reserve), at least half of the cores on a very small machine."""
    count = max(cores or 1, 1)
    free = max(CPU_RESERVE_FLOOR, min(CPU_RESERVE_CEILING, count // CPU_RESERVE_DIVISOR))
    return max(CPU_RATIO_FLOOR, (count - free) / count)


def cpu_load_per_core(
    loadavg: Callable[[], tuple[float, float, float]] = os.getloadavg, cpus: Callable[[], int | None] = os.cpu_count
) -> float:
    """The host's CPU load: the 1-minute load average per core (1.0 = every core busy; work VMs, ADR-059 addendum 4).
    It serves the queue of the work and CI VMs and the status only (`admission.Admission.cpu_load`); the heartbeat
    reports the real CPU use instead (`vm.hostload`, ADR-819)."""
    return loadavg()[0] / (cpus() or 1)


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
