"""The CPU of the runner device over the whole time between two rounds, and who used it (08-monitoring.md section 1).

`HostCpu.measure` takes one `Reading` per round and compares it with the reading of the round before. Every figure is a
mean over that time, never a short sample, so a burst of the sampler's own probes weighs what it lasted.

- `busy` (0 to 1; times `hw.ncpu` the `cpu_ratio`): the kernel's CPU tick counters, read in this process
  (`vm.hostload`).
- `vms` (cores): the CPU time of every Virtualization process of every account (`PS_ARGV`).
- `platform` (cores): the daemon and the helpers it has reaped (`getrusage`), the host agents of the VMs, their ssh
  connection masters and the runner's own PostgreSQL (`PS_ARGV`).

A figure is None, never 0, in the first round, when its source failed in this round or the one before, when its
counters went backwards, and when no time passed. `vms` and `platform` are measured on macOS alone (`Tools.mac`).

Nothing counts twice: `getrusage` covers the daemon and every process it waited for; what `ps` adds are processes the
daemon never waits for (launchd starts the Virtualization processes; host agents, connection masters and PostgreSQL
leave their starter). A helper that still runs is in neither and counts once it is reaped, with its whole time.

`ps` gives one cumulative time per PID. A PID whose time and age did not shrink is the same process and adds its
difference; any other PID is new and adds its whole time; one that vanished adds nothing. The limits that follow:

- what a process used between the last round and its end is missing, and so is one that began and ended in between;
- a helper that ran over several rounds counts in the round it is reaped;
- the sources are read one after the other within the round, and `ps` counts in hundredths of a second: the parts can
  exceed the whole by a little, which the hub's remainder never shows below 0.

The arguments of the processes only tell them apart here: they are not kept, logged or sent.
"""

from __future__ import annotations

import re
import resource
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace

from agent_runner.metrics.parsers import Process
from agent_runner.metrics.probes import PS
from agent_runner.vm.hostload import CpuTicks, moved

PS_ARGV = (PS, "-axww", "-o", "pid=,ppid=,%cpu=,rss=,etime=,time=,args=")
_VM_RE = re.compile(r"^(?:\S*/)?com\.apple\.Virtualization\.VirtualMachine(?: |$)")
"""The process that runs one VM of Apple's Virtualization framework."""
_HELPER_RE = re.compile(r"^(?:/.*/)?limactl(?: -\S+)* hostagent(?: |$)|^ssh: .*/ssh\.sock \[mux\]\s*$")
"""A host agent of Lima, or the ssh connection master of one of its VMs by the title OpenSSH gives it."""
_POSTGRES_RE = re.compile(r"^(?:/.*/)?postgres(?: |$)")


def usage_seconds() -> float:
    """CPU seconds of this process and of every process it has waited for, since it started."""
    return sum(
        found.ru_utime + found.ru_stime
        for found in (resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN))
    )


@dataclass(frozen=True)
class Reading:
    """The cumulative counters of one round; None for a source that failed or is not read on this host."""

    clock: float
    ticks: CpuTicks | None
    usage: float
    processes: Mapping[int, Process] | None = None
    backend: int | None = None
    """The PID of the server process of one of the daemon's store connections: its parent is the runner's PostgreSQL."""


@dataclass(frozen=True)
class Values:
    busy: float | None
    """The busy share of all cores since the round before, 0 to 1."""
    vms: float | None
    platform: float | None
    read: bool
    """The tick counters were read in this round: the probe worked, also while `busy` has no round before."""


UNREAD = Values(None, None, None, False)


def vm_pids(table: Mapping[int, Process]) -> set[int]:
    return {pid for pid, found in table.items() if _VM_RE.match(found.args)}


def store_pids(table: Mapping[int, Process], backend: int | None) -> set[int] | None:
    """The runner's PostgreSQL: the parent of `backend` and all its children. None when `backend` is not in the table
    or is no child of a PostgreSQL (a store on another host): a part of the figure is then unknown."""
    own = None if backend is None else table.get(backend)
    parent = None if own is None else table.get(own.parent)
    if own is None or parent is None or not _POSTGRES_RE.match(parent.args):
        return None
    return {own.parent} | {pid for pid, found in table.items() if found.parent == own.parent}


def platform_pids(table: Mapping[int, Process], backend: int | None) -> set[int] | None:
    store = store_pids(table, backend)
    return None if store is None else store | {pid for pid, found in table.items() if _HELPER_RE.match(found.args)}


def used_seconds(before: Mapping[int, tuple[float, int]], now: Mapping[int, Process], pids: Iterable[int]) -> float:
    """CPU seconds `pids` used since `before` (PID: CPU seconds and age; module docstring)."""
    total = 0.0
    for pid in pids:
        found = now[pid]
        cpu, age = before.get(pid, (0.0, 0))
        same = found.cpu_seconds >= cpu and found.stat.etime_seconds >= age
        total += found.cpu_seconds - cpu if same else found.cpu_seconds
    return total


class HostCpu:
    """Keeps the counters of the round before, with the times of all processes: one whose title changes never counts
    its whole time again."""

    def __init__(self, usage: Callable[[], float] = usage_seconds) -> None:
        self.usage = usage
        self._before: Reading | None = None
        self._times: dict[int, tuple[float, int]] | None = None

    def measure(self, now: Reading) -> Values:
        before, times = self._before, self._times
        self._before = replace(now, processes=None)
        self._times = (
            None
            if now.processes is None
            else {pid: (found.cpu_seconds, found.stat.etime_seconds) for pid, found in now.processes.items()}
        )
        read = now.ticks is not None
        if before is None:
            return Values(None, None, None, read)
        ticks = None if now.ticks is None or before.ticks is None else moved(before.ticks, now.ticks)
        busy = None if ticks is None else ticks[0] / ticks[1]
        elapsed = now.clock - before.clock
        if elapsed <= 0 or times is None or now.processes is None:
            return Values(busy, None, None, read)
        vms = used_seconds(times, now.processes, vm_pids(now.processes)) / elapsed
        helpers = platform_pids(now.processes, now.backend)
        platform = None
        if helpers is not None and now.usage >= before.usage:
            own = now.usage - before.usage + used_seconds(times, now.processes, helpers)
            platform = round(own / elapsed, 4)
        return Values(busy, round(vms, 4), platform, read)
