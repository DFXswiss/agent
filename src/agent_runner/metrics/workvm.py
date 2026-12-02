"""Work VM values for the monitoring (docs/platform/spec/13-work-vm.md section 10, 08-monitoring.md section 1; KOR-29).

Every work VM in state `starting` or `running` (`runner.workvm`) is one entry per sampling round, attributed to the
session it belongs to: its own session (scope `session`), else the session that requested the task VM. The values come
from the same host probes as the workgroup VMs (`agent_runner.metrics.vm.host_values`: VZ `%cpu` and RSS, disk file
blocks, hostagent bytes) over the instances of each slot's Lima home (`limactl list` through the slot's command).
Nothing is installed or kept running in the work VM for the monitoring (ADR-059 addendum 1): its CPU health
(CPU-HEALTH, `agent_runner.metrics.cpu`) is one `tail` of three world-readable `/proc` files per round over the VM's
control channel (`cpu_health`, the shell of the job helper; ADR-059 addendum 8), concurrently for all running work VMs
and bounded by `probes.PROBE_TIMEOUT_S` (the host probes' bound), so a busy VM costs the round at most that long and is
`unavailable` for it.

With slot accounts the runner may not be able to read a slot's Lima home or its processes (homes are 0700, `lsof` sees
only the runner's own processes); the probes then answer None and the entry still carries the configured memory and
disk sizes, the state and the runtime since the VM was created (`uptime_seconds`, KONZEPT idea 46). A slot whose
listing fails is left out of the host values (`runner.metrics workvm_list_failed slot=<n> code=<code>`).

`slots` is the state of the work VM slots for the device metrics (`agent_runner_workvm_slots{state}`,
`agent_runner_workvm_requests_waiting`, `agent_runner_workvm_stopped`; ADR-059 addendum 4).

Start phases (device counters of 08-monitoring.md section 3, read from `WorkVms.start_times`): the number of VM starts
(`agent_runner_workvm_starts_total`), of those cloned on demand (`agent_runner_workvm_cold_starts_total`), and the
summed seconds of each phase (`agent_runner_workvm_start_<phase>_seconds_total`, phases `queue`, `clone`, `boot`,
`ready`), so a slow cold start can be attributed (`rate` of a phase over `rate` of the starts is its mean), and the
starts that failed (`agent_runner_workvm_start_failures_total`, HOT-42: new, stopped and pool VMs). Without the
daemon's work VMs every value is 0.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.metrics import cpu, vm
from agent_runner.metrics.cpu import Cpu
from agent_runner.metrics.probes import PROBE_TIMEOUT_S, Tools
from agent_runner.vm.lima import Instance, LimaError
from agent_runner.workvm import records
from agent_runner.workvm.jobs import Shell
from agent_runner.workvm.manager import SlotState, StartTimes
from agent_runner.workvm.service import existing

LIST_TIMEOUT_S = 10.0
MIB = 1024 * 1024
GIB = 1024 * MIB
SAMPLED_STATES = ("starting", "running")


@dataclass(frozen=True)
class WorkvmEntry:
    workvm_id: str
    session_id: str
    state: str
    cpu_ratio: float | None
    memory_bytes: int | None
    memory_limit_bytes: int
    disk_used_bytes: int | None
    disk_limit_bytes: int
    uptime_seconds: int
    net_rx_bytes: int | None
    net_tx_bytes: int | None
    cpu_reading: cpu.Reading | None = None
    """What the probe read of the CPU (`cpu_health`, CPU-HEALTH); None without an answer or while it starts."""
    probed: bool = False
    """The VM runs, so it was asked (its CPU sample is then `ok` or `unavailable`, never absent)."""
    cpu: Cpu | None = None
    """The CPU health sample the sampler made of `cpu_reading` (`cpu.Tracker`); None while it starts."""


async def slots(context: Any) -> SlotState | None:
    """The work VM slots held, free and waited for now (ADR-059 addendum 4); None without the daemon's work VMs."""
    workvms = existing(context)
    return None if workvms is None else await workvms.slot_state()


def _start_times(context: Any) -> StartTimes:
    workvms = existing(context)
    return StartTimes() if workvms is None else workvms.start_times


