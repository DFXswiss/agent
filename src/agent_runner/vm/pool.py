"""Warm pool and clone provisioning (docs/platform/spec/05-runner.md sections 3.2, 3.3, 4.5; ADR-009).

`Provisioner.create(golden, pool=..., cpus=N)` makes one VM of N cores, `2048 * N` MiB RAM and `15 * N` GiB disk
(`agent_runner.vm_size`; a pool VM has the pool's `decisions.vm_size.cpus`; the golden has the disk of one package,
which the clone grows) from the ready golden:

1. `limactl clone --tty=false --set .cpus=N --set .memory="XGiB" --set .disk="DGiB" [--set <self-test provisioning>]
   <golden>
   <prefix>arp-<8 hex>` (APFS clone, ~0.05 s). The Lima name and the `vm-<8 hex>` ID are independent random values.
2. `limactl start -y --set '.param.AGENT_GUEST_CONTROL_TOKEN="<token>"' <name>`: 32 random bytes (b64u) handed to
   the guest before boot; `agent-guest-harden.service` installs it as `/etc/agent-guest/control-token`. Lima writes
   the parameter into the instance's `lima.yaml`; the runner blanks it there right after the start, so the token is
   kept only in memory, in `$AGENT_RUNNER_HOME/vm/<vm_id>.token` (0600) and as hash in `runner.vm`. A golden whose
   template declares `AGENT_GUEST_OPERATOR_ROOT` also gets `--set '.param.AGENT_GUEST_OPERATOR_ROOT="on|off"'`
   (`VmSettings.operator_root`, `operator_root_params`; ADR-465 addendum), here and at every restart
   (`lifecycle`); it is no secret and stays in `lima.yaml`, so every boot of the instance applies the last value.
3. `GET /v1/health` through the forwarded socket every 100 ms until `state:"unassigned"` (30 s).
4. Pool VMs only: the sandbox self-test (section 4.5). It comes in as a one-time Lima system provisioning step of
   the pool clone (the Lima default user of a hardened clone has no root unless the device switches the operator's
   root on, ADR-465 addendum; the step needs none and runs before anything is assigned)
   (`SELFTEST_SET`): at first boot it starts a transient unit after `agent-guest-api.service` that runs
   `agent_guest.sandbox.selftest` and leaves the JSON result in `/run/agent-pool-selftest/result.json`. The runner
   reads it with `limactl shell`; a failed or missing result deletes the VM, so a broken VM is never assigned. A
   guard file keeps it from running again on a later boot. Clones on the hot path never carry it.

Clone or start failure (section 3.3): the half-created instance is deleted (`limactl delete -f`) and the clone is
retried once under a new name; a second failure raises `vm_start_failed` (`start_failures` counts every failed
attempt for `agent_runner_vm_start_failures_total`).

Interrupted provisioning (daemon stop, decisions KOR-03): an instance being created must never outlive the runner's
control. Once the daemon is stopping (`VmEnv.stopping`) no clone is started and no failed clone is retried; a stop
signal to the process group fails a running `limactl start`, whose instance is then deleted like any failure.
When the provisioning task is cancelled (or fails unexpectedly) while `limactl clone/start` still runs in its worker
thread, the instance is deleted in a worker thread as well. Every `limactl clone/start` of a provisioning and every
deletion (`VmEnv.destroy`, also the hot path's and the pool's own cleanup) take the instance's lock in their worker
thread, so `limactl delete -f` does not race a `limactl start` that is still bringing the instance up, and the deletion
completes even when the task is cancelled again (the interpreter joins the worker threads before it exits). Left over
anyway: a VM of a daemon killed with SIGKILL, or of a clone whose queued work item had not yet taken the lock when the
deletion took it; neither has a row, and the startup reconciliation deletes it before any other VM work
(`VmManager.reconcile`).

`Pool` keeps the hub's `pool.session` (`Config.pool_size`, the device state's decisions, ADR-820) neutral running
clones while the hub's device state names warm reserve VMs (`warm_pool`, the switch `warm_vm_pool`, ADR-1824;
`VmEnv.warm_pool`, `VmEnv.pool_size`); otherwise it keeps none, `take` hands none out and `purge` gives back the ready
ones, and a session's VM is cloned on demand: `refill()` (asynchronous, at most 2 clones in parallel, only while a
slot is free, never on the hot path), `take(...)` (hot path: the oldest pool VM of the ready golden, only for a
placement whose `vm_cpus` are the pool's `decisions.vm_size.cpus` - another size is cloned fresh -, `POST /v1/assign`,
row `assigning` -> `running`) and `purge(...)` (pool VMs of a retired golden or of another size than
`decisions.vm_size.cpus` are deleted, so the pool follows the setting, HOT-32).

`VmEnv` bundles every collaborator (Lima, store, settings, token files, guest client factory, clocks, random
sources, the `vm_state` sink, the log, the usage of other runner areas and the host facts of the capacity report), so
the unit tests inject all of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner import decisions, vm_size
from agent_runner.admission import SESSION, Admission
from agent_runner.config import Config
from agent_runner.errors import RunnerError
from agent_runner.guestlink import cursor
from agent_runner.guestlink.client import GuestClient, Health
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.vm import diskfit, records
from agent_runner.vm.capacity import (
    NO_USAGE,
    SLOT_STATES,
    Capacity,
    Usage,
    compute,
    vm_footprint_mib,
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
# A pool VM whose guest hangs must not eat the hot-path budget (0.1-0.5 s): the next pool VM or a clone follows.
ASSIGN_TIMEOUT_S = 2.0
SELFTEST_TIMEOUT_S = 300.0
SELFTEST_POLL_S = 0.5
SELFTEST_RESULT = "/run/agent-pool-selftest/result.json"
MAX_PARALLEL_FILLS = 2
CLONE_ATTEMPTS = 2
_PARAM_LINE_RE = re.compile(r"^(\s+" + TOKEN_PARAM + r":)[^\n]*$", re.MULTILINE)
OPERATOR_ROOT_PARAM = "AGENT_GUEST_OPERATOR_ROOT"
"""The operator's root in the guest (`VmSettings.operator_root`, ADR-465 addendum): `on` or `off` at every start;
`agent-guest-harden.service` writes the root rule only for `on`."""
_OPERATOR_ROOT_DECLARED_RE = re.compile(r"^[ \t]+" + OPERATOR_ROOT_PARAM + r":", re.MULTILINE)
# The value as Lima writes it into `lima.yaml`: quoted (`"on"`) or plain (`on`), empty when none was set, a comment
# after it allowed.
_OPERATOR_ROOT_VALUE_RE = re.compile(
    r"^[ \t]+" + OPERATOR_ROOT_PARAM + r":[ \t]*(?:\"([^\"\n]*)\"|'([^'\n]*)'|([^\s#\"']*))[ \t]*(?:#[^\n]*)?$",
    re.MULTILINE,
)
CONFIG_MISSING = "vm_config_missing"
"""`operator_root_params` of a directory without `lima.yaml` (`VmEnv.guest_params`)."""
UNREADABLE = "?"
"""`operator_root_booted` of a `lima.yaml` or a declared value that cannot be read: never the device's value, so the VM
counts as stale (fail closed)."""

# Runs as root at the first boot of a pool clone (Lima system provisioning; see the module docstring). The inner
# program waits for the guest API (the self-test checks that port 7700 is reachable), runs the self-test and moves
# its JSON result into place; the runner only reads the result (no secret in it).
_SELFTEST_INNER = """out=/run/agent-pool-selftest
i=0
until curl -fsS --max-time 2 -o /dev/null http://127.0.0.1:7700/v1/health; do
  i=$((i+1)); [ "$i" -ge 300 ] && break; sleep 0.2
