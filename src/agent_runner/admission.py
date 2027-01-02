"""The one admission of the device for every kind of VM (05-runner.md section 3.8, 16-ci-runners.md section 6.6).

Every VM a device starts passes this admission: workgroup VMs with their sessions (`SESSION`), work, browser and test
VMs (`WORK`), and later the CI VMs of 16-ci-runners.md (`CI`), which plug into it without a second mechanism. It
admits only what is physically free - RAM above the host's base need (4 GiB measured, or `MEMORY_RESERVE_MIB`), each
VM with its host share (`vm.capacity.vm_footprint_mib`), idle CPU cores (**CPU** below), disk, at most
`MACOS_VMS_MAX` macOS VMs per Mac - in one transaction: `lock` is held from the check to the claim (the row in the
store, or `pending` while a workgroup VM is being cloned), by every area.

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
reports both beside `memory_free_mib`, and the hub names the queue as the reason of the capacity warning when it is
what is short. Neither orders the devices: the hub places a session by the device's load score alone (ADR-819).

Running work is never ended by the admission. The verdict names the first reason that refuses (`cpu`, `memory`,
`disk`, `macos`, `turn`) with the numbers it was decided with (`Verdict.numbers`, the last refusal per kind in
`refusals`); the caller waits in its queue or answers `capacity_exhausted` (the hub places the session's next
attempt). A session the hub placed is refused only for what is physically impossible - `memory`, `disk`, `macos`,
`turn` - never for the CPU (ADR-819 section 8: `vm.lifecycle.VmManager._take_slot` asks no CPU question; the runner
measures and reports its CPU use, it does not send a session back because it finds itself busy). The waiting requests
are mirrored in `runner.workvm_wait` with their kind for `agent-runner status` (`mirror`, display only); `oldest_wait`
gives the longest wait per kind (metric and alert).

**CPU** (Release 44, 2026-12-02): the admission decides by the CPU time that is really free, not by the load average.
At 02:18 UTC the 1-minute load of a 36-core host was 38.1 (over the bound of 34) while `top` showed 18 % idle - macOS
counts briefly waiting threads of the virtualisation in the load - and the average lags a minute, so the admission
stayed shut for 13 minutes and then let four starts through in three seconds; work VMs waited up to 13 minutes and a
person's session was refused. Now:

- `cpu_sample` measures the idle cores (`top -l 2 -n 0 -s 1`, the idle share of the second sample times the cores;
  without `top` - not macOS, a failed probe - the cores less the 1-minute load), apart from the device sample,
  which has the mean between two rounds; one measurement for `CPU_SAMPLE_S`, shared by every caller.
- Every VM admitted holds `START_CORES` for `START_S` (`started`, its boot): the waiting requests are admitted one by
  one, each with the effect of the ones just started, never all at once on one measurement.
- The warm pool of workgroup VMs (kind `SESSION`, speculative starts: `vm.pool.Pool.refill`) is refilled while
  `START_CORES` of the idle cores are left after the starts; a work, browser, test or CI VM needs the same above the
  host's reserve (`CPU_LOAD_MAX_PERCENT`, else about 1-2 cores) and `SESSION_CORES` for the start of a session: when
  the CPU is short the work VMs wait first. The VM of a session the hub placed passes no CPU check at all (above).

**The VM start queue for the hub** (VM-QUEUE, 08-monitoring.md section 4.2): every waiting request and every hold
carries the task it starts for (`Ticket.task_id`: the work VM's task, or the task whose session start was refused -
`requesting` names it for the session area), the size it asked for (`memory_mib`, `cpus`) and the reason of its last
refusal (`Ticket.reason`, one of `REASONS` - the reasons of the verdict, never a reason of its own; None before the
first look and while nothing the admission judges holds it back). `report` gives them, oldest first, with the device
sample; each entry's `since` is the wall time its ticket stored when it was made (`Ticket.since_wall`), so an unchanged
queue is reported with the same bytes at every sample - deriving it anew from the wall and the monotonic clock moved it
by the milliseconds between the two readings and made the hub keep a new version of the queue every 15 s (task
01a2699c). A session hold is one per kind and task (`hold`): it keeps the age of the task's first refusal and its newest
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
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner import spawner
from agent_runner.crypto.encoding import format_time
from agent_runner.install.system import utc_now
from agent_runner.metrics.parsers import ProbeError, parse_top_idle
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
TOP_ARGV = ("/usr/bin/top", "-l", "2", "-n", "0", "-s", "1")
TOP_TIMEOUT_S = 5.0
CPU_SAMPLE_S = 5.0
"""How long one CPU measurement serves every check (`top` itself takes a second)."""
START_CORES = 1.0
"""Cores a VM just admitted takes while it boots (clone 0.2 s, boot about 9 s, then its agents start, 2026-12-02)."""
START_S = 30.0
"""How long an admitted VM counts as booting (`START_CORES`)."""
RATE_WINDOW_S = 1800.0
"""The admissions of this long are the rate a waiting request's estimate extrapolates (`estimate_s`)."""
SESSION_CORES = 1.0
"""Idle cores a work, browser, test or CI VM leaves for sessions above the host's reserve - the start of one more
session stays possible, also on a small device: work VMs wait first."""


