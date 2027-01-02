"""Clone provisioning of the workgroup VMs (docs/platform/spec/05-runner.md sections 3.2, 3.3; ADR-009).

`Provisioner.create(golden, cpus=N)` makes one VM of N cores, `2048 * N` MiB RAM and `15 * N` GiB disk
(`agent_runner.vm_size`; the golden has the disk of one package, which the clone grows) from the ready golden:

1. `limactl clone --tty=false --set .cpus=N --set .memory="XGiB" --set .disk="DGiB" <golden>
   <prefix>arp-<8 hex>` (APFS clone, ~0.05 s). The Lima name and the `vm-<8 hex>` ID are independent random values.
2. `limactl start -y --set '.param.AGENT_GUEST_CONTROL_TOKEN="<token>"' <name>`: 32 random bytes (b64u) handed to
   the guest before boot; `agent-guest-harden.service` installs it as `/etc/agent-guest/control-token`. Lima writes
   the parameter into the instance's `lima.yaml`; the runner blanks it there right after the start, so the token is
   kept only in memory, in `$AGENT_RUNNER_HOME/vm/<vm_id>.token` (0600) and as hash in `runner.vm`. A golden whose
   template declares `AGENT_GUEST_OPERATOR_ROOT` also gets `--set '.param.AGENT_GUEST_OPERATOR_ROOT="on|off"'`
   (`VmSettings.operator_root`, `operator_root_params`; ADR-465 addendum), here and at every restart
   (`lifecycle`); it is no secret and stays in `lima.yaml`, so every boot of the instance applies the last value.
3. `GET /v1/health` through the forwarded socket every 100 ms until `state:"unassigned"` (30 s).

Clone or start failure (section 3.3): the half-created instance is deleted (`limactl delete -f`) and the clone is
retried once under a new name; a second failure raises `vm_start_failed` (`start_failures` counts every failed
attempt for `agent_runner_vm_start_failures_total`).

Interrupted provisioning (daemon stop, decisions KOR-03): an instance being created must never outlive the runner's
control. Once the daemon is stopping (`VmEnv.stopping`) no clone is started and no failed clone is retried; a stop
signal to the process group fails a running `limactl start`, whose instance is then deleted like any failure.
When the provisioning task is cancelled (or fails unexpectedly) while `limactl clone/start` still runs in its worker
thread, the instance is deleted in a worker thread as well. Every `limactl clone/start` of a provisioning and every
deletion (`VmEnv.destroy`, also the start's own cleanup) take the instance's lock in their worker
thread, so `limactl delete -f` does not race a `limactl start` that is still bringing the instance up, and the deletion
completes even when the task is cancelled again (the interpreter joins the worker threads before it exits). Left over
anyway: a VM of a daemon killed with SIGKILL, or of a clone whose queued work item had not yet taken the lock when the
deletion took it; neither has a row, and the startup reconciliation deletes it before any other VM work
(`VmManager.reconcile`).

No device holds a VM ready for a later session: every VM is cloned when a session needs it (`VmManager._new_vm`). What
a runner of an earlier version left is deleted at the start (`VmManager.reserve_pass`).

`Slots` is the disk side and the lock of the workgroup VMs being started (`VmManager._slot`).

`VmEnv` bundles every collaborator (Lima, store, settings, token files, guest client factory, clocks, random
sources, the `vm_state` sink, the log, the usage of other runner areas and the host facts of the capacity report), so
the unit tests inject all of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner import decisions, vm_size
from agent_runner.admission import Admission
from agent_runner.config import Config
from agent_runner.errors import RunnerError
from agent_runner.guestlink import cursor
from agent_runner.guestlink.client import GuestClient, Health
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.store.pool import Lent
from agent_runner.vm import diskfit, records
from agent_runner.vm.capacity import (
    NO_USAGE,
    SLOT_STATES,
    Capacity,
    Usage,
    compute,
)
from agent_runner.vm.guest_hub import SessionLinks
from agent_runner.vm.lima import SHARED_PREFIX, Instance, Lima, LimaError, memory_gib
from agent_runner.vm.lima import blocking as lima_blocking
from agent_runner.vm.records import GoldenRef, TokenStore, VmRow
from agent_runner.vm.room import Room

TOKEN_PARAM = "AGENT_GUEST_CONTROL_TOKEN"
HEALTH_TIMEOUT_S = 30.0
HEALTH_POLL_S = 0.1
HEALTH_CALL_S = 5.0
CLONE_ATTEMPTS = 2
_PARAM_LINE_RE = re.compile(r"^(\s+" + TOKEN_PARAM + r":)[^\n]*$", re.MULTILINE)
OPERATOR_ROOT_PARAM = "AGENT_GUEST_OPERATOR_ROOT"
"""The operator's root in the guest (`VmSettings.operator_root`, ADR-465 addendum): `on` or `off` at every start;
`agent-guest-harden.service` writes the root rule only for `on`."""
_OPERATOR_ROOT_DECLARED_RE = re.compile(r"^[ \t]+" + OPERATOR_ROOT_PARAM + r":", re.MULTILINE)
CONFIG_MISSING = "vm_config_missing"
"""`operator_root_params` of a directory without `lima.yaml` (`VmEnv.guest_params`)."""
Sink = Callable[..., Awaitable[None]]
"""`sink(body)` writes one `vm_state` item in a transaction of its own, `sink(body, conn)` in the caller's open one
(`VmEnv.claim_reserve`), which calls `VmEnv.reported` after its commit."""
Log = Callable[[str, dict[str, str | int]], None]
ClientFactory = Callable[[str, str], GuestClient]


async def _no_sink(_body: dict[str, Any], _conn: Any = None) -> None:
    return None


def _not_reported() -> None:
    return None


def _no_log(_name: str, _fields: dict[str, str | int]) -> None:
    return None


def _not_stopping() -> bool:
    return False


async def _no_usage() -> Usage:
    return NO_USAGE


def _unknown() -> int | None:
    return None


def _no_load(_physical_mib: int, _used_mib: int | None) -> dict[str, int]:
    return {}


async def _no_reclaim(_need_mib: int) -> int:
    return 0


async def _no_figures() -> dict[str, int]:
    return {}


async def _room_unmeasured(_row: VmRow) -> Room:
    """Without a measuring collaborator (`vm.room.checker`, set by `vm.tasks`) a running VM has room."""
    return Room(True)


def _no_desired() -> Mapping[str, Any] | None:
    """Without the session service's device state (`vm.tasks` sets it) the hub names no order of the VMs (ADR-1872)."""
    return None