done
cd /opt/agent-guest && python3 -E -s -m agent_guest.sandbox.selftest >"$out/result.part" 2>"$out/stderr"
echo "$?" >"$out/exit"
mv -f "$out/result.part" "$out/result.json"
"""
SELFTEST_SCRIPT = (
    "#!/bin/sh\n"
    "set -u\n"
    "guard=/var/lib/agent-guest/pool-selftest.started\n"
    '[ -e "$guard" ] && exit 0\n'
    "install -d -m 0755 /run/agent-pool-selftest\n"
    'install -d -m 0755 "$(dirname "$guard")" && touch "$guard"\n'
    "systemd-run --no-block --quiet --unit=agent-pool-selftest --property=Type=oneshot"
    " --property=After=agent-guest-api.service /bin/sh -c '" + _SELFTEST_INNER.replace("'", "'\\''") + "'\n"
)
SELFTEST_SET = ".provision += [" + json.dumps({"mode": "system", "script": SELFTEST_SCRIPT}) + "]"

Sink = Callable[[dict[str, Any]], Awaitable[None]]
Log = Callable[[str, dict[str, str | int]], None]
ClientFactory = Callable[[str, str], GuestClient]


async def _no_sink(_body: dict[str, Any]) -> None:
    return None


def _no_log(_name: str, _fields: dict[str, str | int]) -> None:
    return None


def _not_stopping() -> bool:
    return False


def _not_central() -> bool:
    return False


def _no_warm_pool() -> bool | None:
    return False


def _readable() -> bool:
    return False


WARM_POOL_FIELD = "warm_pool"
"""The field of the device state that names whether this device keeps warm reserve VMs (ADR-1824)."""
WARM_POOL_KEY = "warm_pool"
"""The `runner.sync_state` key with the state of the hub's `warm_pool` the VM manager applied last (`on`, `off`,
`unknown` or `unreadable`, `warm_pool_state`; written at each change by `VmManager.refill`, absent before its first
pass): what `pool status` and `status` report, since they run without the daemon's device state."""


def warm_pool_size(size: int, warm: str | None) -> int:
    """The warm VMs a device keeps by the recorded state of the hub's switch (`WARM_POOL_KEY`): `size` only while it is
    `on`, none otherwise (ADR-1824)."""
    return size if warm == "on" else 0


