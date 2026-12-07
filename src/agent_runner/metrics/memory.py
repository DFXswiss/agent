"""Memory inside a VM: what is available, whether the kernel is under memory pressure, and the traffic light of the
monitoring (08-monitoring.md section 1.1).

The host value of a VM (the physical footprint of its VZ process, `agent_runner.metrics.vm`) is full soon after the
VM started and says nothing about pressure: the guest keeps freed pages in its caches and the host never gets them
back. Three VMs that all showed "8.0 GB of 8 GB" on the host had 63 %, 65 % and 12 % available inside (2026-12-01).
So the light is judged from inside the VM:

- `available_bytes`: `MemAvailable` of `/proc/meminfo` (what the kernel can hand out without swapping), with
  `MemTotal`, `MemFree` and `SwapTotal` (whether swap is set up at all; the work and workgroup images set up none);
- the memory pressure of `/proc/pressure/memory` (PSI, percent of wall time in which `some` task / `all` tasks
  waited for memory, averaged over 10 and 60 s); absent on a kernel without PSI;
- `oom_kills`: `oom_kill` of `/proc/vmstat`, the processes the kernel ended for lack of memory since boot.

The workgroup VM's guest reports these in `GET /v1/metrics` (`agent_guest.metrics`); a work VM has no guest control
process, so the runner reads the same three files through `limactl shell` (`agent_runner.metrics.workvm`).

**The light** (`state`), one rule for the monitoring, the platform overview and the alerts:

- `full` ("am Anschlag"): available below the reserve, or `full` pressure in the last 60 s (every task waited), or a
  process ended for lack of memory within `OOM_WINDOW_S`;
- `tight` ("knapp"): available below twice the reserve, or any `some` pressure in the last 60 s;
- `ok` ("genug Reserve"): otherwise.

The reserve is the RAM a VM always keeps free: `reserve_mib` of `MemTotal` inside the VM, the same value the
placement (`vm.room`) keeps free when it decides whether one more task fits (05-runner.md section 3.3.1; HOT-50). A VM
is never planned into that reserve, so falling below it means its tasks grew after they were placed. The rule lives
here, without imports of the runner, because the guest answer's parser (`parsers`) builds `VmMemory` and the agent
tool reads that parser too.

`alarm` names why a VM needs attention (the alerts of 08-monitoring.md section 5): `reserve` (available below the
reserve), `pressure` (`full` pressure in the last 60 s: every task waited for memory) and `oom` (a process ended for
lack of memory within `OOM_WINDOW_S`) - exactly the reasons of `full`. `tight` is no alarm: small `some` values are
normal page-cache reclaim on a busy, healthy VM.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

KIB = 1024
MIB = 1024 * 1024
OOM_WINDOW_S = 15 * 60
"""How long a process ended for lack of memory keeps a VM `full` (the alert window of 08-monitoring.md section 5)."""
TIGHT_FACTOR = 2
"""Below this multiple of the reserve a VM is `tight`."""
VM_FREE_FRACTION = 0.1
"""RAM of the VM that stays free for the guest itself and short peaks."""
STATES = ("ok", "tight", "full")
ALARMS = ("reserve", "pressure", "oom")
_PSI_RE = re.compile(
    r"^(some|full) avg10=(\d+(?:\.\d+)?) avg60=(\d+(?:\.\d+)?) avg300=\d+(?:\.\d+)? total=\d+$", re.ASCII
)
_MEMINFO = {"MemTotal": "total", "MemAvailable": "available", "MemFree": "free", "SwapTotal": "swap_total"}


@dataclass(frozen=True)
class VmMemory:
    """Memory inside one VM (module docstring); None: not reported."""

    total_bytes: int
    available_bytes: int
    free_bytes: int | None = None
    swap_total_bytes: int | None = None
    psi_some_avg10: float | None = None
    psi_some_avg60: float | None = None
    psi_full_avg10: float | None = None
    psi_full_avg60: float | None = None
    oom_kills: int | None = None
    swap_used_bytes: int | None = None
    """`SwapTotal - SwapFree` (the swap limit of the placement, `vm.room.SWAP_USED_MIB`); None: not reported."""


@dataclass(frozen=True)
class Judged:
    """The light of one VM and why (module docstring)."""

    memory: VmMemory
    reserve_bytes: int
    state: str
    alarms: tuple[str, ...]


MAX_COUNT = 2**53 - 1
"""The largest count of the contracts: the hub refuses a whole `metrics` item with a larger one."""


COUNT_DIGITS = len(str(MAX_COUNT))
"""A digit string longer than this is above `MAX_COUNT` anyway; it is never handed to `int()`, which refuses numbers of
more than 4300 digits and would end the whole sampling round."""


def _digits(text: str) -> bool:
    """ASCII digits only (`str.isdigit` also accepts digits `int()` refuses, such as `²`)."""
    return text.isascii() and text.isdigit()


def _count(digits: str, factor: int = 1) -> int:
    """A count of `/proc` (a digit string), times `factor`, clamped to `MAX_COUNT`."""
    if len(digits) > COUNT_DIGITS:
        return MAX_COUNT
    return min(int(digits) * factor, MAX_COUNT)


def _percent(text: str) -> float:
    """A PSI value clamped to 0-100: root inside a work VM can write anything into its `/proc` view, and one value
    outside the contract would make the hub refuse the samples of every entity of the device. Rounded to 4 decimals
    (the kernel prints 2): a forged tiny value such as `0.000…01` becomes 0.0 instead of a float the hub's `real`
    column cannot hold."""
    return round(min(float(text), 100.0), 4)


def parse_proc(text: str) -> VmMemory | None:
    """The values of `/proc/meminfo`, `/proc/pressure/memory` and `/proc/vmstat` printed one after the other (the
    formats do not overlap); None without `MemTotal` and `MemAvailable`."""
    found: dict[str, int] = {}
    psi: dict[str, tuple[float, float]] = {}
    oom: int | None = None
    for line in text.splitlines():
        name, separator, rest = line.partition(":")
        parts = rest.split()
        if separator and name in _MEMINFO and len(parts) == 2 and _digits(parts[0]) and parts[1] == "kB":
            found[_MEMINFO[name]] = _count(parts[0], KIB)
            continue
        match = _PSI_RE.match(line.strip())
        if match is not None:
            psi[match.group(1)] = (_percent(match.group(2)), _percent(match.group(3)))
            continue
        words = line.split()
        if len(words) == 2 and words[0] == "oom_kill" and _digits(words[1]):
            oom = _count(words[1])
    if "total" not in found or "available" not in found:
        return None
    some, full = psi.get("some"), psi.get("full")
    return VmMemory(
        total_bytes=found["total"],
        available_bytes=min(found["available"], found["total"]),
        free_bytes=found.get("free"),
        swap_total_bytes=found.get("swap_total"),
        psi_some_avg10=None if some is None else some[0],
        psi_some_avg60=None if some is None else some[1],
        psi_full_avg10=None if full is None else full[0],
        psi_full_avg60=None if full is None else full[1],
        oom_kills=oom,
    )


def reserve_mib(total_mib: int) -> int:
    """The reserve of a VM of `total_mib`: `VM_FREE_FRACTION` of its RAM, rounded up. A new task is placed only while
    this stays free (`vm.room.judge`), and the memory light is `full` below it."""
    return -(-total_mib * round(VM_FREE_FRACTION * 1000) // 1000)


def reserve_bytes(total_bytes: int) -> int:
    """The RAM a VM of `total_bytes` keeps free (module docstring)."""
    return reserve_mib(total_bytes // MIB) * MIB


def judge(memory: VmMemory, oom_recent: bool) -> Judged:
    """The light and the alarms of one VM (module docstring)."""
    reserve = reserve_bytes(memory.total_bytes)
    available = memory.available_bytes
    some = memory.psi_some_avg60 or 0.0
    full = memory.psi_full_avg60 or 0.0
    alarms = tuple(
        name
        for name, raised in (("reserve", available < reserve), ("pressure", full > 0), ("oom", oom_recent))
        if raised
    )
    if available < reserve or full > 0 or oom_recent:
        state = "full"
    elif available < TIGHT_FACTOR * reserve or some > 0:
        state = "tight"
    else:
        state = "ok"
    return Judged(memory, reserve, state, alarms)


class OomTracker:
    """When each VM's `oom_kill` counter last rose (in the runner's monotonic clock): the first reading of a VM is the
    baseline (kills before the runner saw the VM are not "recent"); a counter that went back is a reboot (new
    baseline)."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.counts: dict[str, int] = {}
        self.rose_at: dict[str, float] = {}

    def recent(self, vm_id: str, oom_kills: int | None) -> bool:
        now = self.clock()
        if oom_kills is not None:
            before = self.counts.get(vm_id)
            if before is not None and oom_kills > before:
                self.rose_at[vm_id] = now
            self.counts[vm_id] = oom_kills
        at = self.rose_at.get(vm_id)
        return at is not None and now - at < OOM_WINDOW_S

    def forget(self, live: set[str]) -> None:
        """Drop the VMs that are gone."""
        self.counts = {key: value for key, value in self.counts.items() if key in live}
        self.rose_at = {key: value for key, value in self.rose_at.items() if key in live}