async def _idle_cpu() -> float:
    return 0.0


def _admission() -> Admission:
    return Admission(cpu_load=_idle_cpu)


def _token() -> str:
    return secrets.token_urlsafe(32)


def format_time(value: datetime) -> str:
    """`2026-11-21T12:00:00.000Z` (contracts `time`)."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


GIB_BYTES = 1024**3
CONTAINER_FREE = "disk_container_free_mib"
CONTAINER_SIZE = "disk_container_size_mib"
"""The measured container figures of the heartbeat (`diskfit.Figures.heartbeat`, DISK-MEASURED.md)."""


@dataclass(frozen=True)
class VmSettings:
    cpus: int
    """The cores of a VM without a placement (`decisions.vm_size.cpus`); a new workgroup VM has the
    `vm_cpus` of its placement."""
    memory_mib: int
    """The RAM of that size: twice its cores in GiB (`agent_runner.vm_size`)."""
    disk_gib: int
    memory_reserve_mib: int | None
    """The host reserve when set; None: the rule of every device (`capacity.host_reserve_mib`)."""
    vm_idle_seconds: int
    operator_root: bool = False
    """`Config.guest_operator_root`: the value of `OPERATOR_ROOT_PARAM` at every start (`guest_params`); off unless
    the device says on (ADR-465 addendum)."""
    vm_class: str = vm_size.DEFAULT_CLASS
    """`Config.vm_class`: the class of the device (`vm.device_class`), the size table of every workgroup VM
    it creates (`memory_of`, `disk_of`)."""

    @classmethod
    def from_config(cls, config: Config) -> VmSettings:
        """The settings of the daemon: the hub's decisions read where they are used (`DecidedVmSettings`)."""
        return DecidedVmSettings(config)

    def size_known(self) -> bool:
        """Whether the hub's VM size is known (`cpus`, `memory_mib`, `disk_gib`); always for fixed settings."""
        return True

    def memory_of(self, cpus: int) -> int:
        """The RAM of a new VM of `cpus` cores on this device (its class's table; a size that is to get all the device's
        VM memory, 12 cores on M6, gets 2 GiB per core until that is built - ADR-1085 "What stays open")."""
        return vm_size.memory_mib(cpus, self.vm_class)

    def disk_of(self, cpus: int) -> int:
        """The disk of a new VM of `cpus` cores on this device (its class, ADR-1085 D3)."""
        return vm_size.disk_gib(cpus, self.vm_class)