def warm_pool_named(desired: Mapping[str, Any] | None) -> bool | None:
    """Whether the hub's device state names warm reserve VMs (`warm_pool`, the switch `warm_vm_pool`, ADR-1824): True
    only for `true`; None while the daemon has no device state yet (after its start: the pool neither fills nor drains
    until the hub named it, so a restart never throws a warm VM away nor clones one); False for `false`, for a device
    state without the field (an older hub) and for any other value - then the device creates VMs only on demand; a value
    that is no boolean is moreover reported (`warm_pool_unreadable`). The hub decides (rule E-76); the device keeps no
    reserve of its own."""
    if desired is None:
        return None
    return desired.get(WARM_POOL_FIELD) is True


def warm_pool_unreadable(desired: Mapping[str, Any] | None) -> bool:
    """True when the device state names `warm_pool` with a value that is no boolean (ADR-1824, ADR-820 §4 and §5): the
    device keeps no reserve, as for false, and says so visibly (`warm_pool_state` `unreadable`, logged with
    `cause=decision_missing`), never as a silent off. An absent field (an older hub) is no such value."""
    return desired is not None and WARM_POOL_FIELD in desired and not isinstance(desired[WARM_POOL_FIELD], bool)


def warm_pool_state(warm: bool | None, unreadable: bool) -> str:
    """The state of the hub's switch as the device applies it, logged and recorded (`WARM_POOL_KEY`): `on`, `off`,
    `unknown` (no device state yet) or `unreadable` (a value that is no boolean, kept off; `warm_pool_unreadable`)."""
    if unreadable:
        return "unreadable"
    return "on" if warm is True else "off" if warm is False else "unknown"


def warm_pool_fields(state: str) -> dict[str, str | int]:
    """The fields of the log line of a change of `state`: an unreadable value is a visible `decision_missing`."""
    return {"state": state, "cause": "decision_missing"} if state == "unreadable" else {"state": state}


async def _no_usage() -> Usage:
    return NO_USAGE


def _unknown() -> int | None:
    return None


def _not_measured(_lima_name: str) -> int | None:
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
CONTAINER_GROWTH = "disk_container_growth_mib"
CONTAINER_EXPECTED = "disk_container_expected_mib"
CONTAINER_SIZE = "disk_container_size_mib"
"""The measured container figures of the heartbeat (`diskfit.Figures.heartbeat`, DISK-MEASURED.md)."""


@dataclass(frozen=True)
class VmSettings:
    cpus: int
    """The cores of a pool VM (`decisions.vm_size.cpus`); a new workgroup VM has the `vm_cpus` of its placement."""
    memory_mib: int
    """The RAM of a pool VM: twice its cores in GiB (`agent_runner.vm_size`)."""
    disk_gib: int
    memory_reserve_mib: int | None
    """The host reserve when set; None: the rule of every device (`capacity.host_reserve_mib`)."""
    vm_idle_seconds: int
    pool_size: int
    """`Config.pool_size`: the ready VMs of the warm pool as the hub decides them (`pool.session` of the device state's
    decisions, ADR-820; 0 holds it empty). Unit tests also build settings with other values to isolate a scenario."""
    operator_root: bool = False
    """`Config.guest_operator_root`: the value of `OPERATOR_ROOT_PARAM` at every start (`guest_params`); off unless
    the device says on (ADR-465 addendum)."""
    vm_class: str = vm_size.DEFAULT_CLASS
    """`Config.vm_class`: the class of the device (`vm.device_class`), the size table of every workgroup VM and pool VM
    it creates (`memory_of`, `disk_of`)."""

    @classmethod
    def from_config(cls, config: Config) -> VmSettings:
        """The settings of the daemon: the hub's decisions read where they are used (`DecidedVmSettings`)."""
        return DecidedVmSettings(config)

    def size_known(self) -> bool:
        """Whether the size of a pool VM is known (`cpus`, `memory_mib`, `disk_gib`); always for fixed settings."""
        return True

    def pool_known(self) -> bool:
        """Whether the size of the warm pool is known (`pool_size`); always for fixed settings."""
        return True

    def memory_of(self, cpus: int) -> int:
        """The RAM of a new VM of `cpus` cores on this device (its class's table; a size that is to get all the device's
        VM memory, 12 cores on M6, gets 2 GiB per core until that is built - ADR-1085 "What stays open")."""
        return vm_size.memory_mib(cpus, self.vm_class)

    def disk_of(self, cpus: int) -> int:
        """The disk of a new VM of `cpus` cores on this device (its class, ADR-1085 D3)."""
        return vm_size.disk_gib(cpus, self.vm_class)

    def current_size(self, row: VmRow) -> bool:
        """True when the VM has the pool's size (`decisions.vm_size.cpus`; HOT-32: a pool VM of an older size is
        replaced)."""
        return has_size(row, self.cpus, self.vm_class)


