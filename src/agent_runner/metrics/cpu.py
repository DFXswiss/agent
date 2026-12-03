"""CPU health measured inside every VM of the runner (CPU-HEALTH; 08-monitoring.md section 1).

The host sees what a VM's process costs the device's cores; whether the VM itself runs at its CPU limit shows only
inside the guest:

- the busy share of the guest's vCPUs (`cpu_busy_ratio`, 0..1): the busy time of all CPUs divided by their whole time
  (busy, idle and iowait) between two samples of `/proc/stat`, so neither clock is trusted; the first sample after the
  runner started (or after the VM restarted: the counters fell) has no previous one and carries null - never 0; a
  round the VM did not answer keeps the previous counters, so the next answer gives the share since the last one;
- for a work VM the busy share of what its jobs may use (`cpu_job_busy_ratio`, 0..1): the job slice of a work VM is
  capped at its vCPUs - `WORKVM_RESERVED_VCPUS` (#374, HOT-45), so a job that uses all it may shows as `vCPUs - 1` of
  `vCPUs` busy; scaled by `vCPUs / (vCPUs - 1)` (at most 1) it is the share of the job limit (`job_busy`). The vCPUs
  are the `cpu<N>` lines of the same `/proc/stat`; null when they or the busy share are unknown;
- the CPU pressure of `/proc/pressure/cpu` (PSI line `some`: `cpu_psi_some_avg10` in percent 0..100 like the kernel
  reports it, the stall time `cpu_psi_some_total_usec` as a counter);
- the 1-minute load (`load1`, `/proc/loadavg`).

Session VMs report the values in the guest's `GET /v1/metrics` (`from_guest`); work VMs have no guest agent: the
runner reads `/proc/stat`, `/proc/pressure/cpu` and `/proc/loadavg` over the existing control channel of the work VM
(`limactl shell`, the channel of the job helper) with one `tail -n +1` of the three files, whose headers separate them
(`WORKVM_ARGV`, `sections`, `parse_proc`). Every value a guest sends is untrusted and checked (a count within
`MAX_COUNT`, a percent within 0..100). `Cpu.probe` is `ok` (the counters were measured) or `unavailable` (no answer in
time, a refusal, an answer outside the format, an older guest): an unavailable sample carries no value at all - never a
0 and never the value of an earlier round. `Tracker` keeps the counters of the previous sample per VM to compute the
busy share.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAX_COUNT = 2**53 - 1
USER_HZ = 100
"""The unit of `/proc/stat` inside a Linux guest (`USER_HZ`, 100 on every architecture Lima runs)."""
MAX_VCPUS = 1024
"""vCPUs of one VM at most (more `cpu<N>` lines are no measurement)."""
MAX_LOAD = 1_000_000.0
"""A larger 1-minute load is no measurement."""
LOAD_DECIMALS = 2
PERCENT_DECIMALS = 4
"""Decimals of a load and of a PSI percent sent to the hub (`load`, `percent`)."""
WORKVM_RESERVED_VCPUS = 1
"""The vCPUs of a work VM its jobs may not use (#374: the job slice's CPUQuota is `vcpus - 1`, so the guest's own
services keep one), see `job_busy`."""
PROBE_LIMIT = 64 * 1024
"""Output bytes of the work VM probe at most (the three files have a few KiB together)."""
STAT, PRESSURE_CPU, LOADAVG = "/proc/stat", "/proc/pressure/cpu", "/proc/loadavg"
WORKVM_ARGV = ("tail", "-n", "+1", STAT, PRESSURE_CPU, LOADAVG)
"""The work VM probe of the CPU health: world-readable files, no helper and no root; `tail` prints each whole file
after a header `==> <path> <==`, and still prints the others when a kernel without PSI has no `/proc/pressure/cpu`
(its exit code is then 1)."""
_HEADER = re.compile(r"^==> (/proc/[a-z/]+) <==$")
OK = "ok"
UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Counters:
    """The cumulative CPU times of one sample (microseconds)."""

    busy_usec: int
    total_usec: int


@dataclass(frozen=True)
class Cpu:
    """One CPU health sample of a VM (module docstring)."""

    probe: str
    busy_ratio: float | None = None
    psi_some_avg10: float | None = None
    psi_some_total_usec: int | None = None
    load1: float | None = None
    job_busy_ratio: float | None = None

    def fields(self) -> dict[str, Any]:
        """The values as fields of a `metric_sample` (`contracts/outbox/objects.json`)."""
        return {
            "cpu_busy_ratio": self.busy_ratio,
            "cpu_psi_some_avg10": self.psi_some_avg10,
            "cpu_psi_some_total_usec": self.psi_some_total_usec,
            "load1": self.load1,
            "cpu_job_busy_ratio": self.job_busy_ratio,
            "cpu_probe": self.probe,
        }


MISSING = Cpu(UNAVAILABLE)
"""The sample of a VM that did not answer (no value at all)."""


@dataclass(frozen=True)
class Reading:
    """What one answer of a VM holds before the busy share is known."""

    counters: Counters | None
    vcpus: int | None
    psi_some_avg10: float | None = None
    psi_some_total_usec: int | None = None
    load1: float | None = None


def count(value: object) -> int | None:
    """A JSON integer within the contract's range, else None."""
    return value if type(value) is int and 0 <= value <= MAX_COUNT else None