class DecidedVmSettings(VmSettings):
    """The settings of the daemon's VM manager (ADR-820, WP-00): the hub's decisions of `Config` read at each use - the
    size of a VM without a placement when one is made, the idle time when the idle
    pass runs, operator root when a VM starts. So the manager starts and keeps its running VMs (health, idle stop,
    heartbeat) while a decision is missing; the work that needs the missing one is refused (`decision_missing
    <field>`): no VM of a size of its own."""

    _config: Config

    def __init__(self, config: Config) -> None:
        object.__setattr__(self, "_config", config)
        object.__setattr__(self, "memory_reserve_mib", config.memory_reserve_mib)
        object.__setattr__(self, "vm_class", config.vm_class)

    @property
    def cpus(self) -> int:
        return self._config.vm_cpus

    @property
    def memory_mib(self) -> int:
        return self._config.vm_memory_mib

    @property
    def disk_gib(self) -> int:
        return self._config.vm_disk_gib

    @property
    def vm_idle_seconds(self) -> int:
        return self._config.vm_idle_seconds

    @property
    def operator_root(self) -> bool:
        return self._config.guest_operator_root

    def size_known(self) -> bool:
        try:
            return self.cpus > 0 and self.memory_mib > 0 and self.disk_gib > 0
        except decisions.DecisionMissing:
            return False


def has_size(row: VmRow, cpus: int, vm_class: str = vm_size.DEFAULT_CLASS) -> bool:
    """True when the VM has `cpus` cores and the RAM of that size in the table of the device's class
    (`agent_runner.vm_size`): the size a new workgroup VM of a placement with `vm_cpus` = `cpus` gets (HOT-32: a VM of
    another size - also one of another class - keeps its sessions and takes no new task)."""
    return (row.cpus, row.memory_mib) == (cpus, vm_size.memory_mib(cpus, vm_class))