def starts(context: Any, _dropped: int) -> int:
    """`agent_runner_workvm_starts_total` (module docstring)."""
    return _start_times(context).starts


def cold_starts(context: Any, _dropped: int) -> int:
    """`agent_runner_workvm_cold_starts_total` (module docstring)."""
    return _start_times(context).cold


def start_failures(context: Any, _dropped: int) -> int:
    """`agent_runner_workvm_start_failures_total` (module docstring)."""
    return _start_times(context).failures


def start_seconds(phase: str) -> Callable[[Any, int], float]:
    """The reader of `agent_runner_workvm_start_<phase>_seconds_total` (module docstring)."""

    def read(context: Any, _dropped: int) -> float:
        return round(_start_times(context).seconds[phase], 3)

    return read


async def entries(context: Any, tools: Tools, at: datetime, line: Any) -> tuple[WorkvmEntry, ...]:
    """The entries of the live work VMs (module docstring); none without the daemon's work VMs."""
    workvms = existing(context)
    if workvms is None:
        return ()
    rows = await records.live(workvms.deps.db, *SAMPLED_STATES)
    if not rows:
        return ()
    instances: dict[str, Instance] = {}  # by name: in self mode every slot lists the same Lima home

    async def listing(slot: int) -> list[Instance]:
        """One slot's instances; a failing or hanging `limactl list` (bounded by `LIST_TIMEOUT_S`, all slots at
        once, so a round never takes longer) leaves that slot's host values empty."""
        try:
            return await asyncio.wait_for(asyncio.to_thread(workvms.deps.lima_for(slot).list), LIST_TIMEOUT_S)
        except LimaError as exc:
            line(f"workvm_list_failed slot={slot} code={exc.code}")
        except TimeoutError:  # the thread ends by itself
            line(f"workvm_list_failed slot={slot} code=timeout")
        return []

    slots = sorted({row.slot for row in rows})
    listings, measured = await asyncio.gather(
        asyncio.gather(*(listing(slot) for slot in slots)),
        asyncio.gather(*(cpu_health(workvms.deps.shell_for(row)) for row in rows if row.state == "running")),
    )
    for listed in listings:
        instances.update((instance.name, instance) for instance in listed)
    health = dict(zip((row.id for row in rows if row.state == "running"), measured, strict=True))
    known = {row.lima_name for row in rows}
    host = await vm.host_values(tools, [instance for name, instance in instances.items() if name in known])
    found = []
    for row in rows:
        values = host.get(row.lima_name)
        runtime = max(0, int((at - row.created_at).total_seconds()))
        found.append(
            WorkvmEntry(
                workvm_id=row.id,
                session_id=row.session_id or row.requested_by,
                state=row.state,
                cpu_ratio=None if values is None else values.cpu_ratio,
                memory_bytes=None if values is None else values.memory_bytes,
                memory_limit_bytes=row.memory_mib * MIB,
                disk_used_bytes=None if values is None else values.disk_used_bytes,
                disk_limit_bytes=row.disk_gib * GIB,
                uptime_seconds=runtime,
                net_rx_bytes=None if values is None else values.net_rx_bytes,
                net_tx_bytes=None if values is None else values.net_tx_bytes,
                cpu_reading=health.get(row.id),
                probed=row.id in health,
            )
        )
    return tuple(found)


async def cpu_health(shell: Shell) -> cpu.Reading | None:
    """The CPU health inside a running work VM (`agent_runner.metrics.cpu`): one `tail` over the VM's control channel
    within `PROBE_TIMEOUT_S`; no answer in time, a refusal or an answer outside the format is None (`unavailable`)."""
    try:
        result = await shell(cpu.WORKVM_ARGV, stdin=None, timeout=PROBE_TIMEOUT_S, limit=cpu.PROBE_LIMIT)
    except (OSError, RunnerError):
        return None
    # `tail` exits 1 when a kernel without PSI has no /proc/pressure/cpu; the other files still count
    if result.returncode not in (0, 1) or result.truncated:
        return None
    return cpu.parse_proc(cpu.sections(result.stdout.decode("ascii", errors="replace")))