class DecidedVmSettings(VmSettings):
    """The settings of the daemon's VM manager (ADR-820, WP-00): the hub's decisions of `Config` read at each use - the
    pool's size when the pool fills or hands out a VM, a new VM's size when one is made, the idle time when the idle
    pass runs, operator root when a VM starts. So the manager starts and keeps its running VMs (health, idle stop,
    heartbeat) while a decision is missing; the work that needs the missing one is refused (`decision_missing
    <field>`): no pool VM, no VM of the pool's size, no slots counted in a size of its own."""

    _config: Config

    def __init__(self, config: Config) -> None:
        object.__setattr__(self, "_config", config)
        object.__setattr__(self, "memory_reserve_mib", config.memory_reserve_mib)
        object.__setattr__(self, "vm_class", config.vm_class)

    @property
    def cpus(self) -> int:
        return self._config.vm_pool_cpus

    @property
    def memory_mib(self) -> int:
        return self._config.vm_pool_memory_mib

    @property
    def disk_gib(self) -> int:
        return self._config.vm_disk_gib

    @property
    def pool_size(self) -> int:
        return self._config.pool_size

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

    def pool_known(self) -> bool:
        try:
            return self.pool_size >= 0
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
    admission: Admission = field(default_factory=_admission)
    """The device's one admission (`agent_runner.admission`, shared with the work VMs): its transaction (`lock`, the
    pool's slot lock), the order of the kinds (fewest active first), CPU; default: idle CPU."""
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
    central: Callable[[], bool] = _not_central
    """This installation is a central executor now (`central.role.current`, ADR-538 section 1): it runs no session VM,
    so it keeps no warm one (`pool_size`); default: never."""
    warm_pool: Callable[[], bool | None] = _no_warm_pool
    """Whether the hub's device state names warm reserve VMs (`warm_pool_named` of the newest device state, ADR-1824):
    True keeps `VmSettings.pool_size`, False keeps none and gives back the ready ones, None (no device state yet) holds
    the pool as it is. Default: False, VMs only on demand."""
    warm_pool_unreadable: Callable[[], bool] = _readable
    """Whether the newest device state names `warm_pool` with a value that is no boolean (`warm_pool_unreadable`):
    `warm_pool` is False then, and the change is logged as `decision_missing`. Default: never."""
    guest_links: SessionLinks | None = None
    """The session VMs' own links to the hub (`vm.guest_hub`, ML-06 second part): the health pass asks a VM whose link
    the hub reads `live` no more until the hub's bound, and a deletion ends the VM's links. Default: none, every VM is
    asked as before."""

    def pool_size(self) -> int:
        """The warm VMs to keep now: `VmSettings.pool_size` while the hub names warm reserve VMs (`warm_pool`), none
        otherwise and none while this installation is a central executor."""
        if self.central() or self.warm_pool() is not True:
            return 0
        if not self.settings.pool_known() or not self.settings.size_known():  # ADR-820: no pool without them
            return 0
        return self.settings.pool_size

    def pool_unknown(self) -> bool:
        """True while the device state has not named `warm_pool` yet (`warm_pool` is None) on a device whose pool would
        otherwise hold VMs: the pool fills nothing and gives nothing back until the hub named it (`Pool.purge`)."""
        if self.central():
            return False
        # without the hub's pool size or the pool's VM size (ADR-820) the pool fills nothing and gives nothing back
        if not self.settings.pool_known() or not self.settings.size_known():
            return True
        return self.settings.pool_size > 0 and self.warm_pool() is None

    # -- helpers shared by pool and lifecycle ------------------------------------------------------------------

    async def emit(self, row: VmRow, **extra: Any) -> None:
        """Report the row's state to the `vm_state` sink (outbox item, 03-api.md section 6.1); `extra` adds the
        optional `upgrade` or `replaced_by` (ADR-093 section 3). `disk_gib` is the row's own disk (`records.disk_of`:
        the disk of its cores, or of a larger golden its clone got), never the pool size's: the hub reserves a new
        session VM's disk by it until the device measured it (`agent_hub.scheduler.diskroom`, review 1 of #1855)."""
        await self.sink(
            {
                "vm_id": row.id,
                "wg_id": row.wg_id,
                "state": row.state,
                "golden_version": row.golden_version,
                "cpus": row.cpus,
                "memory_mib": row.memory_mib,
                "disk_gib": await records.disk_of(self.db, row.id),
                "at": format_time(self.now()),
                **extra,
            }
        )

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

    async def operator_root_stale(self, name: str) -> bool:
        """True when the guest of instance `name` booted with another operator-root value than the device's now, or its
        value cannot be read (`operator_root_booted`), or the lookup failed (`LimaError`: fail closed); False for a
        golden without the parameter or an instance that no longer exists (its client cannot be reached either, so
        `take` deletes it all the same)."""
        try:
            directory = await self.instance_dir(name)
        except LimaError:
            return True
        except RunnerError:  # vm_instance_missing
            return False
        booted = await self.blocking(operator_root_booted, directory)
        return booted is not None and booted != ("on" if self.settings.operator_root else "off")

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

    async def delete(self, row: VmRow, *, expect: Sequence[str] = (), replaced_by: str | None = None) -> VmRow | None:
        """Delete the instance, mark the row `deleted`, remove token file and journal cursor; `replaced_by` names the
        VM that took over (reported with the `deleted` state, ADR-093 section 3).

        With `expect` the row is claimed first (only from those states; None when another task moved it), so a pool
        VM that was just taken for a workgroup is never deleted under it.
        """
        if expect:
            claimed = await records.transition(self.db, row.id, expect, state="deleted")
            if claimed is None:
                return None
            return await self.finish_delete(row, claimed)
        await self.destroy(row.lima_name)
        report = None if replaced_by is None else {"replaced_by": replaced_by}
        return await self._forget(row, await self.set_state(row, "deleted", report=report))

    async def finish_delete(self, row: VmRow, claimed: VmRow) -> VmRow:
        """The rest of a deletion whose row was claimed `deleted` already (`delete` with `expect`, `Pool.claim_ready`):
        report the state, destroy the instance, remove its token file and journal cursor."""
        await self.emit(claimed)
        await self.destroy(row.lima_name)
        return await self._forget(row, claimed)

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
        known = self.settings.size_known()
        found = compute(
            physical_mib=self.physical_mib(),
            reserve_mib=self.settings.memory_reserve_mib,
            vm_memory_mib=self.settings.memory_mib if known else 0,
            vms=await records.slot_rows(self.db),
            in_flight=in_flight,
            other=other + Usage(settling_mib=self.admission.settling_mib(alive)),
            measured_used_mib=await self.blocking(self.measured_used_mib),
        )
        # no slots in a size of the device's own while the hub names no `vm_size` (ADR-820): the hub places no VM
        return found if known else replace(found, slots_total=0, slots_free=0, slots_yielding=0)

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