@dataclass
class VmEnv:
    """Collaborators of the VM management (see the module docstring)."""

    lima: Lima
    db: Any
    settings: VmSettings
    tokens: TokenStore
    physical_mib: Callable[[], int]
    sink: Sink = _no_sink
    reported: Callable[[], None] = _not_reported
    """Wakes the pusher and the heartbeat after the commit of a transaction the sink wrote into."""
    log: Log = _no_log
    client_factory: ClientFactory = GuestClient
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    random_hex: Callable[[int], str] = secrets.token_hex
    random_token: Callable[[], str] = _token
    # the runner's pool of `limactl` calls (`lima.blocking`), never the event loop's default pool: the clone, start and
    # stop of a workgroup VM wait up to minutes and would hold the threads every other blocking step needs
    blocking: Callable[..., Awaitable[Any]] = lima_blocking
    # True once the daemon is stopping: no clone is started or retried any more.
    stopping: Callable[[], bool] = _not_stopping
    start_failures: int = 0
    # Instance directories by Lima name (the forwarded socket lives there); filled from `limactl list`.
    dirs: dict[str, str] = field(default_factory=dict)
    # Per-instance locks of the provisioning: a deletion waits until the `limactl` call in flight on it returned.
    guards: dict[str, threading.Lock] = field(default_factory=dict)
    tokens_read: dict[str, tuple[str, str]] = field(default_factory=dict)
    """The control token of each VM as read from its file, with the hash it was checked against (`client`)."""
    # VMs and memory of the other runner areas (`<area>/capacity.py:USAGE`, ADR-075 section 2).
    other_usage: Callable[[], Awaitable[Usage]] = _no_usage
    reclaim: Callable[[int], Awaitable[int]] = _no_reclaim
    """Ask the other areas to give back the MiB a workgroup VM needs (their `RECLAIM`, ADR-059 addendum 4)."""
    figures: Callable[[], Awaitable[Mapping[str, int]]] = _no_figures
    """The other areas' measured counters of the heartbeat's capacity that need the daemon's context (their `FIGURES`,
    `registry.capacity_figures`: the disk figures of a work start, WORK-DISK.md); default: none."""
    session_room: Callable[[VmRow], Awaitable[Room]] = _room_unmeasured
    allocated_of: Callable[[str], int | None] = lambda _name: None
    """The allocated bytes of an instance directory of this Lima home by its name (`capacity.allocated_bytes`), None
    when unknown (`diskfit.session_disks`; default: never known, every disk counts its whole nominal size)."""
    """The measured room of a running VM for one more session (`vm.room.checker`; default: room)."""
    desired: Callable[[], Mapping[str, Any] | None] = _no_desired
    """The device state of the last reconcile (`SessionEnv.desired`), for the hub's order of the running VMs of a
    workgroup (`session_vm_order`, `lifecycle.hub_vm_order`, ADR-1872); default: none, the running VMs by ID."""
    placements: dict[str, int] = field(default_factory=dict)
    """Placements of sessions by reason (`agent_runner_vm_placements_total{reason}`, HOT-32)."""
    room_checks: dict[str, int] = field(default_factory=dict)
    """Room checks of running VMs by result (`agent_runner_vm_room_checks_total{result}`, HOT-32)."""
    held: dict[str, dict[str, float]] = field(default_factory=dict)
    """Resumes placed on a VM whose guest does not run them yet, by VM and session, with the `clock` of the placement
    (`VmManager.ensure_vm`, `vm.room.checker`): each holds room there until its guest reports it working, at most
    `vm.room.HOLD_S` (review of ADR-364 addendum 1: concurrent resumes all saw the same room)."""
    programs: dict[str, str] = field(default_factory=dict)
    """The agent program of each session placed on a VM and not provisioned yet (`VmManager.ensure_vm`, ADR-3028):
    until the device recorded it (`runner.session.agent_program`), the next placement knows it from here."""
    admission: Admission = field(default_factory=_admission)
    """The device's one admission (`agent_runner.admission`, shared with the work VMs): its transaction (`lock`,
    `Slots.lock`), the order of the kinds (fewest active first), CPU; default: idle CPU."""
    # Host facts of the capacity report (None: unknown, the counter is left out).
    cpus: Callable[[], int | None] = _unknown
    disk_free_mib: Callable[[], int | None] = _unknown
    measured_used_mib: Callable[[], int | None] = _unknown
    """The memory the host really uses now (`capacity.measured_used_mib`, `vm_stat`); None: unknown, the promise counts
    (ADR-364)."""
    measured_now_mib: Callable[[], int | None] = _unknown
    """The same reading only when the newest probe succeeded (`capacity.fresh_used_mib`), None otherwise: the RAM use
    of the load measurement, which never takes a stand-in (ADR-819 section 2)."""
    host_load: Callable[[int, int | None], dict[str, int]] = _no_load
    """The load measurement of the heartbeat (`hostload.HostLoad.measure`: `cpu_use_pct` and `memory_use_pct` of the
    whole device, both or neither) from the installed RAM and `measured_now_mib`; default: no measurement."""
    # The build records of the goldens (`$AGENT_RUNNER_HOME/golden`), removed with an unused golden (HOT-38).
    golden_records: Path | None = None
    guest_links: SessionLinks | None = None
    """The session VMs' own links to the hub (`vm.guest_hub`, ML-06 second part): the health pass asks a VM whose link
    the hub reads `live` no more until the hub's bound, and a deletion ends the VM's links. Default: none, every VM is
    asked as before."""

    # -- helpers of the lifecycle ------------------------------------------------------------------

    async def emit(self, row: VmRow, *, conn: Any = None, **extra: Any) -> None:
        """Report the row's state to the `vm_state` sink (outbox item, 03-api.md section 6.1); `extra` adds the
        optional `upgrade` or `replaced_by` (ADR-093 section 3). `disk_gib` is the row's own disk (`records.disk_of`:
        the disk of its cores, or of a larger golden its clone got), never a default size's: the hub reserves a new
        session VM's disk by it until the device measured it (`agent_hub.scheduler.diskroom`, review 1 of #1855).
        With `conn` the item joins the caller's open transaction on that connection (`claim_reserve`)."""
        body = {
            "vm_id": row.id,
            "wg_id": row.wg_id,
            "state": row.state,
            "golden_version": row.golden_version,
            "cpus": row.cpus,
            "memory_mib": row.memory_mib,
            "disk_gib": await records.disk_of(self.db if conn is None else Lent(conn), row.id),
            "at": format_time(self.now()),
            **extra,
        }
        if conn is None:
            await self.sink(body)
        else:
            await self.sink(body, conn)

    async def set_state(
        self,
        row: VmRow,
        state: str,
        *,
        expect: Sequence[str] = (),
        report: Mapping[str, Any] | None = None,
        **fields: Any,
    ) -> VmRow:
        """Set the state (and columns) and report it (with the extra fields `report`); with `expect`, only from those
        states (`vm_state_changed`)."""
        if expect:
            changed = await records.transition(self.db, row.id, expect, state=state, **fields)
            if changed is None:
                raise RunnerError("vm_state_changed")
            updated = changed
        else:
            updated = await records.update(self.db, row.id, state=state, **fields)
        await self.emit(updated, **(report or {}))
        return updated

    async def instance_dir(self, name: str) -> str:
        known = self.dirs.get(name)
        if known is not None:
            return known
        instance: Instance | None = await self.blocking(self.lima.get, name)
        if instance is None:
            raise RunnerError("vm_instance_missing")
        self.dirs[name] = instance.dir
        return instance.dir

    async def guest_params(self, name: str) -> dict[str, str]:
        """The Lima parameters of every start of instance `name` besides the control token: `operator_root_params` of
        its `lima.yaml`. Nothing (an empty mapping) for an instance that no longer exists, so the start itself reports
        it (`LimaNotFound`, HOT-38) - also when only the cached directory (`dirs`) still named it: a `lima.yaml` that is
        missing there is looked up once more. A failed lookup (`LimaError`, which the restart retries like a failed
        start) and a `lima.yaml` that exists but cannot be read (`vm_config_unreadable`) fail the start: it never goes
        ahead without the parameter (fail closed)."""
        cached = name in self.dirs
        try:
            directory = await self.instance_dir(name)
        except LimaError:
            raise
        except RunnerError:  # vm_instance_missing
            return {}
        try:
            params: dict[str, str] = await self.blocking(operator_root_params, directory, self.settings.operator_root)
        except RunnerError as exc:
            if exc.code != CONFIG_MISSING:
                raise
            if not cached:
                raise RunnerError("vm_config_unreadable") from None
            self.dirs.pop(name, None)  # the cached directory of an instance deleted meanwhile: look it up again
            return await self.guest_params(name)
        return params

    async def socket_path(self, name: str) -> str:
        return os.path.join(await self.instance_dir(name), "sock", "agent-guest.sock")

    async def client(self, row: VmRow) -> GuestClient:
        """A control client for the VM (token from its file, checked against the row's hash). The file is read once
        per VM and token, in a worker thread (`blocking`): every guest call asks for a client - journal pages, the
        priority lane, deliveries, metrics, checkpoints -, and the read on the event loop's thread held the whole
        daemon whenever the disk was slow (`runner.alert loop_stalled at=pathlib.py:1028`, 2026-12-03). A row with
        another hash (a new token) reads the file again."""
        known = self.tokens_read.get(row.id)
        if known is not None and known[0] == row.control_token_hash:
            token = known[1]
        else:
            token = await self.blocking(self.tokens.read, row.id, row.control_token_hash)
            self.tokens_read[row.id] = (row.control_token_hash, token)
        return self.client_factory(await self.socket_path(row.lima_name), token)

    def guard(self, name: str) -> threading.Lock:
        """The lock of instance `name` that its provisioning's `limactl` calls and every deletion take."""
        return self.guards.setdefault(name, threading.Lock())

    async def destroy(self, name: str) -> None:
        """`limactl delete -f` (a missing instance is fine), after the `limactl` call in flight on it returned.

        The deletion runs in a worker thread behind the instance's guard: a cancellation of the caller ends the wait,
        never the deletion (the interpreter joins the worker threads before the process exits).
        """
        guard = self.guard(name)

        def delete() -> None:
            with guard:
                self.lima.delete(name)
            self.guards.pop(name, None)

        self.dirs.pop(name, None)
        await self.blocking(delete)

    async def delete(self, row: VmRow, *, replaced_by: str | None = None) -> VmRow:
        """Delete the instance, mark the row `deleted`, remove token file and journal cursor; `replaced_by` names the
        VM that took over (reported with the `deleted` state, ADR-093 section 3)."""
        await self.destroy(row.lima_name)
        report = None if replaced_by is None else {"replaced_by": replaced_by}
        return await self._forget(row, await self.set_state(row, "deleted", report=report))

    async def claim_reserve(self, vm_id: str) -> VmRow | None:
        """Claim a reserve VM (`VmManager.reserve_pass`): its row goes from `pool` to `deleted` and its `vm_state` item
        into the outbox in one transaction, on one connection. So a daemon that ends at any point leaves either the row
        in `pool`, which the next start claims again, or the item, which the next start sends. None when the row is no
        longer in `pool`: a VM a workgroup was given is neither claimed nor reported."""
        async with self.db.connection() as conn, conn.transaction():
            claimed = await records.transition(Lent(conn), vm_id, ("pool",), state="deleted")
            if claimed is not None:
                await self.emit(claimed, conn=conn)
        if claimed is not None:
            self.reported()
        return claimed

    async def finish_delete(self, claimed: VmRow) -> VmRow:
        """The rest of a deletion whose row was claimed and reported `deleted` already (`claim_reserve`): destroy the
        instance, remove its token file and journal cursor."""
        await self.destroy(claimed.lima_name)
        return await self._forget(claimed, claimed)

    async def mark_missing(self, row: VmRow) -> VmRow:
        """The row of a VM whose instance is gone already (the startup reconciliation, `VmManager.reconcile`): marked
        `deleted` and forgotten as every deletion is (`_forget`), so its token file and journal cursor go and its guest
        links end (Review 2 of #2885: an instance moved away outside the runner reports no more)."""
        return await self._forget(row, await self.set_state(row, "deleted"))

    async def _forget(self, row: VmRow, deleted: VmRow) -> VmRow:
        self.tokens.remove(row.id)
        self.tokens_read.pop(row.id, None)
        await cursor.delete_cursor(self.db, row.id)
        if self.guest_links is not None:
            self.guest_links.end(row.id)  # in a task of its own: the deletion never waits for the hub
        self.log("vm.deleted", {"vm_id": row.id, "lima_name": row.lima_name})
        return deleted

    async def capacity(self, in_flight: int = 0) -> Capacity:
        """The device's capacity now: the VM rows, the other areas, the VMs of every kind still settling in the
        device's admission (`Admission.settling_mib`, ADR-364 addendum of 2026-12-15) and the memory the host really
        uses (ADR-364)."""
        other = await self.other_usage()
        # a settling entry counts while its VM holds memory: the workgroup VMs here, the other areas' by their keys
        alive = {row.id for row in await records.live(self.db, *SLOT_STATES)} | other.keys
        return compute(
            physical_mib=self.physical_mib(),
            reserve_mib=self.settings.memory_reserve_mib,
            # no size of the device's own while the hub names no `vm_size` (ADR-820)
            vm_memory_mib=self.settings.memory_mib if self.settings.size_known() else 0,
            vms=await records.slot_rows(self.db),
            in_flight=in_flight,
            other=other + Usage(settling_mib=self.admission.settling_mib(alive)),
            measured_used_mib=await self.blocking(self.measured_used_mib),
        )

    def new_ids(self) -> tuple[str, str]:
        """`(vm_id, lima_name)`: two independent random values."""
        return f"vm-{self.random_hex(4)}", self.lima.name(f"arp-{self.random_hex(4)}")

    async def wait_health(
        self, client: GuestClient, accept: Callable[[Health], bool], *, timeout: float = HEALTH_TIMEOUT_S
    ) -> Health:
        """Poll `GET /v1/health` every 100 ms until `accept(health)`; `vm_health_timeout` after `timeout`.

        A `broken` guest fails at once (`vm_broken`); an answer that is neither accepted nor broken (for example
        assigned to another workgroup) fails with `vm_health_unexpected`.
        """
        deadline = self.clock() + timeout
        while True:
            try:
                health = await client.health(timeout=HEALTH_CALL_S)
            except GuestError:
                health = None
            if health is not None:
                if accept(health):
                    return health
                raise RunnerError("vm_broken" if health.state == "broken" else "vm_health_unexpected")
            if self.clock() >= deadline:
                raise RunnerError("vm_health_timeout")
            await self.sleep(HEALTH_POLL_S)