@dataclass(frozen=True)
class CpuSample:
    """The host's CPU now: idle cores (`source` `top`: measured; `load`: the cores less the 1-minute load)."""

    idle_cores: float
    cores: int
    source: str


async def host_cpu_sample(
    argv: tuple[str, ...] = TOP_ARGV,
    cores: Callable[[], int | None] = os.cpu_count,
    loadavg: Callable[[], tuple[float, float, float]] = os.getloadavg,
    timeout: float = TOP_TIMEOUT_S,
) -> CpuSample:
    """Idle cores from `top` (module docstring), started through `agent_runner.spawner` (`posix_spawn`), else from the
    load average."""
    count = max(cores() or 1, 1)
    try:
        process = await spawner.start(argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        process = None
    if process is not None:
        try:
            out, _ = await asyncio.wait_for(process.communicate(), timeout)
            if process.returncode == 0:
                return CpuSample(round(parse_top_idle(out.decode(errors="replace")) / 100 * count, 2), count, "top")
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        except ProbeError:
            pass
    return CpuSample(round(max(count - loadavg()[0], 0.0), 2), count, "load")


_CENTRAL: ContextVar[bool] = ContextVar("central_admission", default=False)
_TASK: ContextVar[str | None] = ContextVar("admission_task", default=None)
"""The task whose VM start the current asyncio task requests (`requesting`), for the holds of `refused`."""


def central_start() -> bool:
    """The hub places the start of the current asyncio task again when it is refused here (`requesting`)."""
    return _CENTRAL.get()


@contextlib.contextmanager
def requesting(task_id: str | None, *, central: bool = False) -> Iterator[None]:
    """Name the task whose VM start runs inside: a hold `refused` creates meanwhile carries it (VM-QUEUE)."""
    mode = _CENTRAL.set(central)
    token = _TASK.set(task_id)
    try:
        yield
    finally:
        _TASK.reset(token)
        _CENTRAL.reset(mode)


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
    numbers: Mapping[str, float | int | str] = field(default_factory=dict, compare=False)
    """What a refusal was decided with (the log names them); not part of the verdict itself."""


@dataclass
class Ticket:
    """A request that waits: its kind, the RAM it needs and since when it waits (the clock of the admission)."""

    kind: str
    memory_mib: int
    since: float
    since_wall: datetime
    """`since` as a wall time, fixed when the ticket is made (`Admission.ticket`): what the queue report names."""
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
        cpu_sample: Callable[[], Awaitable[CpuSample]] | None = None,
        wall: Callable[[], datetime] = utc_now,
    ) -> None:
        self.lock = asyncio.Lock()
        """The one transaction of the device: held from a check to its claim by every area."""
        self.cpu_load = cpu_load
        """The 1-minute load per core: shown (`agent-runner status`, metrics), no longer what admits (`cpu_ok`)."""
        self.cpu_load_max = cpu_load_max
        """The share of the cores that may be busy (`CPU_LOAD_MAX_PERCENT`); the rest is the host's reserve."""
        self.clock = clock
        self.wall = wall
        """The wall clock a new ticket reads once for `Ticket.since_wall`."""
        self.cpu_sample = cpu_sample
        """The measurement of the idle cores (the daemon: `host_cpu_sample`); None: the former rule by `cpu_load`."""
        self.sample: CpuSample | None = None
        """The last CPU measurement (`cpu`), None before the first."""
        self.sampled_at = 0.0
        self.sampling = asyncio.Lock()
        self.starts: list[float] = []
        """When the VMs of the last `START_S` were admitted (`started`)."""
        self.admitted: list[tuple[float, str]] = []
        """When and of which kind the VMs of the last `RATE_WINDOW_S` were admitted (`estimate_s`)."""
        self.settling: list[tuple[float, str, int]] = []
        """When the VMs of the last `START_S` started, their key and their memory with host share (`settle`)."""
        self.born = clock()
        self.refusals: dict[str, Verdict] = {}
        """The last refusal per kind (log and status)."""
        self.tickets: list[Ticket] = []
        self.counters: dict[str, Callable[[], Awaitable[int]]] = {}
        """Active instances per kind (or group) on this device, registered by the areas."""
        self.pending: Callable[[], int] = _nothing
        """MiB admitted for workgroup VMs that are not in the store yet (clones in flight; set by the VM manager)."""
        self.pending_disk: Callable[[], int] = _nothing
        """GiB of disk booked for workgroup VMs that the store's rows do not show yet (set by the VM manager,
        `Pool.disk_in_flight`): the restarts and clones until they ended and the pool VMs being filled, each charged
        what a start takes (`diskfit.start_gib`). Every area's disk room counts it (`workvm.service.disk_room_of`,
        ADR-2928)."""
        self.store: Any = None
        """The store for the mirror of the waiting requests (set by the VM area); None: no mirror."""

    def disk_in_flight(self) -> int:
        """`pending_disk` now: a bound method another area keeps (`workvm.service.disk_room_of`), so the provider the
        VM manager sets after it was handed over still counts."""
        return self.pending_disk()

    # -- the waiting requests --------------------------------------------------------------------------------------

    def live(self) -> list[Ticket]:
        """The waiting requests; holds that ran out are dropped (their mirror rows go with `mirror`)."""
        now = self.clock()
        gone = [ticket for ticket in self.tickets if ticket.until is not None and ticket.until <= now]
        for ticket in gone:
            self.tickets.remove(ticket)
        return list(self.tickets)

    def ticket(self, kind: str, memory_mib: int, since: float | None = None, **values: Any) -> Ticket:
        """A new ticket of `kind`, waiting since `since` (the admission's clock; None: now) - an earlier `since` keeps
        the place of an earlier request. Its wall time is read here, once: a wait that began in the future of the
        clock is a wait from now."""
        now = self.clock()
        began = now if since is None else since
        wall = self.wall() - timedelta(seconds=max(now - began, 0.0))
        return Ticket(kind, memory_mib, began, wall, **values)

    @contextlib.asynccontextmanager
    async def waits(
        self,
        kind: str,
        memory_mib: int,
        *,
        group: str | None = None,
        task_id: str | None = None,
        cpus: int | None = None,
        since: float | None = None,
    ) -> AsyncIterator[Ticket]:
        """A request of `kind` waits while inside; the ticket says since when, for which task and of which size
        (module docstring) - `since` when the request keeps the place of an earlier one of its task or session
        (`workvm.manager.Place`)."""
        ticket = self.ticket(kind, memory_mib, since, group=group, task_id=task_id, cpus=cpus)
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
        if kind == SESSION and _CENTRAL.get():
            # The next attempt is assigned centrally. Never publish a transient local hold.
            return
        found = self.hold(kind)
        if found is None:
            found = self.ticket(kind, memory_mib, task_id=_TASK.get(), cpus=cpus)
            self.tickets.append(found)
        found.until = self.clock() + REFUSAL_HOLD_S
        found.reason = known_reason(reason)
        await self.mirror()

    async def started(self, kind: str, *, booked: bool = False, memory_mib: int = 0, key: str | None = None) -> None:
        """A VM of `kind` boots: it holds `START_CORES` for `START_S` from now (`booked`: the caller booked it with
        `rebook` just before), its hold ends, and then it counts as admitted - a cancellation leaves no admission. Its
        `memory_mib` (memory and host share) counts as booting for the same `START_S` under `key`, the VM's id
        (`settle`) - a new VM and a stopped one started again alike."""
        if not booked:
            self.booting()
        await self.placed(kind)
        self.admitted.append((self.clock(), kind))
        self.settle(memory_mib, key)
        self.refusals.pop(kind, None)

    def settle(self, memory_mib: int, key: str | None) -> None:
        """`memory_mib` (memory and host share) of the VM `key` (its id; a work VM pool entry: its Lima name) counts as
        booting for `START_S` from now - the window a booting VM holds its core in - in place of an earlier entry of
        the same VM. Also for a VM started without `started`: a
        warm pool VM added or handed to a session (`vm.pool.Pool.fill_one`, `Pool.take`), a workgroup VM cloned or
        restarted, a work VM handed over from its pool. Without a key nothing is recorded."""
        if memory_mib > 0 and key:
            self.settling = [entry for entry in self.settling if entry[1] != key]
            self.settling.append((self.clock(), key, memory_mib))

    def settling_mib(self, alive: Collection[str]) -> int:
        """The memory and host share of the VMs that started less than `START_S` ago and still hold their memory (their
        key in `alive`: a VM deleted or stopped meanwhile gives its entry up at once): their guests have not touched
        their memory yet, so a measured host takes them off its room (`vm.capacity.Usage`, ADR-364 addendum of
        2026-12-15). Kept in the daemon's memory: after a restart of the daemon the VMs started before it count by the
        measurement alone. While a workgroup VM's start is still reserved (`pending`) it counts there as well, on the
        safe side."""
        now = self.clock()
        self.settling = [entry for entry in self.settling if now - entry[0] < START_S]
        return sum(mib for _at, key, mib in self.settling if key in alive)

    async def placed(self, kind: str) -> None:
        """A request of `kind` for the task the current start names got its place without a new VM - a running VM,
        or a VM whose start `started` counted already: its hold ends (VM-QUEUE), and no VM boots, so no admission is
        counted for the estimate and this call holds no core."""
        found = self.hold(kind)
        if found is not None:
            self.tickets.remove(found)
            await self.mirror()

    def booting(self) -> float:
        """A VM starts (a warm pool clone, or a workgroup VM booked under the device's lock): it holds `START_CORES`
        for `START_S`. Returns the booking for `unbook`."""
        at = self.clock()
        self.starts.append(at)
        return at

    def unbook(self, at: float) -> None:
        """Give back a booking of `booting` (refused, cancelled, or booked anew at the boot)."""
        with contextlib.suppress(ValueError):  # it expired already (`starting`)
            self.starts.remove(at)

    def rebook(self, at: float) -> float:
        """Book a booking of `booting` anew at the boot, so its `START_S` runs from now - giving room back under the
        claim may outlast it (review 1 of 733aaeb3) - and it counts once. Returns the new booking for `unbook`."""
        self.unbook(at)
        return self.booting()

    def estimate_s(self, kind: str, place: int) -> tuple[float | None, int, float]:
        """How long the request at `place` (1: next) of `kind` will still wait if VMs of `kind` keep being admitted at
        the rate of the last `RATE_WINDOW_S` (less since the daemon started): `place` times the mean interval. Returns
        the estimate (None when no VM of `kind` was admitted in that time - then nothing can honestly be said), the
        number admitted and the seconds they were counted over. An extrapolation, not a promise: running work that
        ends sooner or later, other kinds that go first and new peaks change it."""
        now = self.clock()
        self.admitted = [(at, which) for at, which in self.admitted if now - at < RATE_WINDOW_S]
        count = sum(1 for _at, which in self.admitted if which == kind)
        window = min(RATE_WINDOW_S, max(now - self.born, 1.0))
        return (place * window / count if count else None), count, window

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
        """The RAM the VMs of `queue` will take. The heartbeat reports it as `memory_queued_mib`; the hub names it as
        the reason `queued` of the capacity warning when the queue leaves too little (contracts/changes/
        CAPACITY-STATE.md). It orders no devices (ADR-819)."""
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

    async def cpu(self) -> CpuSample:
        """The CPU now (`cpu_sample`): one measurement for `CPU_SAMPLE_S`, taken once for every caller that asks
        meanwhile."""
        assert self.cpu_sample is not None
        async with self.sampling:
            if self.sample is None or self.clock() - self.sampled_at >= CPU_SAMPLE_S:
                self.sample = await self.cpu_sample()
                self.sampled_at = self.clock()
            return self.sample

    def starting(self) -> float:
        """The cores held by the VMs admitted in the last `START_S` (they boot)."""
        now = self.clock()
        self.starts = [at for at in self.starts if now - at < START_S]
        return len(self.starts) * START_CORES

    async def cpu_numbers(self, kind: str = SESSION) -> dict[str, float | int | str]:
        """The CPU check of `kind` (module docstring): idle cores, those of the VMs booting, the host's reserve, what
        `kind` needs of what is left, and where the idle cores come from. Without `cpu_sample` (a caller that measures
        nothing, the tests of other areas) the former rule: the load per core and its bound."""
        if self.cpu_sample is None:
            load = await self.cpu_load()
            return {"load_pct": round(load * 100), "max_pct": round(self.cpu_load_max * 100), "source": "load"}
        sample = await self.cpu()
        reserve = max(sample.cores * (1 - self.cpu_load_max), 0.0)  # above 100 %: no reserve, never a negative one
        above = 0.0 if kind == SESSION else reserve + SESSION_CORES
        return {
            "idle_cores": sample.idle_cores,
            "starting_cores": self.starting(),
            "reserve_cores": round(above, 2),
            "need_cores": START_CORES,
            "cores": sample.cores,
            "source": sample.source,
        }

    async def cpu_ok(self, kind: str = SESSION) -> bool:
        """Whether a VM of `kind` may start for the CPU (module docstring; without `cpu_sample` the former rule)."""
        if self.cpu_sample is None:
            return await self.cpu_load() <= self.cpu_load_max
        found = await self.cpu_numbers(kind)
        left = float(found["idle_cores"]) - float(found["starting_cores"]) - float(found["reserve_cores"])
        return left >= START_CORES

    async def judge(self, demand: Demand, device: Device, own: Ticket | None = None) -> Verdict:
        """Whether `demand` may start now on `device` (module docstring); call it under `lock`. A refusal names its
        numbers and is kept as the kind's last one (`refusals`); the request's own ticket (`own`) keeps the reason
        (`Ticket.reason`, None once admitted)."""
        verdict = await self._judge(demand, device, own)
        if not verdict.admitted:
            self.refusals[demand.kind] = verdict
        if own is not None:
            own.reason = verdict.reason
        return verdict

    async def _judge(self, demand: Demand, device: Device, own: Ticket | None) -> Verdict:
        if not await self.cpu_ok(demand.kind) and (demand.booting is None or demand.booting > 0):
            return Verdict(False, CPU, await self.cpu_numbers(demand.kind))
        short = self.short(demand, device)
        memory = {"free_mib": device.free_mib, "need_mib": demand.memory_mib}
        if short is not None:
            # the disk only when the caller measured it: a work VM's admission passes none (its measured disk room is
            # checked apart), and a `disk_free_gib=0` in the wait log read as a full disk (dfx26001, 2026-12-15)
            disk = {} if device.disk_free_gib is None else {"disk_free_gib": device.disk_free_gib}
            return Verdict(False, short, memory | disk)
        ahead = await self.ahead_mib(demand, own)
        if device.free_mib - ahead < demand.memory_mib:
            return Verdict(False, TURN, memory | {"ahead_mib": ahead})
        return Verdict(True)

    def oldest_wait(self) -> dict[str, float]:
        """The longest wait per kind with a waiting request or hold, in seconds (metric and alert)."""
        now, found = self.clock(), dict[str, float]()
        for ticket in self.live():
            found[ticket.kind] = max(found.get(ticket.kind, 0.0), round(now - ticket.since, 1))
        return found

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

    def report(self) -> dict[str, Any]:
        """The VM start queue for the device sample (VM-QUEUE, `contracts/outbox/objects.json#/$defs/vm_queue`):
        `counts` of every waiting request and hold per kind, and `entries`, the oldest `REPORT_MAX` of them, each with
        its kind, task, size, since when it waits (the wall time its ticket stored, `Ticket.since_wall`) and the reason
        of its last refusal. An unchanged queue gives the same entries at every sample."""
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
                    "since": format_time(ticket.since_wall),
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
    created = Admission(cpu_load_max=cpu_load_max(context.config.cpu_load_max_percent), cpu_sample=host_cpu_sample)
    vars(context)[ATTRIBUTE] = created
    return created
