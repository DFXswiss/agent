"""Memory health measured inside every VM of the runner (MEMORY-HEALTH; 08-monitoring.md section 1).

The host sees only what a VM costs the device: a Virtualization.framework guest never gives memory back to the host,
so the host side of a VM that ran for a while shows about its full size however little its programs need. Whether a
VM really runs at its memory limit shows only inside the guest:

- `MemTotal` and `MemAvailable` of `/proc/meminfo` (`mem_total_bytes`, `mem_available_bytes`; `mem_used_bytes` is
  their difference, so it never exceeds what the VM holds);
- the memory pressure of `/proc/pressure/memory` (PSI): the `avg10` of the lines `some` and `full` as a ratio
  (`mem_psi_some_avg10`, `mem_psi_full_avg10`) and their cumulative stall time in microseconds
  (`mem_psi_some_total_usec`, `mem_psi_full_total_usec`, counters);
- `oom_kill` of `/proc/vmstat` (`oom_kills_total`, the kernel's OOM kills since the VM booted: a counter that a
  restart of the VM resets, read like the other counters).

Session VMs (`runner.vm`, pool included) report the values in the guest's `GET /v1/metrics` (`from_guest`); work VMs
(`runner.workvm`) have no guest agent: the runner reads these files and those of the CPU health (`cpu.py`)
over the existing control channel of the work VM (`limactl shell`, the channel of the job helper) with one `tail -n
+1` of six files, whose headers separate them (`WORKVM_ARGV`, `sections`, `parse_proc`), bounded by the host
probes' `probes.PROBE_TIMEOUT_S` (a busy VM that answers later is `unavailable` for that round; the next round asks
again, so the sampling round never waits longer). Every value a guest sends is untrusted and checked (a count within
`MAX_COUNT`, a ratio within 0..1).

`Memory.probe` names the outcome of a sample: `ok` (MemTotal and MemAvailable measured; PSI and the OOM counter may
still be null where the kernel does not offer them or the guest is older than MEMORY-HEALTH, `_available`) or
`unavailable` (the VM did not answer in time, refused, or answered outside the format). An unavailable sample carries
no value at all: never a 0 and never the value of an earlier round.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAX_COUNT = 2**53 - 1
KIB = 1024
PROBE_LIMIT = 64 * 1024
"""Output bytes of the work VM probe at most (the six files have a few KiB together)."""
MEMINFO, PRESSURE_MEMORY, VMSTAT = "/proc/meminfo", "/proc/pressure/memory", "/proc/vmstat"
STAT, PRESSURE_CPU, LOADAVG = "/proc/stat", "/proc/pressure/cpu", "/proc/loadavg"
WORKVM_ARGV = ("tail", "-n", "+1", MEMINFO, PRESSURE_MEMORY, VMSTAT, STAT, PRESSURE_CPU, LOADAVG)
"""The work VM probe of the memory and the CPU health (CPU-HEALTH, `cpu.py`): world-readable files, no helper and no
root; `tail` prints each whole file after a header `==> <path> <==`, which keeps the two PSI files apart, and still
prints the others when a kernel without PSI has no `/proc/pressure/*` (its exit code is then 1)."""
_HEADER = re.compile(r"^==> (/proc/[a-z/]+) <==$")
OK = "ok"
UNAVAILABLE = "unavailable"
PSI_LINES = ("some", "full")


@dataclass(frozen=True)
class Memory:
    """One memory health sample of a VM (module docstring)."""

    probe: str
    used_bytes: int | None = None
    total_bytes: int | None = None
    available_bytes: int | None = None
    psi_some_avg10: float | None = None
    psi_full_avg10: float | None = None
    psi_some_total_usec: int | None = None
    psi_full_total_usec: int | None = None
    oom_kills_total: int | None = None

    def fields(self) -> dict[str, Any]:
        """The values as fields of a `metric_sample` (`contracts/outbox/objects.json`)."""
        return {
            "mem_used_bytes": self.used_bytes,
            "mem_total_bytes": self.total_bytes,
            "mem_available_bytes": self.available_bytes,
            "mem_psi_some_avg10": self.psi_some_avg10,
            "mem_psi_full_avg10": self.psi_full_avg10,
            "mem_psi_some_total_usec": self.psi_some_total_usec,
            "mem_psi_full_total_usec": self.psi_full_total_usec,
            "oom_kills_total": self.oom_kills_total,
            "mem_probe": self.probe,
        }


MISSING = Memory(UNAVAILABLE)
"""The sample of a VM that did not answer (no value at all)."""


def count(value: object) -> int | None:
    """A JSON integer within the contract's range, else None."""
    return value if type(value) is int and 0 <= value <= MAX_COUNT else None