def failure_fields(vm_id: str, exc: RunnerError) -> dict[str, str | int]:
    """Log fields of a failed VM step: the code, and the guest's own code when the guest refused."""
    fields: dict[str, str | int] = {"vm_id": vm_id, "code": exc.code}
    if isinstance(exc, GuestRefused):
        fields["error"] = exc.error
    return fields


def scrub_param(instance_dir: str) -> bool:
    """Blank the control-token parameter in the instance's `lima.yaml`; True when a value was removed."""
    path = Path(instance_dir) / "lima.yaml"
    text = path.read_text(encoding="utf-8")
    scrubbed = _PARAM_LINE_RE.sub(lambda match: match.group(1) + ' ""', text)
    if scrubbed == text:
        return False
    part = path.with_name("lima.yaml.part")
    part.write_text(scrubbed, encoding="utf-8")
    part.chmod(path.stat().st_mode & 0o777)
    part.replace(path)
    return True


def operator_root_params(instance_dir: str, on: bool) -> dict[str, str]:
    """`{OPERATOR_ROOT_PARAM: "on"|"off"}` when the instance's `lima.yaml` declares that parameter (a golden of the
    ADR-465 addendum), otherwise nothing: Lima refuses to start an instance with a parameter its template does not use,
    and the guest of an older golden would not read it (it keeps the root rule it was built with). A `lima.yaml` that
    cannot be read is a `RunnerError` - `CONFIG_MISSING` when there is none (`VmEnv.guest_params` then checks whether
    the instance still exists), `vm_config_unreadable` otherwise: the start must not go ahead without the parameter,
    or the guest would boot with the value of an earlier start (fail closed)."""
    path = Path(instance_dir) / "lima.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RunnerError(CONFIG_MISSING) from None
    except (OSError, UnicodeDecodeError):
        raise RunnerError("vm_config_unreadable") from None
    if _OPERATOR_ROOT_DECLARED_RE.search(text) is None:
        return {}
    return {OPERATOR_ROOT_PARAM: "on" if on else "off"}


