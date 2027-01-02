"""Parsers of the probe commands of the metric sampler (08-monitoring.md section 1, Spike A `vm-metrics.sh`).

Every parser takes the text a command printed and returns plain values; anything it does not recognise raises
`ProbeError`, which the caller turns into a failed probe (`probe_ok 0`), never into a stopped sampler. The formats are
those of macOS 27 on the runner device (fixtures under `tests/platform/runner/metrics/fixtures/`).

| Command | Parser | Result |
|---|---|---|
| `sysctl -n hw.memsize hw.ncpu kern.boottime` | `parse_sysctl` | memory bytes, CPU count, boot time (epoch seconds) |
| `top -l 2 -n 0 -s 1` | `parse_top_idle` | for the admission: idle percent of the last sample |
| `vm_stat` | `parse_vm_stat` | used bytes: anonymous - purgeable + wired + occupied by the compressor |
| `netstat -ib` | `parse_netstat` | received/transmitted bytes of the active interfaces |
| `lsof -F pn <file>...` | `parse_lsof` | the processes holding each file |
| `ps -o pid=,%cpu=,rss=,etime= -p <pids>` | `parse_ps` | `ProcessStat` per PID |
| `ps -axww -o pid=,ppid=,%cpu=,rss=,etime=,time=,comm=` | `parse_processes` | `Process` per PID, of every account |
| `top -l 1 -stats pid,mem -pid <pid> ...` | `parse_top_mem` | physical footprint bytes per PID (`phys_footprint`) |
| `nettop -P -L 1 -x -J bytes_in,bytes_out` | `parse_nettop` | received/transmitted bytes per PID |
| guest `GET /v1/metrics` | `parse_guest_metrics` | `GuestMetrics` (the guest is untrusted, 00-overview.md B4) |

`top`'s column `MEM` is the physical footprint of the process (`phys_footprint`, what `footprint` reports): the memory
the process really holds, compressed and swapped pages included, shared and reclaimable pages not. The resident set
size of `ps` counts the guest memory a VZ process has mapped and touched once, which macOS does not take back, so it
can be twice the footprint (measured: RSS 15.3 GiB, footprint 8.2 GiB for a VM of 8 GiB). `top` prints the value with
a unit (`B`, `K`, `M`, `G`, `T`, powers of 1024) and, between two samples, a trend sign (`+`, `-`), which is ignored.

`vm_stat` (ADR-953): the memory the host really uses is what macOS itself counts as used - Activity Monitor's "Memory
Used": app memory (`Anonymous pages` less `Pages purgeable`) + wired + occupied by the compressor. The file cache
(`File-backed pages`, active or inactive), free, speculative and purgeable pages are given back by the OS when a VM
needs them; `memory_pressure`'s "free percentage" counts them as free as well. Until ADR-953 the reading was
`Pages active` + wired + compressor: it counted the active file cache as used and missed inactive app memory (on a
32 GiB platform device a work VM start waited 30 minutes at 8.3 GiB free by that reading while `memory_pressure`
reported 70 % free; the gap of about 10 GiB is inferred to be the active file cache). A `vm_stat` without
`Anonymous pages` keeps that former reading.

`netstat -ib` counts only link-level rows (`<Link#n>`) of interfaces that are up (no `*` suffix), not loopback and
not tunnels (`utun`, `gif`, `stf`): tunnel traffic is counted again on the interface that carries it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner.metrics import cpu
from agent_runner.metrics.cpu import Reading
from agent_runner.metrics.memory import VmMemory

MAX_COUNT = 2**53 - 1
KIB = 1024
_BOOTTIME_RE = re.compile(r"\{\s*sec\s*=\s*(\d+),\s*usec\s*=\s*\d+\s*\}")
_IDLE_RE = re.compile(r"^CPU usage: [0-9.]+% user, [0-9.]+% sys, ([0-9.]+)% idle")
_PAGE_SIZE_RE = re.compile(r"\(page size of (\d+) bytes\)")
_VM_STAT_RE = re.compile(r'^"?([A-Za-z -]+?)"?:\s+(\d+)\.$')
_ETIME_RE = re.compile(r"^(?:(?:(\d+)-)?(\d{1,2}):)?(\d{1,2}):(\d{2})$")
_CPU_TIME_RE = re.compile(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d{2}(?:[.,]\d+)?)$")
_NETTOP_RE = re.compile(r"^.+\.(\d+),(\d+),(\d+),?$")
_MEM_RE = re.compile(r"^(\d+(?:\.\d+)?)([BKMGT]?)[+-]?$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TUNNEL_PREFIXES = ("lo", "utun", "gif", "stf")
SESSION_STATES = frozenset(
    {
        "requested",
        "vm_assigning",
        "vm_ready",
        "sandbox_ready",
        "agent_starting",
        "prompt_delivering",
        "working",
        "idle",
        "suspended",
        "resuming",
        "stopping",
        "stopped",
        "failed",
    }
)
VM_FIELDS = (
    "cpu_usage_usec",
    "mem_used_bytes",
    "mem_total_bytes",
    "disk_used_bytes",
    "disk_total_bytes",
    "net_rx_bytes",
    "net_tx_bytes",
    "uptime_seconds",
)
VM_CPU_COUNTS = ("cpu_total_usec", "cpu_psi_some_total_usec")
VM_CPU_PERCENTS = ("cpu_psi_some_avg10",)
"""The optional CPU health of the guest's `vm` object (CPU-HEALTH): an older guest sends none of them, a value outside
the contract refuses the whole answer like any other."""
SESSION_COUNTS = (
    "cpu_usage_usec",
    "mem_current_bytes",
    "tasks_current",
    "io_read_bytes",
    "io_write_bytes",
    "workspace_bytes",
)
SESSION_OPTIONAL = (
    "oom_kills",
    "hook_denies",
    "hook_errors",
    "sandbox_denials",
    "egress_denied",
    "model_input_tokens",
    "model_output_tokens",
    "model_request_bytes",
    "model_response_bytes",
)


class ProbeError(ValueError):
    """The output of a probe is not what the parser knows."""


def _int(text: str) -> int:
    if not text.isdigit():
        raise ProbeError("not a number")
    return int(text)


def parse_sysctl(text: str) -> tuple[int, int, int]:
    """`(memsize, ncpu, boottime)` from the three lines of `sysctl -n hw.memsize hw.ncpu kern.boottime`."""
    lines = text.splitlines()
    if len(lines) != 3:
        raise ProbeError("sysctl")
    match = _BOOTTIME_RE.match(lines[2].strip())
    if match is None:
        raise ProbeError("kern.boottime")
    memsize, ncpu = _int(lines[0].strip()), _int(lines[1].strip())
    if ncpu == 0:
        raise ProbeError("hw.ncpu")
    return memsize, ncpu, int(match.group(1))


def parse_top_idle(text: str) -> float:
    """Idle percent of the last `CPU usage` line (`top -l 2`: the first sample counts since boot)."""
    found = [match.group(1) for line in text.splitlines() if (match := _IDLE_RE.match(line.strip()))]
    if not found:
        raise ProbeError("top")
    idle = float(found[-1])
    if not 0 <= idle <= 100:
        raise ProbeError("top")
    return idle


def parse_vm_stat(text: str) -> int:
    lines = text.splitlines()
    size = _PAGE_SIZE_RE.search(lines[0]) if lines else None
    if size is None:
        raise ProbeError("vm_stat")
    pages: dict[str, int] = {}
    for line in lines[1:]:
        match = _VM_STAT_RE.match(line.strip())
        if match is not None:
            pages[match.group(1)] = int(match.group(2))
    try:
        held = pages["Pages wired down"] + pages["Pages occupied by compressor"]
        if "Anonymous pages" in pages:  # the app memory of Activity Monitor: anonymous less purgeable (ADR-953)
            used = held + max(pages["Anonymous pages"] - pages.get("Pages purgeable", 0), 0)
        else:  # a `vm_stat` without the line (before macOS 10.9): the former reading
            used = held + pages["Pages active"]
    except KeyError:
        raise ProbeError("vm_stat") from None
    return used * int(size.group(1))


def parse_netstat(text: str) -> tuple[int, int]:
    lines = text.splitlines()
    if not lines or not lines[0].split()[:1] == ["Name"]:
        raise ProbeError("netstat")
    received = transmitted = 0
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 10 or not parts[2].startswith("<Link#"):
            continue
        name = parts[0]
        if name.endswith("*") or name.startswith(TUNNEL_PREFIXES):
            continue
        _ipkts, _ierrs, ibytes, _opkts, _oerrs, obytes, _coll = (_int(item) for item in parts[-7:])
        received += ibytes
        transmitted += obytes
    return received, transmitted


def parse_lsof(text: str) -> dict[str, list[int]]:
    """`{file: [pid, ...]}` from `lsof -F pn` output (`p<pid>` starts a process, `n<name>` names a file)."""
    holders: dict[str, list[int]] = {}
    pid: int | None = None
    for line in text.splitlines():
        if line.startswith("p"):
            pid = _int(line[1:])
        elif line.startswith("n"):
            if pid is None:
                raise ProbeError("lsof")
            holders.setdefault(line[1:], []).append(pid)
    return holders


def parse_etime(text: str) -> int:
    """Seconds of a `ps` elapsed time `[[dd-]hh:]mm:ss`."""
    match = _ETIME_RE.match(text)
    if match is None:
        raise ProbeError("etime")
    days, hours, minutes, seconds = (int(group) if group else 0 for group in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


@dataclass(frozen=True)
class ProcessStat:
    cpu_percent: float
    rss_bytes: int
    etime_seconds: int


def parse_ps(text: str) -> dict[int, ProcessStat]:
    found: dict[int, ProcessStat] = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 4:
            raise ProbeError("ps")
        try:
            cpu = float(parts[1])
        except ValueError:
            raise ProbeError("ps") from None
        if not 0 <= cpu < math.inf:
            raise ProbeError("ps")
        found[_int(parts[0])] = ProcessStat(cpu, _int(parts[2]) * KIB, parse_etime(parts[3]))
    return found


def parse_cpu_time(text: str) -> float:
    """Seconds of a `ps` CPU time: `minutes:seconds.hundredths` (macOS) or `[dd-]hh:mm:ss` (Linux)."""
    match = _CPU_TIME_RE.match(text)
    if match is None:
        raise ProbeError("time")
    days, hours, minutes, seconds = (float(group.replace(",", ".")) if group else 0.0 for group in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


@dataclass(frozen=True)
class Process:
    parent: int
    stat: ProcessStat | None
    cpu_seconds: float | None
    """CPU time since the process began; None, like `stat`, when the kernel gave no time for it."""
    command: str


def parse_processes(text: str) -> dict[int, Process]:
    """Every process of `ps -axww -o pid=,ppid=,%cpu=,rss=,etime=,time=,comm=`. A process for which the kernel gives
    no time (`-`) is there without values; any other unknown line refuses the whole output. Only a line feed ends a
    line: a name may hold the other characters `str.splitlines` takes for an end."""
    found: dict[int, Process] = {}
    for line in text.split("\n"):
        parts = line.split(None, 6)
        if not parts:
            continue
        if len(parts) < 6:
            raise ProbeError("ps")
        parent, command = _int(parts[1]), parts[6].rstrip() if len(parts) > 6 else ""
        if "-" in (parts[4], parts[5]):
            found[_int(parts[0])] = Process(parent, None, None, command)
            continue
        [(pid, stat)] = parse_ps(" ".join((parts[0], *parts[2:5]))).items()
        found[pid] = Process(parent, stat, parse_cpu_time(parts[5]), command)
    if not found:
        raise ProbeError("ps")
    return found


_MEM_UNITS = {"": 1, "B": 1, "K": KIB, "M": KIB**2, "G": KIB**3, "T": KIB**4}


def parse_top_mem(text: str) -> dict[int, int]:
    """`{pid: footprint bytes}` from `top -l 1 -stats pid,mem -pid ...` (the rows below the `PID MEM` header)."""
    lines = text.splitlines()
    header = next((index for index, line in enumerate(lines) if line.split() == ["PID", "MEM"]), None)
    if header is None:
        raise ProbeError("top")
    found: dict[int, int] = {}
    for line in lines[header + 1 :]:
        parts = line.split()
        if not parts:
            continue
        match = _MEM_RE.match(parts[1]) if len(parts) == 2 else None
        if match is None:
            raise ProbeError("top")
        found[_int(parts[0])] = int(float(match.group(1)) * _MEM_UNITS[match.group(2)])
    return found


def parse_nettop(text: str) -> dict[int, tuple[int, int]]:
    """`{pid: (bytes_in, bytes_out)}` from `nettop -P -L 1 -x -J bytes_in,bytes_out` (header line first)."""
    lines = text.splitlines()
    if not lines or lines[0].strip().strip(",") != "bytes_in,bytes_out":
        raise ProbeError("nettop")
    found: dict[int, tuple[int, int]] = {}
    for line in lines[1:]:
        match = _NETTOP_RE.match(line.strip())
        if match is None:
            continue
        pid, received, sent = (int(group) for group in match.groups())
        found[pid] = (received, sent)
    return found


# -- guest -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GuestSession:
    session_id: str
    state: str
    values: Mapping[str, int | None]


GUEST_SERVICES = ("control", "api")
"""The guest services whose memory `GET /v1/metrics` may report (`services`, HOT-55)."""


@dataclass(frozen=True)
class GuestService:
    rss_bytes: int
    threads: int


@dataclass(frozen=True)
class GuestMetrics:
    vm: Mapping[str, int]
    load1: float
    sessions: tuple[GuestSession, ...]
    memory: VmMemory | None = None
    """Memory inside the VM (`agent_runner.metrics.memory`); its optional parts None when the guest omits them."""
    services: Mapping[str, GuestService] = field(default_factory=dict)
    """Memory of the guest services (HOT-55); empty for a guest image that does not report it."""
    cpu: Reading | None = None
    """The VM's CPU reading (CPU-HEALTH, `cpu.from_guest`); its counters are None from a guest that does not send
    them."""


def _services(value: object) -> dict[str, GuestService]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not set(value) <= set(GUEST_SERVICES):
        raise ProbeError("guest")
    found: dict[str, GuestService] = {}
    for name, item in value.items():
        if not isinstance(item, dict) or set(item) != {"rss_bytes", "threads"}:
            raise ProbeError("guest")
        found[name] = GuestService(_count(item["rss_bytes"]), _count(item["threads"]))
    return found


def _count(value: object) -> int:
    if type(value) is not int or not 0 <= value <= MAX_COUNT:
        raise ProbeError("guest")
    return value


def _session(item: object) -> GuestSession:
    if not isinstance(item, dict):
        raise ProbeError("guest")
    session_id, state = item.get("session_id"), item.get("state")
    if not isinstance(session_id, str) or not _UUID_RE.fullmatch(session_id) or state not in SESSION_STATES:
        raise ProbeError("guest")
    values: dict[str, int | None] = {name: _count(item.get(name)) for name in SESSION_COUNTS}
    limit = item.get("mem_max_bytes")
    values["mem_max_bytes"] = None if limit is None else _count(limit)
    for name in SESSION_OPTIONAL:
        values[name] = None if item.get(name) is None else _count(item.get(name))
    return GuestSession(session_id, str(state), values)


def parse_guest_metrics(data: Mapping[str, Any]) -> GuestMetrics:
    """The checked answer of `GET /v1/metrics`; any value outside the contract refuses the whole answer."""
    vm, sessions = data.get("vm"), data.get("sessions")
    if not isinstance(vm, dict) or not isinstance(sessions, list):
        raise ProbeError("guest")
    load = vm.get("load1")
    if not isinstance(load, int | float) or isinstance(load, bool) or not 0 <= load < math.inf:
        raise ProbeError("guest")
    parsed = tuple(_session(item) for item in sessions)
    if len({item.session_id for item in parsed}) != len(parsed):
        raise ProbeError("guest")
    for name in VM_CPU_COUNTS:
        if name in vm:
            _count(vm[name])
    for name in VM_CPU_PERCENTS:
        if name in vm and cpu.percent(vm[name]) is None:
            raise ProbeError("guest")
    values = {name: _count(vm.get(name)) for name in VM_FIELDS}
    services = _services(data.get("services"))
    return GuestMetrics(values, float(load), parsed, _guest_memory(vm, values), services, cpu=cpu.from_guest(vm))


def _optional_count(vm: Mapping[str, Any], name: str) -> int | None:
    return None if vm.get(name) is None else _count(vm.get(name))


def _optional_percent(vm: Mapping[str, Any], name: str) -> float | None:
    value = vm.get(name)
    if value is None:
        return None
    if not isinstance(value, int | float) or isinstance(value, bool) or not 0 <= value <= 100:
        raise ProbeError("guest")
    return round(float(value), 4)


def _guest_memory(vm: Mapping[str, Any], values: Mapping[str, int]) -> VmMemory:
    """Memory inside the VM: `MemAvailable` is `mem_total_bytes - mem_used_bytes` (`agent_guest.metrics`)."""
    total = values["mem_total_bytes"]
    return VmMemory(
        total_bytes=total,
        available_bytes=max(total - values["mem_used_bytes"], 0),
        free_bytes=_optional_count(vm, "mem_free_bytes"),
        swap_total_bytes=_optional_count(vm, "swap_total_bytes"),
        psi_some_avg10=_optional_percent(vm, "mem_psi_some_avg10"),
        psi_some_avg60=_optional_percent(vm, "mem_psi_some_avg60"),
        psi_full_avg10=_optional_percent(vm, "mem_psi_full_avg10"),
        psi_full_avg60=_optional_percent(vm, "mem_psi_full_avg60"),
        oom_kills=_optional_count(vm, "oom_kills"),
        swap_used_bytes=_optional_count(vm, "swap_used_bytes"),
    )


def pids_text(pids: Sequence[int]) -> str:
    return ",".join(str(pid) for pid in sorted(set(pids)))