def ratio(value: object) -> float | None:
    """A finite number within 0..1, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value) if 0 <= value <= 1 else None


def measured(total: int | None, available: int | None, **values: Any) -> Memory:
    """A sample from checked values; without both MemTotal and MemAvailable, with a MemTotal of 0 or a MemAvailable
    above MemTotal (no kernel reports that: an answer outside the format, e.g. a `/proc/meminfo` a root session
    replaced) it is `unavailable` - never a used 0 with "enough reserve"."""
    if total is None or available is None or total == 0 or available > total:
        return MISSING
    return Memory(OK, used_bytes=total - available, total_bytes=total, available_bytes=available, **values)


def _available(vm: Mapping[str, Any], total: int | None) -> int | None:
    """MemAvailable of a guest's answer. A guest older than MEMORY-HEALTH (0.31.0 and before; a workgroup VM keeps the
    guest of the image it was built from) sends no `mem_available_bytes`, but its `mem_used_bytes` is already MemTotal -
    MemAvailable measured inside it (`agent_guest.metrics`): MemAvailable is then their difference, so such a VM keeps
    its measured memory until it is rebuilt (its pressure and OOM kills stay null)."""
    available = count(vm.get("mem_available_bytes"))
    if available is not None or "mem_available_bytes" in vm:
        return available
    used = count(vm.get("mem_used_bytes"))
    return total - used if total is not None and used is not None and used <= total else None


def from_guest(vm: Mapping[str, Any] | None) -> Memory:
    """The memory health of a session VM from the `vm` object of its guest's `GET /v1/metrics` (None: no answer)."""
    if vm is None:
        return MISSING
    total = count(vm.get("mem_total_bytes"))
    return measured(
        total,
        _available(vm, total),
        psi_some_avg10=ratio(vm.get("mem_psi_some_avg10")),
        psi_full_avg10=ratio(vm.get("mem_psi_full_avg10")),
        psi_some_total_usec=count(vm.get("mem_psi_some_total_usec")),
        psi_full_total_usec=count(vm.get("mem_psi_full_total_usec")),
        oom_kills_total=count(vm.get("oom_kills_total")),
    )


def _digits(text: str) -> int | None:
    return count(int(text)) if text.isdigit() and len(text) <= 16 else None


def _psi(rest: str) -> tuple[float | None, int | None]:
    """`avg10` (as a ratio) and `total` of one PSI line; both None unless both parse."""
    fields = {key: value for key, _, value in (item.partition("=") for item in rest.split())}
    try:
        share = ratio(float(fields.get("avg10", "")) / 100)
    except ValueError:
        share = None
    total = _digits(fields.get("total", ""))
    return (share, total) if share is not None and total is not None else (None, None)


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


def parse_psi(text: str) -> dict[str, Any]:
    """`psi_<line>_avg10` and `psi_<line>_total_usec` of the lines of one PSI file."""
    found: dict[str, Any] = {}
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        if kind in PSI_LINES:
            found[f"psi_{kind}_avg10"], found[f"psi_{kind}_total_usec"] = _psi(rest)
    return found


def parse_proc(files: Mapping[str, str]) -> Memory:
    """The memory health of a work VM from the files of `WORKVM_ARGV` (`sections`)."""
    meminfo: dict[str, int | None] = {}
    for line in files.get(MEMINFO, "").splitlines():
        name, colon, rest = line.partition(":")
        parts = rest.split()
        if colon and name in ("MemTotal", "MemAvailable") and len(parts) == 2 and parts[1] == "kB":
            value = _digits(parts[0])
            meminfo[name] = None if value is None else count(value * KIB)
    found = parse_psi(files.get(PRESSURE_MEMORY, ""))
    for line in files.get(VMSTAT, "").splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "oom_kill":
            found["oom_kills_total"] = _digits(rest.strip())
    return measured(meminfo.get("MemTotal"), meminfo.get("MemAvailable"), **found)
