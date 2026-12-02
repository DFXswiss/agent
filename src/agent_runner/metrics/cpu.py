"""CPU health measured inside every VM of the runner (CPU-HEALTH; 08-monitoring.md section 1).

The host sees what a VM's process costs the device's cores; whether the VM itself runs at its CPU limit shows only
inside the guest, with the same rules as the memory health (`memory.py`):

- the busy share of the guest's vCPUs (`cpu_busy_ratio`, 0..1): the busy time of all CPUs divided by their whole time
  (busy, idle and iowait) between two samples of `/proc/stat`, so neither clock is trusted; the first sample after the
  runner started (or after the VM restarted: the counters fell) has no previous one and carries null - never 0; a
  round the VM did not answer keeps the previous counters, so the next answer gives the share since the last one;
- the CPU pressure of `/proc/pressure/cpu` (PSI line `some`: `cpu_psi_some_avg10` as a ratio, the stall time
  `cpu_psi_some_total_usec` as a counter);
- the 1-minute load (`load1`, `/proc/loadavg`) and the vCPUs (`vcpus`, the `cpu<N>` lines of `/proc/stat`).

Session VMs report the values in the guest's `GET /v1/metrics` (`from_guest`); work VMs answer the probe of
`memory.WORKVM_ARGV` (`parse_proc`). `Cpu.probe` is `ok` (the counters and vCPUs were measured) or `unavailable` (no
answer in time, a refusal, an answer outside the format, an older guest): an unavailable sample carries no value at all.
`Tracker` keeps the counters of the previous sample per VM to compute the busy share.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.metrics import memory
from agent_runner.metrics.memory import OK, UNAVAILABLE, count, ratio

USER_HZ = 100
"""The unit of `/proc/stat` inside a Linux guest (`USER_HZ`, 100 on every architecture Lima runs)."""
MAX_VCPUS = 1024
"""vCPUs of one VM at most (the guest contract's bound of `cpu_count`)."""
MAX_LOAD = 1_000_000.0
"""A larger 1-minute load is no measurement."""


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
    vcpus: int | None = None

    def fields(self) -> dict[str, Any]:
        """The values as fields of a `metric_sample` (`contracts/outbox/objects.json`)."""
        return {
            "cpu_busy_ratio": self.busy_ratio,
            "cpu_psi_some_avg10": self.psi_some_avg10,
            "cpu_psi_some_total_usec": self.psi_some_total_usec,
            "load1": self.load1,
            "vcpus": self.vcpus,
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


def load(value: object) -> float | None:
    """A finite non-negative load within `MAX_LOAD`, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value) if 0 <= value <= MAX_LOAD else None


def vcpus(value: object) -> int | None:
    return value if type(value) is int and 1 <= value <= MAX_VCPUS else None


def from_guest(vm: Mapping[str, Any] | None) -> Reading | None:
    """The CPU reading of a session VM from the `vm` object of its guest's `GET /v1/metrics` (None: no answer)."""
    if vm is None:
        return None
    busy, total = count(vm.get("cpu_usage_usec")), count(vm.get("cpu_total_usec"))
    return Reading(
        None if busy is None or total is None or busy > total else Counters(busy, total),
        vcpus(vm.get("cpu_count")),
        ratio(vm.get("cpu_psi_some_avg10")),
        count(vm.get("cpu_psi_some_total_usec")),
        load(vm.get("load1")),
    )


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
    """The CPU reading of a work VM from the files of `memory.WORKVM_ARGV` (`memory.sections`)."""
    counters, found = parse_stat(files.get(memory.STAT, ""), USER_HZ)
    psi = memory.parse_psi(files.get(memory.PRESSURE_CPU, ""))
    first = files.get(memory.LOADAVG, "").split(maxsplit=1)
    try:
        load1 = load(float(first[0])) if first else None
    except ValueError:
        load1 = None
    return Reading(counters, found, psi.get("psi_some_avg10"), psi.get("psi_some_total_usec"), load1)


class Tracker:
    """The busy share of every VM from its previous counters (module docstring)."""

    def __init__(self) -> None:
        self.previous: dict[str, Counters] = {}

    def sample(self, key: str, reading: Reading | None) -> Cpu:
        """The sample of VM `key` (a VM or work VM ID) from this round's reading (None: the VM did not answer). A round
        without an answer keeps the previous counters: the busy share needs no clock, so the next answer gives the share
        since the last one (a VM at its limit is the one whose probe times out; dropping them would hide its share)."""
        if reading is None or reading.counters is None or reading.vcpus is None:
            return MISSING
        before, now = self.previous.get(key), reading.counters
        self.previous[key] = now
        busy = None
        if before is not None and now.total_usec > before.total_usec and now.busy_usec >= before.busy_usec:
            busy = ratio(round((now.busy_usec - before.busy_usec) / (now.total_usec - before.total_usec), 6))
        return Cpu(OK, busy, reading.psi_some_avg10, reading.psi_some_total_usec, reading.load1, reading.vcpus)

    def forget(self, keys: set[str]) -> None:
        """Drop the counters of VMs that are gone."""
        self.previous = {key: value for key, value in self.previous.items() if key in keys}