class Watch:
    """Judges every VM of a round and logs a change of its alarms once: `runner.alert vm_memory ...` whenever its set
    of alarms changes to a non-empty one, `runner.metrics vm_memory_ok ...` when no alarm is left (the light may still
    be `tight` by the factor 2, which is no alarm)."""

    def __init__(self, clock: Callable[[], float], line: Callable[[str], None]) -> None:
        self.ooms = OomTracker(clock)
        self.line = line
        self.alarmed: dict[str, tuple[str, ...]] = {}

    def judge(self, vm_id: str, memory: VmMemory | None) -> Judged | None:
        if memory is None:
            return None
        found = judge(memory, self.ooms.recent(vm_id, memory.oom_kills))
        before = self.alarmed.get(vm_id, ())
        if found.alarms and found.alarms != before:
            self.line(
                f"alert vm_memory vm_id={vm_id} state={found.state} alarms={','.join(found.alarms)}"
                f" available_mib={memory.available_bytes // MIB} reserve_mib={found.reserve_bytes // MIB}"
                f" psi_some_avg60={memory.psi_some_avg60} psi_full_avg60={memory.psi_full_avg60}"
                f" oom_kills={memory.oom_kills}"
            )
        elif before and not found.alarms:
            self.line(f"metrics vm_memory_ok vm_id={vm_id} available_mib={memory.available_bytes // MIB}")
        self.alarmed[vm_id] = found.alarms
        return found

    def forget(self, live: set[str]) -> None:
        self.ooms.forget(live)
        self.alarmed = {key: value for key, value in self.alarmed.items() if key in live}