def _unassigned(health: Health) -> bool:
    return health.state == "unassigned"


GIB = 1024**3


async def clone_disk_gib(env: VmEnv, golden: GoldenRef, cpus: int) -> int:
    """The disk a new VM of `cpus` cores gets as a clone of `golden`: exactly the disk of its cores on the device's
    class (15 GiB per core, `VmSettings.disk_of`), but never less than the golden's own disk, read from Lima before
    every clone and never assumed. Lima grows a clone and never shrinks it ("shrinking the disk ... is not
    supported", every start on class M5 on 2026-12-15): a golden built before the 15 GiB images (a mixed upgrade,
    until the device built its new golden) gives its clones its larger disk, and the row, the in-flight booking and
    the disk room count that larger disk (`vm.clone_disk`), never the smaller one of the cores. The same rule as the
    work VMs' bases (`agent_runner.workvm.manager.WorkVms._clone_disk`)."""
    wanted = env.settings.disk_of(cpus)
    # a shared golden cache (`cache-golden-<tag>`, `image adopt`) lies outside the runner's prefix: `get` refuses it,
    # `shared` reads it, as `golden.Builder.adopt` does; every other golden is the runner's own instance
    read = env.lima.shared if golden.lima_name.startswith(SHARED_PREFIX) else env.lima.get
    found = await env.blocking(read, golden.lima_name)
    base = 0 if found is None else -(-found.disk_bytes // GIB)
    if base <= wanted:
        return wanted
    env.log("vm.clone_disk", {"golden": golden.lima_name, "cpus": cpus, "booked_gib": base, "cores_gib": wanted})
    return base


class Provisioner:
    """Clone + start + health of one VM (see the module docstring)."""

    def __init__(self, env: VmEnv) -> None:
        self.env = env

    async def create(
        self,
        golden: GoldenRef,
        *,
        vm_id: str,
        token: str,
        before_clone: Callable[[str], Awaitable[None]] | None = None,
        cpus: int | None = None,
        disk_gib: int | None = None,
    ) -> str:
        """Provision a VM of `cpus` cores (a size of the device class's table - 1, 2, 4, 8, 12 on M6; 1, 2, 4, 8, 16 on
        M5 -, with RAM and disk from that row; None: the hub's `decisions.vm_size.cpus`); returns its
        Lima name. Retries once under a new name, then `vm_start_failed`. `disk_gib` is the clone's disk as the caller
        booked it (`clone_disk_gib`); None: read here the same way.

        `before_clone(name)` runs before each clone (the hot path records the name in the row first, so the row
        always names the instance that may exist).
        """
        env = self.env
        for attempt in range(1, CLONE_ATTEMPTS + 1):
            if env.stopping():
                env.log("vm.start_skipped", {"vm_id": vm_id, "attempt": attempt, "code": "stopping"})
                break
            name = env.lima.name(f"arp-{env.random_hex(4)}")
            if before_clone is not None:
                await before_clone(name)
            guard = env.guard(name)
            try:
                cores = env.settings.cpus if cpus is None else cpus
                disk = await clone_disk_gib(env, golden, cores) if disk_gib is None else disk_gib
                await self._provision(golden, name, token, guard=guard, cpus=cores, disk_gib=disk)
            except (RunnerError, OSError) as exc:
                env.start_failures += 1
                code = exc.code if isinstance(exc, RunnerError) else "vm_files"
                env.log("vm.start_failed", {"vm_id": vm_id, "lima_name": name, "attempt": attempt, "code": code})
                if isinstance(exc, LimaError) and exc.detail:
                    env.log("vm.lima_detail", {"lima_name": name, "operation": exc.operation})
                with contextlib.suppress(LimaError):
                    await env.destroy(name)
                continue
            except BaseException:
                # Cancelled (daemon stop) or an unexpected error: `limactl clone/start` may still run in its thread.
                env.log("vm.start_abandoned", {"lima_name": name})
                with contextlib.suppress(LimaError):
                    # Shielded: a second cancellation ends the wait, never the deletion in the worker thread.
                    await asyncio.shield(asyncio.ensure_future(env.destroy(name)))
                raise
            return name
        raise RunnerError("vm_start_failed")

    async def _provision(
        self, golden: GoldenRef, name: str, token: str, *, guard: threading.Lock, cpus: int, disk_gib: int
    ) -> None:
        env = self.env

        def locked(call: Callable[..., Any]) -> Callable[..., Any]:
            def run(*args: Any, **kwargs: Any) -> Any:
                with guard:
                    return call(*args, **kwargs)

            return run

        # cores, RAM and disk of the cores on this device's class (ADR-1085 D3): the golden has the disk of one package,
        # grown here; a larger golden of an older build gives its own disk (`clone_disk_gib`)
        sets = [
            f".cpus = {cpus}",
            f'.memory = "{memory_gib(env.settings.memory_of(cpus))}GiB"',
            f'.disk = "{disk_gib}GiB"',
        ]
        await env.blocking(locked(env.lima.clone), golden.lima_name, name, sets=sets)
        params = {TOKEN_PARAM: token, **await env.guest_params(name)}
        await env.blocking(locked(env.lima.start), name, params=params)
        directory = await env.instance_dir(name)
        if not await env.blocking(scrub_param, directory):
            raise RunnerError("vm_param_scrub")
        async with env.client_factory(await env.socket_path(name), token) as client:
            await env.wait_health(client, _unassigned)


class Slots:
    """The disk of the workgroup VMs being started and the lock their checks and claims run under
    (`VmManager._slot`)."""

    def __init__(self, env: VmEnv) -> None:
        self.env = env
        # Held from a capacity check to its claim (`VmManager.reserved` for clones and restarts): the check awaits the
        # store, so without it two claimants could both take the last free room. It is the device's one transaction
        # (`Admission.lock`), so the work VMs never claim the same RAM meanwhile.
        self.lock = env.admission.lock
        self.disk_reserved = 0
        """GiB of the clones and restarts of workgroup VMs from the check under `lock` until each start ended
        (`VmManager._slot`), charged as every start (`diskfit.start_gib`): the measured free space does not show them
        yet. Counted in `disk_room_mib` and, through `Admission.pending_disk`, in the work VMs' disk room
        (`disk_in_flight`)."""

    def disk_in_flight(self) -> int:
        """GiB of workgroup VMs being started (`disk_reserved`): the device's `Admission.pending_disk`, which every
        area's disk room counts (ADR-1085 D3; review 1 of #1306: a restart's disk was invisible to the work VMs)."""
        return self.disk_reserved

    async def disk_room_mib(self) -> int | None:
        """The device's last physical check of a workgroup VM's disk before it is cloned or started again: the hub's
        rule with the hub's constants (ADR-2928, `agent_runner.vm.diskfit`), on what is measured now - the free space
        of the VM volume's container less its reserve (`diskfit.reserve_mib`) less the VMs being started on the device
        that the free space does not show yet, the workgroup VMs (`disk_in_flight`) and the other areas' VMs
        (`Usage.disk_starting_gib`), each charged as a start (`diskfit.start_gib`). Never what running disks could
        still take, never a number of VMs. A device with work VMs reports the container's figures itself
        (`VmEnv.figures`): then exactly those, as the hub reads them. None: the free space is not known (the hub's
        judgement stands). Call it under `lock`."""
        measured = await self.env.figures()
        free = measured.get(CONTAINER_FREE)
        if free is None:
            free = self.env.disk_free_mib()
        if free is None:
            return None
        starting = self.disk_in_flight() + (await self.env.other_usage()).disk_starting_gib
        return free - diskfit.reserve_mib(measured.get(CONTAINER_SIZE)) - 1024 * starting
