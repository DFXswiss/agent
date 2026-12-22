"""Work VM values for the monitoring (docs/platform/spec/13-work-vm.md section 10, 08-monitoring.md section 1; KOR-29).

Every work VM that is not deleted (`runner.workvm`: `starting`, `running`, `stopping`, `stopped`, `deleting`) is one
entry per sampling round, attributed to the session it belongs to: its own session (scope `session`), else the session
that requested the task VM. A stopped work VM keeps its disk, so the platform overview (`GET /v1/platform/fleet`)
lists it with its size; only a starting or running one has host values and a runtime. The values come from the same
host probes as the workgroup VMs (`agent_runner.metrics.vm.host_values`: VZ `%cpu` and physical footprint, disk file
blocks, hostagent bytes) over the instances of each slot's Lima home (`limactl list` through the slot's command). Every
entry carries the configured vCPUs, memory and disk.

Memory inside a running work VM (08-monitoring.md section 1.1): the host value says nothing about pressure, and a work
VM has no guest control process, so each round the runner reads `/proc/meminfo`, `/proc/pressure/memory` and
`/proc/vmstat` with one `cat` through `limactl shell` (`read_memory`, 2 s, all VMs at once). It reads three kernel
files and writes nothing (ADR-059 addendum 7; addendum 1 stays: nothing is installed or watched inside the VM). A VM
that does not answer has no memory values that round.

CPU inside a running work VM (CPU-HEALTH, `agent_runner.metrics.cpu`): beside the memory read, one `tail` of three
world-readable `/proc` files per round over the same control channel (`cpu_health`; ADR-059 addendum 8), concurrently
for all running work VMs and bounded by `vm.GUEST_TIMEOUT_S` like the memory read and a workgroup VM's guest read, so
a busy VM costs the round at most that long and is `unavailable` for it. These two reads are the only commands the
monitoring sampler runs in a work VM (a job's timeline is read once after the job, `agent_runner.workvm.jobmemory`).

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
starts that failed (`agent_runner_workvm_start_failures_total`, HOT-42: new, stopped and pool VMs) and the steps of
the work VM passes that failed unexpectedly (`agent_runner_workvm_step_failures_total`, `WorkVms.step_failures`).
Without the daemon's work VMs every value is 0.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.metrics import cpu, guestdisk, vm
from agent_runner.metrics.cpu import Cpu
from agent_runner.metrics.memory import Judged, VmMemory, Watch, parse_proc
from agent_runner.metrics.probes import Tools
from agent_runner.vm.lima import Instance, LimaError, blocking
from agent_runner.workvm import records, work_cap
from agent_runner.workvm.jobs import Shell
from agent_runner.workvm.manager import LOGIN_SCOPE, SlotState, StartTimes
from agent_runner.workvm.service import existing
from agent_runner.workvm.shell import DISK_OK, DiskBlocks, SlotCommand

LIST_TIMEOUT_S = 10.0
MIB = 1024 * 1024
GIB = 1024 * MIB
PROC_ARGV = ("cat", "/proc/meminfo", "/proc/pressure/memory", "/proc/vmstat")
PROC_LIMIT = 64 * 1024
SAMPLED_STATES = ("starting", "running", "stopping", "stopped", "deleting")
RUNNING_STATES = frozenset({"starting", "running"})
"""States in which a work VM runs: only these have host values and a runtime."""
ENDED = "deleted"
"""The state of the one sample of a work VM that ended (`_ended`, ADR-1836 section 4, task 01a297b9)."""
NO_ENDED_SAMPLE = (LOGIN_SCOPE,)
"""The scopes whose end is not sampled (`_ended`): a login VM runs under a login request, no hub session, so the hub
would refuse the whole metrics item (`agent_hub.outbox.handlers_metrics.session_of_workvm`, `not_found`)."""
ENDED_FIRST = timedelta(minutes=15)
"""How far the first sampling round of a process looks back for ended work VMs: the hub's grace
(`agent_hub.monitoring.read.SESSION_GRACE`), so a VM deleted just before a restart, whose last sample still keeps it in
the platform overview, is reported too; one reported twice across a restart changes nothing at the hub."""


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
    uptime_seconds: int | None
    net_rx_bytes: int | None
    net_tx_bytes: int | None
    cpus: int | None = None
    memory: Judged | None = None
    """Memory inside the work VM and its light (`agent_runner.metrics.memory`); None when it was not read."""
    cpu_reading: cpu.Reading | None = None
    """What the probe read of the CPU (`cpu_health`, CPU-HEALTH); None without an answer or while it starts."""
    probed: bool = False
    """The VM runs, so it was asked (its CPU sample is then `ok` or `unavailable`, never absent)."""
    cpu: Cpu | None = None
    """The CPU health sample the sampler made of `cpu_reading` (`cpu.Tracker`); None while it starts."""
    disk: guestdisk.Reading = guestdisk.NOT_RUNNING_READING
    """The disk inside the work VM (`agent_runner.metrics.guestdisk`, #1865): its root file system and its task volume,
    or the status that says why there is no figure."""
    disk_host_probe: str = guestdisk.HOST_NOT_RUNNING
    """The status of the host's read of its backing disk (`disk_used_bytes`, `host_disk_status`): through the slot
    wrapper `ok` or `failed`; in self mode the runner's own read's status."""
    purpose: str | None = None
    """`work`, `test_run` or `ci` by the VM's scope (`work_cap.purpose`, ADR-1836 section 4); None while the hub does
    not take it (`report_vm_purpose`), so an older hub never gets the field."""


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


def step_failures(context: Any, _dropped: int) -> int:
    """`agent_runner_workvm_step_failures_total`: steps of the work VM passes that failed (`WorkVms.step_failures`)."""
    workvms = existing(context)
    return 0 if workvms is None else workvms.step_failures


def start_seconds(phase: str) -> Callable[[Any, int], float]:
    """The reader of `agent_runner_workvm_start_<phase>_seconds_total` (module docstring)."""

    def read(context: Any, _dropped: int) -> float:
        return round(_start_times(context).seconds[phase], 3)

    return read


async def read_memory(shell: Any) -> VmMemory | None:
    """Memory inside a running work VM: `/proc/meminfo`, `/proc/pressure/memory` and `/proc/vmstat` printed by one
    `cat` (`cat` exits 1 when a kernel has no PSI file; the rest still counts), bounded by the guest probe's limit
    `vm.GUEST_TIMEOUT_S` (the read of the memory inside a VM, the same job for a work VM as for a workgroup VM); None
    when the VM does not answer in time or the output has no `MemAvailable`."""
    try:
        result = await shell(PROC_ARGV, stdin=None, timeout=vm.GUEST_TIMEOUT_S, limit=PROC_LIMIT)
    except OSError:
        return None
    if result.returncode not in (0, 1) or result.truncated:
        return None
    return parse_proc(result.stdout.decode("ascii", "replace"))


async def entries(
    context: Any, tools: Tools, at: datetime, line: Any, watch: Watch | None = None
) -> tuple[WorkvmEntry, ...]:
    """The entries of the live work VMs (module docstring); none without the daemon's work VMs. `watch` judges the
    memory inside each running work VM (`agent_runner.metrics.memory`)."""
    workvms = existing(context)
    if workvms is None:
        return ()
    named = workvms.deps.reports_purpose()
    ended = await _ended(workvms, at) if named else ()
    rows = await records.live(workvms.deps.db, *SAMPLED_STATES)
    if not rows:
        return ended
    inside: dict[str, VmMemory | None] = {}
    if watch is not None:
        measured = [row for row in rows if row.state == "running"]
        answers = await asyncio.gather(*(read_memory(workvms.deps.shell_for(row)) for row in measured))
        inside = {row.id: answer for row, answer in zip(measured, answers, strict=True)}
    instances: dict[str, Instance] = {}  # by name: in self mode every slot lists the same Lima home

    async def listing(slot: int) -> list[Instance]:
        """One slot's instances; a failing or hanging `limactl list` (bounded by `LIST_TIMEOUT_S`, all slots at
        once, so a round never takes longer) leaves that slot's host values empty."""
        try:
            return await asyncio.wait_for(blocking(workvms.deps.lima_for(slot).list), LIST_TIMEOUT_S)
        except LimaError as exc:
            line(f"workvm_list_failed slot={slot} code={exc.code}")
        except TimeoutError:  # the thread ends by itself
            line(f"workvm_list_failed slot={slot} code=timeout")
        return []

    running = [row for row in rows if row.state in RUNNING_STATES]
    slots = sorted({row.slot for row in running})
    probed = [row for row in rows if row.state == "running"]
    listings, readings, disks = await asyncio.gather(
        asyncio.gather(*(listing(slot) for slot in slots)),
        asyncio.gather(*(cpu_health(workvms.deps.shell_for(row)) for row in probed)),
        asyncio.gather(
            *(
                guestdisk.read(
                    workvms.deps.shell_for(row), running=True, timeout=vm.GUEST_TIMEOUT_S, task_expected=True
                )
                for row in probed
            )
        ),
    )
    for listed in listings:
        instances.update((instance.name, instance) for instance in listed)
    health = dict(zip((row.id for row in probed), readings, strict=True))
    guest = dict(zip((row.id for row in probed), disks, strict=True))
    known = {row.lima_name for row in running}
    host = await vm.host_values(tools, [instance for name, instance in instances.items() if name in known])
    # the disk file of every work VM, running or stopped, read as its slot account (#1865): the runner may not look
    # into a slot home (0700); in self mode the host values above read it
    found_disks = await asyncio.gather(*(slot_disk(workvms.deps.shell_for(row)) for row in rows))
    blocks = {row.id: read for row, read in zip(rows, found_disks, strict=True) if read is not None}
    found = list(ended)
    for row in rows:
        values = host.get(row.lima_name) if row.state in RUNNING_STATES else None
        runtime = max(0, int((at - row.created_at).total_seconds())) if row.state in RUNNING_STATES else None
        found.append(
            WorkvmEntry(
                workvm_id=row.id,
                session_id=row.session_id or row.requested_by,
                state=row.state,
                cpu_ratio=None if values is None else values.cpu_ratio,
                memory_bytes=None if values is None else values.memory_bytes,
                memory_limit_bytes=row.memory_mib * MIB,
                disk_used_bytes=host_disk(blocks.get(row.id), values),
                disk_limit_bytes=row.disk_gib * GIB,
                uptime_seconds=runtime,
                net_rx_bytes=None if values is None else values.net_rx_bytes,
                net_tx_bytes=None if values is None else values.net_tx_bytes,
                cpus=row.cpus,
                memory=None if watch is None else watch.judge(row.id, inside.get(row.id)),
                cpu_reading=health.get(row.id),
                probed=row.id in health,
                disk=guest.get(row.id, guestdisk.Reading(guestdisk.NOT_RUNNING)),
                disk_host_probe=host_disk_status(blocks.get(row.id), values),
                purpose=work_cap.purpose(row.scope) if named else None,
            )
        )
    return tuple(found)


