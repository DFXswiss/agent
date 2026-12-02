"""Work VM values for the monitoring (docs/platform/spec/13-work-vm.md section 10, 08-monitoring.md section 1; KOR-29).

Every work VM in state `starting` or `running` (`runner.workvm`) is one entry per sampling round, attributed to the
session it belongs to: its own session (scope `session`), else the session that requested the task VM. The values come
from the same host probes as the workgroup VMs (`agent_runner.metrics.vm.host_values`: VZ `%cpu` and RSS, disk file
blocks, hostagent bytes) over the instances of each slot's Lima home (`limactl list` through the slot's command).
Nothing is installed or kept running in the work VM for the monitoring (ADR-059 addendum 1): its memory and CPU health
(MEMORY-HEALTH, CPU-HEALTH; `agent_runner.metrics.memory`, `cpu`) is one `tail` of six world-readable `/proc` files per
round over the VM's control channel (`guest_health`, the shell of the job helper), concurrently for all running work
VMs and bounded by `probes.PROBE_TIMEOUT_S` (the host probes' bound), so a busy VM costs the round at most that long
and is `unavailable` for it. This is the only memory figure of a work VM: `mem_used_bytes` is MemTotal - MemAvailable
inside the VM.

With slot accounts the runner may not be able to read a slot's Lima home or its processes (homes are 0700, `lsof` sees
only the runner's own processes); the sampler then takes the host RAM and cores of the slot account's VZ process from
the device load (`agent_runner.metrics.load`, DEVICE-LOAD), and without it the entry still carries the configured
memory and disk sizes, the state and the runtime since the VM was created (`uptime_seconds`, KONZEPT idea 46). A slot
whose listing fails is left out of the host values (`runner.metrics workvm_list_failed slot=<n> code=<code>`).

The warm pool's VMs (`runner.workvm_pool`, HOT-42) run but belong to no session and run nothing: they are no entry (a
`workvm` sample names its session) and are not asked inside; `survey` lists their slots as well and hands their VZ
processes to the device load (`Survey.pool_pids`), so their host RAM and cores count as `workvm`, not as `system`
(with slot accounts the account already says so).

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
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.metrics import cpu, memory, vm
from agent_runner.metrics.cpu import Cpu
from agent_runner.metrics.memory import MISSING, Memory
from agent_runner.metrics.probes import PROBE_TIMEOUT_S, Tools
from agent_runner.vm.lima import Instance, LimaError
from agent_runner.workvm import records
from agent_runner.workvm.jobs import Shell
from agent_runner.workvm.manager import BROWSER_SCOPE, CI_SCOPE, LOGIN_SCOPE, RUN_SCOPE, Run, SlotState, StartTimes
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
    memory: Memory | None = None
    """Memory health inside the work VM (`guest_health`, MEMORY-HEALTH) for a running work VM; None while it starts."""
    cpu_reading: cpu.Reading | None = None
    """What the probe read of the CPU (`guest_health`, CPU-HEALTH); None without an answer or while it starts."""
    probed: bool = False
    """The VM runs, so it was asked (its CPU sample is then `ok` or `unavailable`, never absent)."""
    cpu: Cpu | None = None
    """The CPU health sample the sampler made of `cpu_reading` (`cpu.Tracker`); None while it starts."""
    slot: int | None = None
    """The work VM slot (its slot account's VZ process carries the host values of the device load, DEVICE-LOAD)."""
    vz_pid: int | None = None
    """The VZ process the host probes found for the VM's disk (self mode), else None."""
    job_id: str | None = None
    """The newest running command of `workvm_exec` in the VM (`j-…`, the device load page), else None."""
    job_kind: str | None = None
    """What runs: `exec` or `browse` (a command), `test` (a test run's VM), `ci` (a CI check's VM), `unknown` (not
    known as a job, `current_job`); None: nothing."""
    job_started_at: datetime | None = None
    """Since when it runs (the command's start, else the VM's creation for a test run or CI VM)."""


JOB_SCOPES = {RUN_SCOPE: "test", CI_SCOPE: "ci"}
"""Work VMs that exist for one job: their job is the VM itself."""
UNKNOWN_JOB = "unknown"
"""`job_kind` of a VM whose work the runner does not know as a job (`current_job`): the device load page shows
"unavailable", never "nothing runs"."""
UNKNOWN_SCOPES = frozenset({BROWSER_SCOPE, LOGIN_SCOPE})
"""VMs whose work is no job of `runs`: the platform browser's recorded Chromium and a login flow run in them as long as
they live, so what runs in them is `unknown`, never "nothing"."""


def current_job(
    row: Any, runs: Mapping[str, Run], unsure: Collection[str] = ()
) -> tuple[str | None, str | None, datetime | None]:
    """`(job_id, kind, started_at)` of what runs in the work VM now (`WorkvmEntry.job_*`): the newest run this daemon
    started in it; `unknown` for a VM taken up after a restart while a command of the old daemon may still run in it
    (`WorkVms.unsure`) and for a browser or login VM (`UNKNOWN_SCOPES`), never "nothing"; a run's own command ends
    `runs` once its final state was read (`_record`, at the latest by the next idle pass)."""
    running = [(run.started_at, job_id, run) for job_id, run in runs.items() if run.workvm_id == row.id]
    if running:
        started, job_id, run = max(running, key=lambda item: (item[0], item[1]))
        return job_id, run.kind, started
    if row.id in unsure or row.scope in UNKNOWN_SCOPES:
        return None, UNKNOWN_JOB, None
    kind = JOB_SCOPES.get(row.scope)
    return (None, kind, row.created_at) if kind is not None else (None, None, None)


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


@dataclass(frozen=True)
class Survey:
    """The work VMs of one sampling round: the entries of the live ones and the VZ processes of the warm pool."""

    entries: tuple[WorkvmEntry, ...] = ()
    pool_pids: frozenset[int] = frozenset()
    """The VZ processes the host probes found for the warm pool's VMs (`runner.workvm_pool`, self mode)."""


async def entries(context: Any, tools: Tools, at: datetime, line: Any) -> tuple[WorkvmEntry, ...]:
    """The entries of the live work VMs (module docstring); none without the daemon's work VMs."""
    return (await survey(context, tools, at, line)).entries


async def survey(context: Any, tools: Tools, at: datetime, line: Any) -> Survey:
    """The entries of the live work VMs and the VZ processes of the warm pool (module docstring)."""
    workvms = existing(context)
    if workvms is None:
        return Survey()
    rows = await records.live(workvms.deps.db, *SAMPLED_STATES)
    pooled = await records.pool(workvms.deps.db)
    if not rows and not pooled:
        return Survey()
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

    slots = sorted({row.slot for row in rows} | {entry.slot for entry in pooled})
    listings, measured = await asyncio.gather(
        asyncio.gather(*(listing(slot) for slot in slots)),
        asyncio.gather(*(guest_health(workvms.deps.shell_for(row)) for row in rows if row.state == "running")),
    )
    for listed in listings:
        instances.update((instance.name, instance) for instance in listed)
    health = dict(zip((row.id for row in rows if row.state == "running"), measured, strict=True))
    nothing: tuple[Memory | None, cpu.Reading | None] = (None, None)
    known = {row.lima_name for row in rows} | {entry.lima_name for entry in pooled}
    host = await vm.host_values(tools, [instance for name, instance in instances.items() if name in known])
    pool_pids = frozenset(
        pid for entry in pooled if (pid := getattr(host.get(entry.lima_name), "vz_pid", None)) is not None
    )
    found = []
    for row in rows:
        values = host.get(row.lima_name)
        runtime = max(0, int((at - row.created_at).total_seconds()))
        job_id, job_kind, job_started_at = current_job(row, workvms.runs, workvms.unsure)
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
                memory=health.get(row.id, nothing)[0],
                cpu_reading=health.get(row.id, nothing)[1],
                probed=row.id in health,
                slot=row.slot,
                vz_pid=None if values is None else values.vz_pid,
                job_id=job_id,
                job_kind=job_kind,
                job_started_at=job_started_at,
            )
        )
    return Survey(tuple(found), pool_pids)


async def guest_health(shell: Shell) -> tuple[Memory, cpu.Reading | None]:
    """The memory and CPU health inside a running work VM (`agent_runner.metrics.memory`, `cpu`): one `tail` over the
    VM's control channel within `PROBE_TIMEOUT_S`; no answer in time, a refusal or an answer outside the format is
    `unavailable` (memory `MISSING`, CPU reading None)."""
    try:
        result = await shell(memory.WORKVM_ARGV, stdin=None, timeout=PROBE_TIMEOUT_S, limit=memory.PROBE_LIMIT)
    except (OSError, RunnerError):
        return MISSING, None
    # `tail` exits 1 when a kernel without PSI has no /proc/pressure/*; the other files still count
    if result.returncode not in (0, 1) or result.truncated:
        return MISSING, None
    files = memory.sections(result.stdout.decode("ascii", errors="replace"))
    return memory.parse_proc(files), cpu.parse_proc(files)
