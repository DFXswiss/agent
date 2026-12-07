"""The one admission of the device for every kind of VM (05-runner.md section 3.8, 16-ci-runners.md section 6.6).

Every VM a device starts passes this admission: workgroup VMs with their sessions (`SESSION`), work, browser and test
VMs (`WORK`), and later the CI VMs of 16-ci-runners.md (`CI`), which plug into it without a second mechanism. It
admits only what is physically free - RAM above the host's base need (4 GiB measured, or `MEMORY_RESERVE_MIB`), each
VM with its host share (`vm.capacity.vm_footprint_mib`), the host's CPU load (about 1-2 cores stay free, or
`CPU_LOAD_MAX_PERCENT`), disk, at most `MACOS_VMS_MAX` macOS VMs per Mac - in one transaction: `lock` is held from the
check to the claim (the row in the store, or `pending` while a workgroup VM is being cloned), by every area.

There is no fixed number and no fixed share for any kind, CI included (decision of the client, 2026-11-26: "wenn es
nur ci runnerbedarf gibt, dann darf es auch 100% sein ... immer der von dem es am wenigsten aktive gibt"): a kind
alone on a device may fill it. When requests of several kinds compete, **the kind with the fewest active instances on
this device goes first**, on a tie the older request (`Ticket.since`). Active instances per kind come from the areas
(`counters`: the workgroup VMs that hold a slot, the work VMs that are not stopped). A request waits with a `Ticket`
(`waits`); a session the device refused for lack of capacity keeps a hold (`refused`, at most `REFUSAL_HOLD_S`, its age
from the first refusal) until the hub's next attempt starts here, or a placement of the task ends with a VM without a
new one (a stay on a VM without room, the older-golden fallback: no next attempt follows; `vm.lifecycle.ensure_vm`)
(`started`). A new request may start only with the
RAM that the waiting requests ahead of it leave (`ahead_mib`; reason `turn`), so freed room goes to them first. Within
one kind its own queue keeps the order (work VMs: FIFO); requests of one kind that carry a `group` (CI: the GitHub
organisation and class) follow the same rule between the groups (`counters` keyed by the group).

A VM that has no other device to go to (a work VM of a session running here, `Demand.booting`) is refused for the CPU
only while another start of its kind boots: on a busy host the starts go one after the other at the pace of the host,
never all waiting until the 1-minute load average has fallen (owner, 2026-12-03: after a restart the queue stood for up
to six minutes). `queued_mib` is the RAM of the work and CI VMs waiting here, `queued` their number; the heartbeat
reports both beside `memory_free_mib`, and the hub leaves that RAM out of the device's free RAM, so it places new
sessions on another device while this one has a queue, and names the queue as the reason when it is what is short.

Running work is never ended by the admission. The verdict names the first reason that refuses (`cpu`, `memory`,
`disk`, `macos`, `turn`); the caller waits in its queue or answers `capacity_exhausted` (the hub places the session on
another device where it fits). The waiting requests are mirrored in `runner.workvm_wait` with their kind for
`agent-runner status` (`mirror`, display only).

**The VM start queue for the hub** (VM-QUEUE, 08-monitoring.md section 4.2): every waiting request and every hold
carries the task it starts for (`Ticket.task_id`: the work VM's task, or the task whose session start was refused -
`requesting` names it for the session area), the size it asked for (`memory_mib`, `cpus`) and the reason of its last
refusal (`Ticket.reason`, one of `REASONS` - the reasons of the verdict, never a reason of its own; None before the
first look and while nothing the admission judges holds it back). `report` gives them, oldest first, with the device
sample. A session hold is one per kind and task (`hold`): it keeps the age of the task's first refusal and its newest
reason, and the report marks it as a hold - the hub places that session's next attempt, here or on another device, so
the hold ends with the next start of the task here or after `REFUSAL_HOLD_S`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import format_time
from agent_runner.vm.capacity import cpu_load_per_core, host_cpu_ratio

SESSION = "session"
WORK = "work"
CI = "ci"
KINDS = (SESSION, WORK, CI)
CPU = "cpu"
MEMORY = "memory"
DISK = "disk"
MACOS = "macos"
TURN = "turn"
REASONS = (CPU, MEMORY, DISK, MACOS, TURN)
"""The reasons a verdict names (module docstring); the one list the start queue reports (VM-QUEUE)."""
MACOS_VMS_MAX = 2
"""Apple allows at most two macOS VMs per Mac (macOS licence, Virtualization.framework)."""
REFUSAL_HOLD_S = 120.0
"""How long a session refused for lack of capacity keeps its place (the hub retries it)."""
REPORT_MAX = 100
"""The waiting requests `report` lists (the oldest); `counts` still counts every one."""
ATTRIBUTE = "_admission"

_TASK: ContextVar[str | None] = ContextVar("admission_task", default=None)
"""The task whose VM start the current asyncio task requests (`requesting`), for the holds of `refused`."""


@contextlib.contextmanager
def requesting(task_id: str | None) -> Iterator[None]:
    """Name the task whose VM start runs inside: a hold `refused` creates meanwhile carries it (VM-QUEUE)."""
    token = _TASK.set(task_id)
    try:
        yield
    finally:
        _TASK.reset(token)


def known_reason(reason: str | None) -> str | None:
    """`reason` when it is one of `REASONS`, else None (a failure that is not a verdict of the admission)."""
    return reason if reason in REASONS else None


@dataclass(frozen=True)
class Demand:
    """What one new VM needs; `group` orders requests within a kind (CI: organisation and class)."""

    kind: str
    memory_mib: int
    disk_gib: int = 0
    macos: bool = False
    group: str | None = None
    booting: int | None = None
    """The starts of the work VM queue booting on this device now (every kind it serves, CI and stopped VMs included:
    on the safe side), for a VM that has no other device to go to (a work VM: its
    session runs here); None: a busy CPU refuses it (the hub places a refused session on another device). With a number
    a CPU over its bound refuses it only while another start boots: the starts go one after the other at the pace of
    the real host instead of all waiting until the 1-minute load has fallen (owner, 2026-12-03)."""


@dataclass(frozen=True)
class Device:
    """What the device has, measured by the caller inside the transaction."""

    free_mib: int
    """RAM above the host reserve that no VM holds (and no admitted VM in flight)."""
    disk_free_gib: int | None = None
    """Disk left for VMs (None: not bounded)."""
    macos_vms: int = 0


@dataclass(frozen=True)
class Verdict:
    admitted: bool
    reason: str | None = None


@dataclass
class Ticket:
    """A request that waits: its kind, the RAM it needs and since when it waits (the clock of the admission)."""

    kind: str
    memory_mib: int
    since: float
    group: str | None = None
    ticket: str = field(default_factory=lambda: secrets.token_hex(8))
    until: float | None = None
    """A hold (a refused session): it ends then unless the next attempt comes back."""
    task_id: str | None = None
    """The task the VM is for (VM-QUEUE); None when unknown (a login VM, a warm pool entry)."""
    cpus: int | None = None
    """The vCPUs the VM asks for; None when unknown."""
    reason: str | None = None
    """The reason of its last refusal (`REASONS`); None before the first look and while it is not refused."""


async def host_cpu_load() -> float:
    return cpu_load_per_core()


def _nothing() -> int:
    return 0


class Admission:
    def __init__(
        self,
        *,
        cpu_load: Callable[[], Awaitable[float]] = host_cpu_load,
        cpu_load_max: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.lock = asyncio.Lock()
        """The one transaction of the device: held from a check to its claim by every area."""
        self.cpu_load = cpu_load
        self.cpu_load_max = cpu_load_max
        self.clock = clock
        self.tickets: list[Ticket] = []
        self.counters: dict[str, Callable[[], Awaitable[int]]] = {}
        """Active instances per kind (or group) on this device, registered by the areas."""
        self.pending: Callable[[], int] = _nothing
        """MiB admitted for workgroup VMs that are not in the store yet (clones in flight; set by the VM manager)."""
        self.store: Any = None
        """The store for the mirror of the waiting requests (set by the VM area); None: no mirror."""

    # -- the waiting requests --------------------------------------------------------------------------------------

    def live(self) -> list[Ticket]:
        """The waiting requests; holds that ran out are dropped (their mirror rows go with `mirror`)."""
        now = self.clock()
        gone = [ticket for ticket in self.tickets if ticket.until is not None and ticket.until <= now]
        for ticket in gone:
            self.tickets.remove(ticket)
        return list(self.tickets)

    @contextlib.asynccontextmanager
    async def waits(
        self,
        kind: str,
        memory_mib: int,
        *,
        group: str | None = None,
        task_id: str | None = None,
        cpus: int | None = None,
    ) -> AsyncIterator[Ticket]:
        """A request of `kind` waits while inside; the ticket says since when, for which task and of which size
        (module docstring)."""
        ticket = Ticket(kind, memory_mib, self.clock(), group, task_id=task_id, cpus=cpus)
        self.tickets.append(ticket)
        try:
            yield ticket
        finally:
            self.tickets.remove(ticket)

    def hold(self, kind: str) -> Ticket | None:
        """The hold of a refused request of `kind` for the task the current start names (`requesting`; None: a start
        that names none), if it still runs - one hold per kind and task (VM-QUEUE)."""
        task = _TASK.get()
        return next(
            (
                ticket
                for ticket in self.live()
                if ticket.kind == kind and ticket.until is not None and ticket.task_id == task
            ),
            None,
        )

    async def refused(self, kind: str, memory_mib: int, *, cpus: int | None = None, reason: str | None = None) -> None:
        """A request of `kind` was refused for lack of capacity (`reason`, kept when one of `REASONS`); the next attempt
        of the same task (`requesting`) keeps the age of its first refusal."""
        found = self.hold(kind)
        if found is None:
            found = Ticket(kind, memory_mib, self.clock(), task_id=_TASK.get(), cpus=cpus)
            self.tickets.append(found)
        found.until = self.clock() + REFUSAL_HOLD_S
        found.reason = known_reason(reason)
        await self.mirror()

    async def started(self, kind: str) -> None:
        found = self.hold(kind)
        if found is not None:
            self.tickets.remove(found)
            await self.mirror()

    async def mirror(self) -> None:
        """Mirror the holds in `runner.workvm_wait` (kind, since, until) for the status; failures are ignored."""
        if self.store is None:
            return
        now = self.clock()
        wall = datetime.now(UTC)
        holds = [ticket for ticket in self.live() if ticket.until is not None]
        rows = [
            (
                ticket.ticket,
                ticket.kind,
                wall - timedelta(seconds=now - ticket.since),
                wall + timedelta(seconds=(ticket.until or now) - now),
            )
            for ticket in holds
        ]
        with contextlib.suppress(Exception):
            async with self.store.connection() as conn:
                await conn.execute("DELETE FROM runner.workvm_wait WHERE until IS NOT NULL")
                for row in rows:
                    await conn.execute(
                        "INSERT INTO runner.workvm_wait (ticket, kind, since, until) VALUES (%s, %s, %s, %s)", row
                    )

    # -- the decision --------------------------------------------------------------------------------------------------

    async def active(self) -> Counter[str]:
        """Active instances per registered kind or group."""
        return Counter({key: await count() for key, count in self.counters.items()})

    def reserving(self) -> list[Ticket]:
        """The waiting requests whose RAM is kept for them: every request of a queue, but of the holds of a kind only
        the oldest - a refused session's next attempt often starts on another device, so the holds of many refused
        tasks keep one VM's RAM, as the one hold per kind did before VM-QUEUE (the report still lists every hold)."""
        found: list[Ticket] = []
        held: set[str] = set()
        for ticket in sorted(self.live(), key=lambda item: item.since):
            if ticket.until is not None:
                if ticket.kind in held:
                    continue
                held.add(ticket.kind)
            found.append(ticket)
        return found

    async def waiting(self) -> Counter[str]:
        """Waiting requests per kind."""
        return Counter(ticket.kind for ticket in self.live())

    def queue(self) -> list[Ticket]:
        """The work and CI VMs that wait in their queue on this device (holds of refused sessions are not counted: their
        next attempt is placed by the hub)."""
        return [ticket for ticket in self.live() if ticket.until is None and ticket.kind != SESSION]

    def queued_mib(self) -> int:
        """The RAM the VMs of `queue` will take. The heartbeat reports it as `memory_queued_mib` and the hub leaves it
        out of the device's free RAM, so it places new sessions on another device while this one has a queue (owner,
        2026-12-03: a full device gives way to the other one; contracts/changes/CAPACITY-STATE.md)."""
        return sum(ticket.memory_mib for ticket in self.queue())

    def queued(self) -> int:
        """How many VMs wait in `queue` (the heartbeat's `vms_queued`)."""
        return len(self.queue())

    async def ahead_mib(self, demand: Demand, own: Ticket | None = None) -> int:
        """The RAM of the waiting requests that go before `demand` (fewest active first, then the older)."""
        since = own.since if own is not None else self.clock()
        active = await self.active()
        ahead = 0
        for ticket in self.reserving():
            if ticket is own:
                continue
            if ticket.kind != demand.kind:
                first = (active[ticket.kind], ticket.since) < (active[demand.kind], since)
            elif ticket.group is not None and demand.group is not None and ticket.group != demand.group:
                first = (active[ticket.group], ticket.since) < (active[demand.group], since)
            else:
                first = False  # the same kind and group: its own queue keeps the order
            ahead += ticket.memory_mib if first else 0
        return ahead

    def cpu_within(self, load: float) -> bool:
        """Whether the host's CPU `load` (per core) admits a new VM: at most `cpu_load_max`."""
        return load <= self.cpu_load_max

    async def cpu_ok(self) -> bool:
        return self.cpu_within(await self.cpu_load())

    async def judge(self, demand: Demand, device: Device, own: Ticket | None = None) -> Verdict:
        """Whether `demand` may start now on `device` (module docstring); call it under `lock`. The request's own
        ticket (`own`) keeps the reason (`Ticket.reason`, None once admitted)."""
        verdict = await self._judge(demand, device, own)
        if own is not None:
            own.reason = verdict.reason
        return verdict

    async def _judge(self, demand: Demand, device: Device, own: Ticket | None) -> Verdict:
        if not await self.cpu_ok() and (demand.booting is None or demand.booting > 0):
            return Verdict(False, CPU)
        short = self.short(demand, device)
        if short is not None:
            return Verdict(False, short)
        if device.free_mib - await self.ahead_mib(demand, own) < demand.memory_mib:
            return Verdict(False, TURN)
        return Verdict(True)

    @staticmethod
    def short(demand: Demand, device: Device) -> str | None:
        """The first resource `demand` lacks on `device` (`memory`, `disk`, `macos`), None when it fits."""
        if device.free_mib < demand.memory_mib:
            return MEMORY
        if device.disk_free_gib is not None and device.disk_free_gib < demand.disk_gib:
            return DISK
        if demand.macos and device.macos_vms >= MACOS_VMS_MAX:
            return MACOS
        return None

    async def summary(self) -> Mapping[str, tuple[int, int]]:
        """`{kind: (active, waiting)}` for every kind (status and metrics)."""
        active, waiting = await self.active(), await self.waiting()
        return {kind: (active[kind], waiting[kind]) for kind in KINDS}

    def report(self, wall: datetime) -> dict[str, Any]:
        """The VM start queue for the device sample (VM-QUEUE, `contracts/outbox/objects.json#/$defs/vm_queue`):
        `counts` of every waiting request and hold per kind, and `entries`, the oldest `REPORT_MAX` of them, each with
        its kind, task, size, since when it waits (wall time, `wall` being now) and the reason of its last refusal."""
        now = self.clock()
        waiting = sorted(self.live(), key=lambda ticket: ticket.since)
        counts = Counter(ticket.kind for ticket in waiting)
        return {
            "counts": {kind: counts[kind] for kind in KINDS},
            "entries": [
                {
                    "kind": ticket.kind,
                    "task_id": ticket.task_id,
                    "memory_mib": ticket.memory_mib,
                    "cpus": ticket.cpus,
                    "since": format_time(wall - timedelta(seconds=max(now - ticket.since, 0.0))),
                    "reason": ticket.reason,
                    "hold": ticket.until is not None,
                }
                for ticket in waiting[:REPORT_MAX]
            ],
        }


def cpu_load_max(percent: int | None, cores: Callable[[], int | None] = os.cpu_count) -> float:
    """The load per core up to which new VMs start: `CPU_LOAD_MAX_PERCENT` when set, else about 1-2 cores stay free
    for macOS, the runner and the VMs' input and output (`host_cpu_ratio`, no fixed reserve)."""
    return percent / 100 if percent is not None else host_cpu_ratio(cores())


def existing(context: Any) -> Admission | None:
    """The device's admission once an area created it (`of`); None before - the sample then reports no queue."""
    found = vars(context).get(ATTRIBUTE)
    return found if isinstance(found, Admission) else None


def of(context: Any) -> Admission:
    """The device's one admission (created once per daemon context, `cpu_load_max` of its configuration)."""
    found = vars(context).get(ATTRIBUTE)
    if isinstance(found, Admission):
        return found
    created = Admission(cpu_load_max=cpu_load_max(context.config.cpu_load_max_percent))
    vars(context)[ATTRIBUTE] = created
    return created