def operator_root_booted(instance_dir: str) -> str | None:
    """The `OPERATOR_ROOT_PARAM` value in the instance's `lima.yaml` - what its guest booted with at its last start
    (`""` when none was set) - or None when the template does not declare it. `UNREADABLE` when the file or the
    declared value cannot be read: never the device's value, so the VM counts as stale (fail closed)."""
    try:
        text = (Path(instance_dir) / "lima.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return UNREADABLE
    match = _OPERATOR_ROOT_VALUE_RE.search(text)
    if match is None:
        return UNREADABLE if _OPERATOR_ROOT_DECLARED_RE.search(text) else None
    return next(value for value in match.groups() if value is not None)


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
    """Clone + start + health (+ self-test) of one VM (see the module docstring)."""

    def __init__(self, env: VmEnv) -> None:
        self.env = env

    async def create(
        self,
        golden: GoldenRef,
        *,
        vm_id: str,
        token: str,
        pool: bool,
        before_clone: Callable[[str], Awaitable[None]] | None = None,
        cpus: int | None = None,
        disk_gib: int | None = None,
    ) -> str:
        """Provision a VM of `cpus` cores (a size of the device class's table - 1, 2, 4, 8, 12 on M6; 1, 2, 4, 8, 16 on
        M5 -, with RAM and disk from that row; None: the pool's `decisions.vm_size.cpus`); returns its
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
                await self._provision(golden, name, token, pool=pool, guard=guard, cpus=cores, disk_gib=disk)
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
        self, golden: GoldenRef, name: str, token: str, *, pool: bool, guard: threading.Lock, cpus: int, disk_gib: int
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
        if pool:
            sets.append(SELFTEST_SET)
        await env.blocking(locked(env.lima.clone), golden.lima_name, name, sets=sets)
        params = {TOKEN_PARAM: token, **await env.guest_params(name)}
        await env.blocking(locked(env.lima.start), name, params=params)
        directory = await env.instance_dir(name)
        if not await env.blocking(scrub_param, directory):
            raise RunnerError("vm_param_scrub")
        async with env.client_factory(await env.socket_path(name), token) as client:
            await env.wait_health(client, _unassigned)
        if pool:
            await self._selftest(name)

    async def _selftest(self, name: str) -> None:
        env = self.env
        deadline = env.clock() + SELFTEST_TIMEOUT_S
        while True:
            result = await env.blocking(env.lima.shell, name, ["cat", SELFTEST_RESULT], check=False)
            if result.returncode == 0:
                break
            if env.clock() >= deadline:
                raise RunnerError("vm_selftest_failed", "timeout")
            await env.sleep(SELFTEST_POLL_S)
        try:
            report = json.loads(result.stdout)
        except ValueError:
            report = None
        if not isinstance(report, dict) or report.get("ok") is not True:
            raise RunnerError("vm_selftest_failed", "result")


class Pool:
    """The warm pool (see the module docstring)."""

    def __init__(
        self,
        env: VmEnv,
        provisioner: Provisioner,
        *,
        on_change: Callable[[], None],
        reserved: Callable[[], int],
    ) -> None:
        self.env = env
        self.provisioner = provisioner
        self.filling = 0
        self._on_change = on_change
        self._reserved = reserved
        # Held from a capacity check to its claim (`filling` here, `VmManager.reserved` for clones and restarts): the
        # check awaits the store, so without it two claimants could both take the last free slot. It is the device's
        # one transaction (`Admission.lock`), so the work VMs never claim the same RAM meanwhile.
        self.slot_lock = env.admission.lock
        self._pool_disks: dict[str, int] = {}
        """`pool_disk_gib` per golden version."""
        self.disk_reserved = 0
        """GiB checked under `slot_lock` that the store's rows do not show yet (`VmManager._slot`): the disk of a clone
        until its row holds it, the growth of a restart until it ends, each as a start is charged
        (`diskfit.start_gib`). Counted in `disk_room_gib` and, through
        `Admission.pending_disk`, in the work VMs' disk room (`disk_in_flight`)."""

    async def pool_disk_gib(self, golden: GoldenRef) -> int:
        """The disk a pool VM cloned from `golden` gets (`clone_disk_gib` at the pool's cores), read from Lima once per
        golden version and kept: the hand-out (`take`) makes no Lima call on the hot path."""
        found = self._pool_disks.get(golden.version)
        if found is None:
            found = await clone_disk_gib(self.env, golden, self.env.settings.cpus)
            self._pool_disks = {golden.version: found}  # one golden at a time: an older version's figure goes
        return found

    def disk_in_flight(self) -> int:
        """GiB of workgroup VMs in flight that no row shows yet (`disk_reserved` and the pool VMs being filled): the
        device's `Admission.pending_disk`, which every area's disk room counts (ADR-1085 D3; review 1 of #1306: a
        restart's growth was invisible to the work VMs)."""
        filling = self.filling * diskfit.start_gib(self.env.settings.disk_gib) if self.filling else 0
        return self.disk_reserved + filling

    async def disk_room_gib(self, *, reserve: bool = False) -> int | None:
        """The device's last physical check of a new workgroup VM's disk, measured (owner order of 2026-12-19, #1855;
        `agent_runner.vm.diskfit`): the measured free space of the VM volume's container (`VmEnv.disk_free_mib`: what
        the host and every VM already wrote is out of it, so nothing of that is subtracted again) less what every disk
        of the device is expected to take (`diskfit.Disk.expected_bytes`, ADR-2928: what it really holds decides, not
        the size it could reach) - each workgroup VM row that is neither deleted nor stopped (a stopped VM cannot
        grow; what it wrote is out of the free space, and its restart books its disk again, `_restart_disk`;
        `diskfit.session_disks`), the other areas' VMs (`Usage.disk_gib`) and those in flight without
        a row (the clones and restarts of `disk_reserved`, the pool VMs being filled) as starts are charged.
        A device with work VMs reports the container's figures itself (`VmEnv.figures`, the work VM area's
        `disk_container_free_mib` and `disk_container_expected_mib`, which hold every disk of the device and the disk
        in flight): then exactly those, as the hub reads them. The same on every device class. The reserve is the
        hub's rule, so a start the hub granted is never refused for it; `reserve` takes it out as well, for a VM the
        hub did not ask for (`missing`). None: the free space is not known (the hub's judgement stands). Call it under
        `slot_lock`."""
        measured = await self.env.figures()
        if CONTAINER_FREE in measured and CONTAINER_GROWTH in measured:
            used = measured.get(CONTAINER_EXPECTED, measured[CONTAINER_GROWTH])
            kept = diskfit.reserve_mib(measured.get(CONTAINER_SIZE)) if reserve else 0
            return (measured[CONTAINER_FREE] - used - kept) // 1024
        free = self.env.disk_free_mib()
        if free is None:
            return None
        found = await records.disks(self.env.db)
        goldens = await records.golden_names(self.env.db)
        disks = await asyncio.to_thread(diskfit.session_disks, found, goldens, self.env.allocated_of, GIB_BYTES)
        rows = -(-sum(disk.expected_bytes for disk in disks) // GIB_BYTES)  # rounded up: no byte too many
        other = (await self.env.other_usage()).disk_gib
        kept = diskfit.reserve_mib(None) if reserve else 0
        return (free - kept) // 1024 - (rows + other + self.disk_in_flight())

    async def ready_disk_gib(self) -> int:
        """GiB of disk the ready pool VMs hold (state `pool`: unassigned, no workgroup and no session; a VM that boots
        has no row yet): what `claim_ready` can give back. Only measured and reported (WORK-DISK.md)."""
        return sum([await records.disk_of(self.env.db, row.id) for row in await records.live(self.env.db, "pool")])

    async def claim_ready(self) -> Callable[[], Awaitable[None]] | None:
        """Give the disk of the oldest ready pool VM back on the hub's order (the grant of a work start that only the
        pool's disk lets fit, WORK-DISK.md): its row is claimed `deleted` from the state `pool` alone (a VM a session
        just took is `assigning` and never claimed), so its disk counts as free at once. The caller holds `slot_lock`
        and books its own VM in the same hold, so no refill takes the disk meanwhile (`missing` reads the disk room
        under the same lock and finds none while the work VM holds it). Returns the rest of the deletion, which the
        caller runs after it left the lock; None when no ready pool VM is left."""
        for row in await records.live(self.env.db, "pool"):
            claimed = await records.transition(self.env.db, row.id, ("pool",), state="deleted")
            if claimed is None:
                continue
            self.env.log("vm.pool_yielded", {"vm_id": row.id, "disk_gib": await records.disk_of(self.env.db, row.id)})

            async def finish(row: VmRow = row, claimed: VmRow = claimed) -> None:
                await self.env.finish_delete(row, claimed)

            return finish
        return None

    async def missing(self, golden: GoldenRef | None, disk_gib: int | None = None) -> int:
        """Clones to start now: up to the pool size, at most 2 in flight, only into free slots, and only as many as the
        measured disk room holds with the disk each clone really gets (`disk_gib`, `clone_disk_gib`: a larger golden's
        own disk; None: the cores' disk)."""
        if golden is None or self.env.stopping():
            return 0
        ready = len(await records.live(self.env.db, "pool"))
        wanted = self.env.pool_size() - ready - self.filling
        if wanted > 0 and not await self.env.admission.cpu_ok(SESSION):
            return (
                0  # a warm VM for sessions starts by the sessions' CPU rule, never into a saturated host (Release 44)
            )
        capacity = await self.env.capacity(self.filling + self._reserved())
        # only room nobody holds or waits for: a warm VM is no reason to make work VMs give way (ADR-059 addendum 4),
        # and the waiting requests of the device's admission keep what they need (05-runner.md section 3.8)
        waiting = sum(ticket.memory_mib for ticket in self.env.admission.reserving())
        room = capacity.slots_free_now - -(-waiting // vm_footprint_mib(self.env.settings.memory_mib))
        found = max(min(wanted, MAX_PARALLEL_FILLS - self.filling, room), 0)
        disk = await self.disk_room_gib(reserve=True) if found else None
        if disk is not None:
            # a warm VM only where the reserve and one more start still fit beside it: what the space pass gives back
            # (`workvm.manager.WorkVms.space_pass`) is never filled again at once (ADR-2928)
            clone = diskfit.start_gib(disk_gib or self.env.settings.disk_gib)
            found = min(found, max(disk - diskfit.START_GIB, 0) // clone)
        return found

    async def purge(self, golden: GoldenRef | None) -> int:
        """Delete pool VMs of another golden, of another size than a new VM or booted with another operator-root value
        than the device's now (ADR-465 addendum: a device switched off never hands out a VM that still gives the runner
        account root); all when there is no golden or the pool is disabled - also when the hub's device state names no
        warm reserve VMs (`VmEnv.warm_pool` False, ADR-1824), but not while it has named nothing yet
        (`VmEnv.pool_unknown`). A pool VM is free by definition, the claim (`expect`) never takes one a session just
        took, so a VM `take` moved to `assigning` stays with its workgroup."""
        removed = 0
        settings = self.env.settings
        if not settings.size_known():  # no size from the hub (ADR-820): the pool is held as it is
            return 0
        disabled = self.env.pool_size() == 0 and not self.env.pool_unknown()
        wanted = None if golden is None or disabled else await self.pool_disk_gib(golden)
        for row in await records.live(self.env.db, "pool"):
            outdated = golden is None or row.golden_version != golden.version or disabled
            # of another disk than a clone of the golden gets now (#1858): a pool VM from before the 15 GiB per core,
            # or one whose row recorded the cores' disk while its golden was larger, also with the same golden
            resized = not settings.current_size(row) or (
                wanted is not None and await records.disk_of(self.env.db, row.id) != wanted
            )
            switched = not (outdated or resized) and await self.env.operator_root_stale(row.lima_name)
            if (outdated or resized or switched) and await self.env.delete(row, expect=("pool",)) is not None:
                if resized:
                    self.env.log("vm.pool_resized", {"vm_id": row.id, "cpus": row.cpus, "memory_mib": row.memory_mib})
                if switched:
                    self.env.log("vm.pool_operator_root", {"vm_id": row.id, "lima_name": row.lima_name})
                removed += 1
        return removed

    async def refill(self, golden: GoldenRef | None) -> int:
        """Fill the pool; returns the number of VMs added. A round with a failure ends the refill (retried later)."""
        added = 0
        while True:
            # the disk a clone of the golden gets, read from Lima before the slot lock (no Lima call under it)
            disk_gib = None if golden is None else await self.pool_disk_gib(golden)
            async with self.slot_lock:
                count = await self.missing(golden, disk_gib)
                if count == 0 or golden is None:
                    return added
                # Each clone boots with `START_CORES` (admission, Release 44): a second one only when the CPU still
                # admits it after the first, and the next admission sees both.
                admission, taken = self.env.admission, 0
                while taken < count and (taken == 0 or await admission.cpu_ok(SESSION)):
                    admission.booting()
                    taken += 1
                count = taken
                # Claimed under the slot lock, so a concurrent clone or restart sees them as used.
                self.filling += count
            results = await asyncio.gather(
                *(self.fill_one(golden, reserved=True) for _ in range(count)), return_exceptions=True
            )
            for result in results:
                if isinstance(result, BaseException) and not isinstance(result, Exception):
                    raise result
            done = sum(1 for result in results if isinstance(result, VmRow))
            added += done
            if done < len(results):
                return added

    async def fill_one(self, golden: GoldenRef, *, reserved: bool = False) -> VmRow:
        """Add one pool VM; `reserved` means the caller already counted it in `filling`."""
        env = self.env
        vm_id = f"vm-{env.random_hex(4)}"
        token = env.random_token()
        if not reserved:
            self.filling += 1
        larger = 0  # GiB of a golden's larger disk beyond the cores', booked while the clone has no row yet
        try:
            disk_gib = await clone_disk_gib(env, golden, env.settings.cpus)
            # no await between: atomic on the event loop
            larger = diskfit.start_gib(disk_gib) - diskfit.start_gib(env.settings.disk_gib)
            self.disk_reserved += larger
            name = await self.provisioner.create(golden, vm_id=vm_id, token=token, pool=True, disk_gib=disk_gib)
            written = False
            try:
                env.tokens.write(vm_id, token)
                written = True
                row = await records.insert(
                    env.db,
                    vm_id=vm_id,
                    lima_name=name,
                    golden_version=golden.version,
                    state="pool",
                    token_sha256=records.token_hash(token),
                    cpus=env.settings.cpus,
                    memory_mib=env.settings.memory_mib,
                    disk_gib=disk_gib,
                    created_at=env.now(),
                )
            except BaseException:
                with contextlib.suppress(LimaError):
                    await env.destroy(name)
                if written:
                    env.tokens.remove(vm_id)
                raise
        finally:
            self.filling -= 1
            self.disk_reserved -= larger
        # out of `filling` and in the store: it settles from here like a started VM (`Admission.settling_mib`)
        env.admission.settle(vm_footprint_mib(row.memory_mib), row.id)
        await env.emit(row)
        env.log("vm.pool_filled", {"vm_id": row.id, "lima_name": row.lima_name})
        return row

    async def take(self, golden: GoldenRef, org_id: str, wg_id: str, cpus: int | None = None) -> VmRow | None:
        """Hot path: assign the oldest pool VM of `golden` and of the pool's size to the workgroup; None when the pool
        has none, or when the placement asks for another size (`cpus`, the hub's `vm_cpus`, not the pool's
        `decisions.vm_size.cpus`: such a VM is cloned fresh).

        A pool VM that refuses the assignment or does not answer is deleted and the next one is tried, and so is one
        that booted with another operator-root value than the device's now (`VmEnv.operator_root_stale`).

        None as well while the pool keeps no VM (`VmEnv.pool_size` 0: the hub names no warm reserve VMs, ADR-1824): the
        session's VM is cloned on demand, and a warm VM left from before goes with the next `purge`.
        """
        env = self.env
        if env.pool_size() == 0 or not env.settings.size_known() or (cpus is not None and cpus != env.settings.cpus):
            return None
        while True:
            size = (env.settings.cpus, env.settings.memory_mib)
            try:
                disk = await self.pool_disk_gib(golden)
            except LimaError:  # the golden's disk is unknown: no pool VM is handed out, the start clones
                return None
            row = await records.take_pool(env.db, golden.version, org_id, wg_id, env.now(), size=size, disk_gib=disk)
            if row is None:
                return None
            try:
                if await env.operator_root_stale(row.lima_name):
                    # booted with the other operator-root value (ADR-465 addendum; the setting changed with the
                    # daemon's restart and no refill purged it yet): never handed out, deleted below like a VM that
                    # refuses the assignment, and the refill replaces it
                    raise RunnerError("vm_operator_root_stale")
                await env.emit(row)
                async with await env.client(row) as client:
                    await client.assign(row.id, org_id, wg_id, timeout=ASSIGN_TIMEOUT_S)
                running = await env.set_state(row, "running", expect=("assigning",), last_session_at=env.now())
            except BaseException as exc:
                # Also on cancellation or an unexpected error: the half-assigned VM must not hold the workgroup.
                with contextlib.suppress(Exception):
                    await env.delete(row)
                self._changed()
                if not isinstance(exc, (GuestError, RunnerError)):
                    raise
                env.log("vm.assign_failed", failure_fields(row.id, exc))
                continue
            # its session starts now: the guest begins to touch its memory, so it settles from here
            # (`Admission.settling_mib`, ADR-364 addendum of 2026-12-15)
            env.admission.settle(vm_footprint_mib(running.memory_mib), running.id)
            self._changed()
            return running

    def _changed(self) -> None:
        self._on_change()