def ratio(value: object) -> float | None:
    """A finite number within 0..1, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value) if 0 <= value <= 1 else None


def percent(value: object) -> float | None:
    """A finite number within 0..100 (a PSI share as the kernel reports it) rounded to `PERCENT_DECIMALS`, else None.
    The rounding turns a forged tiny value (1e-50) into 0.0: the hub stores it in a `real` column."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return round(float(value), PERCENT_DECIMALS) if 0 <= value <= 100 else None


def load(value: object) -> float | None:
    """A finite non-negative load within `MAX_LOAD` rounded to `LOAD_DECIMALS` (the kernel prints 2), else None."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return round(float(value), LOAD_DECIMALS) if 0 <= value <= MAX_LOAD else None


def vcpus(value: object) -> int | None:
    return value if type(value) is int and 1 <= value <= MAX_VCPUS else None


def job_busy(busy: float, found: int | None) -> float | None:
    """The busy share of a work VM measured against what its jobs may use (module docstring); None without the vCPUs.
    A VM with one vCPU has no reserve and keeps its value."""
    if found is None:
        return None
    if found <= WORKVM_RESERVED_VCPUS:
        return busy
    return round(min(1.0, busy * found / (found - WORKVM_RESERVED_VCPUS)), 6)


def from_guest(vm: Mapping[str, Any] | None) -> Reading | None:
    """The CPU reading of a session VM from the `vm` object of its guest's `GET /v1/metrics` (None: no answer)."""
    if vm is None:
        return None
    busy, total = count(vm.get("cpu_usage_usec")), count(vm.get("cpu_total_usec"))
    return Reading(
        None if busy is None or total is None or busy > total else Counters(busy, total),
        None,
        percent(vm.get("cpu_psi_some_avg10")),
        count(vm.get("cpu_psi_some_total_usec")),
        load(vm.get("load1")),
    )


def _digits(text: str) -> int | None:
    return count(int(text)) if text.isascii() and text.isdigit() and len(text) <= 16 else None


def sections(text: str) -> dict[str, str]:
    """The files of the output of `WORKVM_ARGV` by path (the text after each `tail` header); text before the first
    header and a path that repeats are no file."""
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        header = _HEADER.match(line)
        if header is not None:
            current = None if header.group(1) in found else found.setdefault(header.group(1), [])
        elif current is not None:
            current.append(line)
    return {path: "\n".join(lines) for path, lines in found.items()}


def parse_psi_some(text: str) -> tuple[float | None, int | None]:
    """`avg10` (percent 0..100) and `total` (microseconds) of the `some` line of `/proc/pressure/cpu`; both None unless
    both parse."""
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        if kind != "some":
            continue
        fields = {key: value for key, _, value in (item.partition("=") for item in rest.split())}
        try:
            share = percent(float(fields.get("avg10", "")))
        except ValueError:
            share = None
        total = _digits(fields.get("total", ""))
        if share is not None and total is not None:
            return round(share, 4), total
    return None, None


def parse_stat(text: str, clock_ticks: int) -> tuple[Counters | None, int | None]:
    """The counters (aggregate `cpu` line: busy = user, nice, system, irq, softirq, steal; total adds idle and iowait)
    and the vCPUs (`cpu<N>` lines) of `/proc/stat`."""
    counters, found = None, 0
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "cpu" and len(parts) >= 9 and all(item.isdigit() and len(item) <= 16 for item in parts[1:9]):
            user, nice, system, idle, iowait, irq, softirq, steal = (int(item) for item in parts[1:9])
            busy = user + nice + system + irq + softirq + steal
            counters = Counters(busy * 1_000_000 // clock_ticks, (busy + idle + iowait) * 1_000_000 // clock_ticks)
        elif parts[0].startswith("cpu") and parts[0][3:].isdigit():
            found += 1
    return counters, vcpus(found)


def parse_proc(files: Mapping[str, str]) -> Reading:
    """The CPU reading of a work VM from the files of `WORKVM_ARGV` (`sections`)."""
    counters, found = parse_stat(files.get(STAT, ""), USER_HZ)
    some, total = parse_psi_some(files.get(PRESSURE_CPU, ""))
    first = files.get(LOADAVG, "").split(maxsplit=1)
    try:
        load1 = load(float(first[0])) if first else None
    except ValueError:
        load1 = None
    return Reading(counters, found, some, total, load1)


class Tracker:
    """The busy share of every VM from its previous counters (module docstring)."""

    def __init__(self) -> None:
        self.previous: dict[str, Counters] = {}

    def sample(self, key: str, reading: Reading | None, workvm: bool = False) -> Cpu:
        """The sample of VM `key` (a VM or work VM ID) from this round's reading (None: the VM did not answer). A round
        without an answer keeps the previous counters: the busy share needs no clock, so the next answer gives the share
        since the last one (a VM at its limit is the one whose probe times out; dropping them would hide its share).
        `workvm`: the sample also carries the share of the job limit (`job_busy`)."""
        if reading is None or reading.counters is None:
            return MISSING
        before, now = self.previous.get(key), reading.counters
        self.previous[key] = now
        busy = None
        if before is not None and now.total_usec > before.total_usec and now.busy_usec >= before.busy_usec:
            busy = ratio(round((now.busy_usec - before.busy_usec) / (now.total_usec - before.total_usec), 6))
        job = job_busy(busy, reading.vcpus) if workvm and busy is not None else None
        return Cpu(OK, busy, reading.psi_some_avg10, reading.psi_some_total_usec, reading.load1, job)

    def forget(self, keys: set[str]) -> None:
        """Drop the counters of VMs that are gone."""
        self.previous = {key: value for key, value in self.previous.items() if key in keys}