DISK_READ_TIMEOUT_S = 5.0
"""The bound of one read of a work VM's disk file through its slot's wrapper (`SlotCommand.disk_blocks`)."""


async def slot_disk(shell: Any) -> DiskBlocks | None:
    """The host's read of a work VM's disk file as its slot account (`SlotCommand.disk_blocks`, #1865) - the shell's
    own slot command, so the read goes exactly where the VM's shell goes; None in self mode (no slot accounts: the
    runner reads the file itself, `metrics.vm.host_values`) or for a shell of another kind."""
    command = getattr(shell, "command", None)
    if not isinstance(command, SlotCommand) or not command.accounts:
        return None
    # the pool of the `limactl` calls, never the loop's default one (`vm.lima.blocking`)
    return await blocking(command.disk_blocks, shell.slot, shell.lima_name, DISK_READ_TIMEOUT_S)


def host_disk(read: DiskBlocks | None, values: vm.HostVm | None) -> int | None:
    """The host's figure of a work VM's disk: the slot wrapper's read where there is one, else the runner's own (self
    mode: `metrics.vm.host_values`, only of a running VM)."""
    if read is not None:
        return read.allocated_bytes
    return None if values is None else values.disk_used_bytes


def host_disk_status(read: DiskBlocks | None, values: vm.HostVm | None) -> str:
    """The status of that figure (`guestdisk.HOST_*`): `ok`; `failed` for a read the wrapper refused, an instance or
    disk that is not there, a slot without its home or a wrapper of an older installation; in self mode the runner's
    own read's status, `not_running` for a VM without host values."""
    if read is not None:
        return guestdisk.HOST_OK if read.status == DISK_OK else guestdisk.HOST_FAILED
    return guestdisk.HOST_NOT_RUNNING if values is None else values.disk_host_probe


