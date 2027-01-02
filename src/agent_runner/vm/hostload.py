"""The load of the runner device for the hub's load score (ADR-819 section 2, rule E-71; 05-runner.md section 3.4).

The runner measures two figures of the whole device and reports them in every regular heartbeat - the one of the 15 s
period, never one sent early for a VM change, which reads no counters and carries no measurement
(`vm.lifecycle.VmManager.report`, `cpu_use_pct` and `memory_use_pct` of the capacity). It only measures and reports
(E-62): the hub computes the score from them, stores it and orders the devices by it; the runner compares the figures
with nothing.

- **CPU use**: the busy share of all cores over the time since the previous measurement - about 15 seconds, the
  heartbeat interval: `100 x (1 - idle_delta / total_delta)` of the kernel's cumulative CPU time counters. Not the
  load average, which counts waiting threads and exceeds 100 %.
  - macOS: `host_statistics(HOST_CPU_LOAD_INFO)` of the Mach kernel, the tick counters user, system, idle and nice
    summed over all cores, read through `ctypes` from the system library (`MachCpu`). The counters are 32 bits wide and
    wrap, so the difference is taken modulo 2^32.
  - Linux: the first line of `/proc/stat` (`parse_proc_stat`); idle is `idle + iowait`.
  - The first measurement after the runner starts has no previous reading and gives no CPU figure; so does one whose
    counters cannot be read, went backwards or did not move.
- **RAM use**: `100 x (total - available) / total` of the host.
  - macOS: used is anonymous less purgeable + wired + occupied by the compressor of `vm_stat` (what macOS counts as
    used, the file cache not: ADR-953, `metrics.parsers.parse_vm_stat`) - the reading the admission already takes
    for the capacity (`vm.capacity.measured_used_mib`), handed in by the caller only when the newest probe succeeded
    (`vm.capacity.fresh_used_mib`: the stand-in of `VM_STAT_HOLD_S` for a failed probe is no measurement) - over the
    installed RAM. A reading that cannot be true (`vm.capacity.plausible_used_mib`) gives no RAM figure.
  - Linux: `MemTotal` and `MemAvailable` of `/proc/meminfo` (`parse_meminfo`).

Both figures are whole percentages from 0 to 100, rounded half up (`percent`). `HostLoad.measure` gives both or
neither: a heartbeat with only one would be invalid, and the hub then keeps the device's older score, which stops being
fresh after two intervals.

Nothing here starts a thread or a process or waits: the Mach call and the two reads of `/proc` return at once, so the
measurement runs on the event loop with the heartbeat.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_runner.vm.capacity import plausible_used_mib

FULL = 100
PROC_STAT = Path("/proc/stat")
PROC_MEMINFO = Path("/proc/meminfo")
LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
HOST_CPU_LOAD_INFO = 3
"""The flavor of `host_statistics` that returns the CPU tick counters (`<mach/host_info.h>`)."""
CPU_STATES = 4
"""`CPU_STATE_MAX`: the counters user, system, idle and nice, in this order (`<mach/machine.h>`)."""
CPU_STATE_IDLE = 2
MACH_WRAP = 2**32
"""The Mach tick counters are `natural_t` (32 bits) and wrap."""
PROC_STAT_FIELDS = 8
"""user, nice, system, idle, iowait, irq, softirq and steal; guest time is part of user and nice already."""
PROC_STAT_MIN = 5
PROC_IDLE, PROC_IOWAIT = 3, 4


@dataclass(frozen=True)
class CpuTicks:
    """One reading of the kernel's cumulative CPU time: idle and total ticks over all cores; `wrap` is the modulus of
    counters that wrap (None: they only grow)."""

    idle: int
    total: int
    wrap: int | None = None


def percent(part: int, whole: int) -> int:
    """`part` of `whole` in whole percent, rounded half up, from 0 to 100 (`whole` > 0)."""
    return min(FULL, max(0, (2 * FULL * part + whole) // (2 * whole)))


def moved(before: CpuTicks, now: CpuTicks) -> tuple[int, int] | None:
    """The busy ticks and all ticks between two readings; None when the counters went backwards, did not move or moved
    less in total than in idle (no measurement)."""
    if now.wrap is None:
        idle, total = now.idle - before.idle, now.total - before.total
    else:
        idle, total = (now.idle - before.idle) % now.wrap, (now.total - before.total) % now.wrap
    if total <= 0 or not 0 <= idle <= total:
        return None
    return total - idle, total


def busy_pct(before: CpuTicks, now: CpuTicks) -> int | None:
    """The busy share of all cores between two readings in whole percent; None without a measurement (`moved`)."""
    found = moved(before, now)
    return None if found is None else percent(*found)


def cpu_reader(platform: str = sys.platform) -> Callable[[], CpuTicks | None]:
    """The reading of the CPU tick counters on this host: Mach on macOS, `/proc/stat` elsewhere."""
    return MachCpu() if platform == "darwin" else proc_cpu


def parse_proc_stat(text: str) -> CpuTicks | None:
    """The CPU time of all cores from the first line of `/proc/stat` (`cpu  user nice system idle iowait irq softirq
    steal ...`); None when it cannot be read."""
    fields = text.split("\n", 1)[0].split()
    if len(fields) <= PROC_STAT_MIN or fields[0] != "cpu" or not all(item.isdigit() for item in fields[1:]):
        return None
    values = [int(item) for item in fields[1 : 1 + PROC_STAT_FIELDS]]
    return CpuTicks(idle=values[PROC_IDLE] + values[PROC_IOWAIT], total=sum(values))


def parse_meminfo(text: str) -> int | None:
    """The RAM in use in whole percent from `/proc/meminfo`: `MemTotal` less `MemAvailable` over `MemTotal`; None
    when either is missing or cannot be true."""
    found: dict[str, int] = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        value = rest.split()
        if name in ("MemTotal", "MemAvailable") and value and value[0].isdigit():
            found[name] = int(value[0])
    total, available = found.get("MemTotal"), found.get("MemAvailable")
    if total is None or available is None or total <= 0 or available > total:
        return None
    return percent(total - available, total)


def read_text(path: Path) -> str | None:
    """The text of a file of `/proc`; None when it cannot be read."""
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None


def proc_cpu(path: Path = PROC_STAT) -> CpuTicks | None:
    """The Linux reading of the CPU time (`parse_proc_stat`)."""
    text = read_text(path)
    return None if text is None else parse_proc_stat(text)


def proc_memory(path: Path = PROC_MEMINFO) -> int | None:
    """The Linux reading of the RAM use (`parse_meminfo`)."""
    text = read_text(path)
    return None if text is None else parse_meminfo(text)


def libsystem() -> Any:
    """The system library of macOS (`OSError` elsewhere)."""
    return ctypes.CDLL(LIBSYSTEM)


class MachCpu:
    """The macOS reading of the CPU time: `host_statistics(HOST_CPU_LOAD_INFO)` through `ctypes`. The library and the
    host port are taken once and kept (`mach_host_self` adds a reference to the port with every call)."""

    def __init__(self, load: Callable[[], Any] = libsystem) -> None:
        self._load = load
        self._library: Any = None
        self._host: Any = None

    def _open(self) -> Any:
        if self._library is None:
            library = self._load()
            library.mach_host_self.restype = ctypes.c_uint
            library.host_statistics.restype = ctypes.c_int
            library.host_statistics.argtypes = [
                ctypes.c_uint,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint),
                ctypes.POINTER(ctypes.c_uint),
            ]
            self._host = library.mach_host_self()
            self._library = library
        return self._library

    def __call__(self) -> CpuTicks | None:
        """The tick counters now; None when the library or the call is not available or the kernel refuses."""
        ticks = (ctypes.c_uint * CPU_STATES)()
        count = ctypes.c_uint(CPU_STATES)
        try:
            library = self._open()
            refused = library.host_statistics(self._host, HOST_CPU_LOAD_INFO, ticks, ctypes.byref(count))
        except (OSError, AttributeError):
            return None
        if refused != 0 or count.value != CPU_STATES:
            return None
        values = list(ticks)
        return CpuTicks(idle=values[CPU_STATE_IDLE], total=sum(values), wrap=MACH_WRAP)


def _no_memory() -> int | None:
    return None


class HostLoad:
    """The load measurement of one runner process: it keeps the previous reading of the CPU counters (module
    docstring). `cpu` reads the counters; `memory` reads the RAM use where the host gives it directly (Linux), None
    where the caller hands in the memory in use (macOS, `measure`)."""

    def __init__(
        self,
        *,
        cpu: Callable[[], CpuTicks | None] | None = None,
        memory: Callable[[], int | None] | None = None,
        platform: str = sys.platform,
    ) -> None:
        mac = platform == "darwin"
        self.cpu = cpu if cpu is not None else cpu_reader(platform)
        self.memory = memory if memory is not None else (_no_memory if mac else proc_memory)
        self.previous: CpuTicks | None = None

    def cpu_use_pct(self) -> int | None:
        """The busy share of all cores since the previous call in whole percent; None for the first call and for a
        reading that is no measurement (`busy_pct`). The reading is kept for the next call in every case."""
        now = self.cpu()
        before, self.previous = self.previous, now
        return None if now is None or before is None else busy_pct(before, now)

    def memory_use_pct(self, physical_mib: int, used_mib: int | None) -> int | None:
        """The RAM in use in whole percent: the host's own reading (`memory`), else `used_mib` - the memory the host
        really uses, None when its newest probe failed - of the installed `physical_mib`; None without a measurement
        or for a reading that cannot be true."""
        found = self.memory()
        if found is not None:
            return found
        used = plausible_used_mib(used_mib, physical_mib)
        return None if used is None else percent(used, physical_mib)

    def measure(self, physical_mib: int, used_mib: int | None) -> dict[str, int]:
        """The heartbeat's `cpu_use_pct` and `memory_use_pct`: both, or nothing when either is not measured (the CPU
        counters are read in every case, so the next measurement covers one interval)."""
        cpu = self.cpu_use_pct()
        memory = self.memory_use_pct(physical_mib, used_mib)
        if cpu is None or memory is None:
            return {}
        return {"cpu_use_pct": cpu, "memory_use_pct": memory}