async def _ended(workvms: Any, at: datetime) -> tuple[WorkvmEntry, ...]:
    """One entry of state `deleted` for every work VM whose deletion the runner confirmed since the previous round
    (`records.ended_since`: the row is `deleted` only once the instance is gone). For a test VM (`test.run`, scope
    `run`) or CI VM (scope `ci`) the hub so learns its purpose also when it ran between two rounds and was never
    sampled (ADR-1836 section 4); for every work VM it is the end the hub needs: its newest sample is then `deleted`,
    so the platform overview and the capacity reads drop it at once instead of listing its last `running` sample for
    15 minutes (task 01a297b9). A login VM (`NO_ENDED_SAMPLE`) gets none: its session is a login request, no hub
    session, and the hub would refuse the whole item for it. A VM that only stopped being sampled - a runner offline,
    a deletion that failed - gets no such sample and stays until the hub's grace ends. The first round of a process
    looks back `ENDED_FIRST`; a VM reported twice across a restart is kept once by the hub (`hub.metric_latest` keeps
    the newest sample, `hub.test_vm` the first row of a VM and session). A round that finds more than
    `records.ENDED_LIMIT` reports the oldest and goes on from the last one's end at the next round, so none is lost."""
    since = workvms.ended_through or at - ENDED_FIRST
    rows, cut_at = await records.ended_since(workvms.deps.db, since, NO_ENDED_SAMPLE)
    workvms.ended_through = at if cut_at is None else cut_at
    return tuple(
        WorkvmEntry(
            workvm_id=row.id,
            session_id=row.session_id or row.requested_by,
            state=ENDED,
            cpu_ratio=None,
            memory_bytes=None,
            memory_limit_bytes=row.memory_mib * MIB,
            disk_used_bytes=None,
            disk_limit_bytes=row.disk_gib * GIB,
            uptime_seconds=None,
            net_rx_bytes=None,
            net_tx_bytes=None,
            cpus=row.cpus,
            purpose=work_cap.purpose(row.scope),
        )
        for row in rows
    )


async def cpu_health(shell: Shell) -> cpu.Reading | None:
    """The CPU health inside a running work VM (`agent_runner.metrics.cpu`): one `tail` over the VM's control channel
    within the guest probe's limit `vm.GUEST_TIMEOUT_S` (like `read_memory`); no answer in time, a refusal or an answer
    outside the format is None (`unavailable`)."""
    try:
        result = await shell(cpu.WORKVM_ARGV, stdin=None, timeout=vm.GUEST_TIMEOUT_S, limit=cpu.PROBE_LIMIT)
    except (OSError, RunnerError):
        return None
    # `tail` exits 1 when a kernel without PSI has no /proc/pressure/cpu; the other files still count
    if result.returncode not in (0, 1) or result.truncated:
        return None
    return cpu.parse_proc(cpu.sections(result.stdout.decode("ascii", errors="replace")))
