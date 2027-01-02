"""Fake Lima VMs with real guest control processes (VM-02 tests of pool, lifecycle and tasks).

`LimaWithGuests` extends the recorded-output `FakeLimactl` of `conftest.py`: `clone` writes the instance's
`lima.yaml` (with the empty control-token parameter of the golden template), `start` takes the token from the
`--set '.param.AGENT_GUEST_CONTROL_TOKEN="..."'` argument, writes it into `lima.yaml` like Lima does and boots a real
`agent_guest.control.ControlService` (GST-01) on `<instance dir>/sock/agent-guest.sock` with that token - the
`agent-guest-harden.service` step. `stop` halts the guest (its journal and assignment survive, as on the VM's disk),
`delete` removes it. The pool self-test result is answered from `selftest`.

Instance directories live in a short directory under /tmp (Unix socket paths are limited to 104 bytes on macOS).
"""

from __future__ import annotations

import asyncio
import grp
import json
import os
import re
import shutil
import threading
import uuid
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import psycopg
from psycopg.rows import dict_row

from agent_guest.config import load_config
from agent_guest.control import ControlService
from agent_runner.store.pool import open_pool
from agent_runner.vm import lima, records
from agent_runner.vm.capacity import NO_USAGE, Usage
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.lima import Lima
from agent_runner.vm.named import NamedVm, NewVm
from agent_runner.vm.pool import SELFTEST_RESULT, VmEnv, VmSettings
from agent_runner.vm.records import TokenStore, VmRow
from tests.platform.guest import cryptolib

from .conftest import SELFTEST_OK, FakeLimactl

T = TypeVar("T")
TOKEN_SET_RE = re.compile(r'^\.param\.AGENT_GUEST_CONTROL_TOKEN="([^"]*)"$')
PARAM_SET_RE = re.compile(r'^\.param\.([A-Z0-9_]+)="([^"]*)"$')
LIMA_YAML = """vmType: vz
cpus: 4
memory: 8GiB
param:
  AGENT_GUEST_CONTROL_TOKEN: ""
provision:
- mode: system
"""
"""`lima.yaml` of a golden before the ADR-465 addendum (no operator-root parameter)."""
LIMA_YAML_OPERATOR_ROOT = """vmType: vz
cpus: 4
memory: 8GiB
param:
  AGENT_GUEST_CONTROL_TOKEN: ""
  AGENT_GUEST_OPERATOR_ROOT: ""
provision:
- mode: system
"""
"""`lima.yaml` of a golden of the ADR-465 addendum (images/golden.yaml declares `AGENT_GUEST_OPERATOR_ROOT`)."""


@dataclass
class GuestFarm:
    """One real control process per running instance."""

    contracts: Path
    services: dict[str, ControlService] = field(default_factory=dict)
    homes: dict[str, Path] = field(default_factory=dict)
    # The guest sets the process umask (0o177) while it binds its sockets; in a real VM every guest is its own
    # process, here the guests of parallel clones start in threads of one process. Every file operation of the fake
    # (instance directories, `lima.yaml`, the guest's home and socket directory, deletion) and the whole boot hold
    # this lock, so no directory is created inside another guest's umask window (it would lack the search bit and
    # the guest could neither bind nor be reached: refill and the pool start path failed at once under load).
    lock: threading.RLock = field(default_factory=threading.RLock)

    def home(self, directory: Path) -> Path:
        return directory / "guest"

    def boot(self, name: str, directory: Path, token: str | None) -> ControlService:
        with self.lock:
            return self._boot(name, directory, token)

    def _boot(self, name: str, directory: Path, token: str | None) -> ControlService:
        home = self.home(directory)
        home.mkdir(parents=True, exist_ok=True)
        (directory / "sock").mkdir(parents=True, exist_ok=True)
        token_file = home / "control-token"
        if token:
            token_file.write_text(token, encoding="ascii")
        (home / "boot_id").write_text(str(uuid.uuid4()) + "\n", encoding="ascii")
        (home / "build.json").write_text(json.dumps({"landlock_abi": 4}), encoding="utf-8")
        (home / "install.json").write_text(json.dumps({"version": "2.1.330"}), encoding="utf-8")
        group = grp.getgrgid(os.getgid()).gr_name
        config = load_config(
            {
                "AGENT_GUEST_CONTROL_SOCKET": str(directory / "sock" / "agent-guest.sock"),
                "AGENT_GUEST_API_SOCKET": str(home / "api.sock"),
                "AGENT_GUEST_CONTROL_GROUP": group,
                "AGENT_GUEST_API_GROUP": group,
                "AGENT_GUEST_CONTROL_TOKEN_FILE": str(token_file),
                "AGENT_GUEST_JOURNAL": str(home / "state" / "journal.db"),
                "AGENT_GUEST_API_PORT": "0",
                "AGENT_GUEST_BUILD_FILE": str(home / "build.json"),
                "AGENT_GUEST_CLAUDE_INSTALL_FILE": str(home / "install.json"),
                "AGENT_GUEST_BOOT_ID_FILE": str(home / "boot_id"),
                "AGENT_GUEST_CONTRACTS": str(self.contracts),
                # the boot key's library, which a guest takes from its configured directory only (ADR-538 section 3)
                "AGENT_GUEST_CRYPTO_LIB": cryptolib.shared(),
            }
        )
        service = ControlService(config)
        service.start()
        self.services[name] = service
        self.homes[name] = home
        return service

    def halt(self, name: str) -> None:
        service = self.services.pop(name, None)
        if service is not None:
            service.stop()

    def close(self) -> None:
        for name in list(self.services):
            self.halt(name)


@dataclass
class LimaWithGuests(FakeLimactl):
    farm: GuestFarm | None = None
    selftest: tuple[int, str, str] = (0, SELFTEST_OK + "\n", "")
    # Instances whose guest does not come up at start (unhealthy VM).
    dead: set[str] = field(default_factory=set)
    starts: list[str] = field(default_factory=list)
    lima_yaml: str = LIMA_YAML
    """What `clone` writes: the template of the golden (`LIMA_YAML_OPERATOR_ROOT` for a golden of the addendum)."""
    operator_root: dict[str, str] = field(default_factory=dict)
    """Per instance: the `AGENT_GUEST_OPERATOR_ROOT` its guest booted with at the last start (as harden.sh reads it
    from the staged parameter: `""` when the start did not set it and `lima.yaml` holds none)."""

    def directory(self, name: str) -> Path:
        return Path(self.instance_dir(name))

    def _clone(self, args: list[str]) -> tuple[int, str, str]:
        assert self.farm is not None
        with self.farm.lock:
            return self._clone_locked(args)

    def _clone_locked(self, args: list[str]) -> tuple[int, str, str]:
        result = super()._clone(args)
        if result[0] == 0:
            directory = self.directory(args[-1])
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "lima.yaml").write_text(self.lima_yaml, encoding="utf-8")
        return result

    def _start_stop(self, args: list[str]) -> tuple[int, str, str]:
        assert self.farm is not None
        with self.farm.lock:
            return self._start_stop_locked(args)

    def _start_stop_locked(self, args: list[str]) -> tuple[int, str, str]:
        name = args[-1]
        if name not in self.instances:
            return super()._start_stop(args)
        assert self.farm is not None
        item = self.instances[name]
        directory = self.directory(name)
        if args[0] == "stop":
            self.farm.halt(name)
            item["status"] = "Stopped"
            return 0, "", ""
        token = None
        path = directory / "lima.yaml"
        for value in args:
            match = TOKEN_SET_RE.fullmatch(value)
            if match:
                token = match.group(1)
            param = PARAM_SET_RE.fullmatch(value)
            if param is None:
                continue
            key, setting = param.groups()
            text = path.read_text(encoding="utf-8")
            declared = re.search(rf'^(  {key}: )"[^"\n]*"$', text, re.MULTILINE)
            if declared is None:
                # Lima 2.x: a parameter no provisioning script uses is fatal before anything boots
                return 1, "", f'level=fatal msg="field `param` key "{key}" is not used in any provision"\n'
            path.write_text(text.replace(declared.group(0), f'{declared.group(1)}"{setting}"'), encoding="utf-8")
        text = path.read_text(encoding="utf-8")
        root = re.search(r'^  AGENT_GUEST_OPERATOR_ROOT: "([^"\n]*)"$', text, re.MULTILINE)
        self.operator_root[name] = root.group(1) if root else ""
        self.starts.append(name)
        item["status"] = "Running"
        if name not in self.dead:
            self.farm.boot(name, directory, token)
        return 0, "", ""

    def _delete(self, args: list[str]) -> tuple[int, str, str]:
        assert self.farm is not None
        with self.farm.lock:
            self.farm.halt(args[-1])
            result = super()._delete(args)
            shutil.rmtree(self.directory(args[-1]), ignore_errors=True)
            return result

    def _shell(self, args: list[str]) -> tuple[int, str, str]:
        if SELFTEST_RESULT in args:
            return self.selftest
        return super()._shell(args)


PREFIX = "wp-test-"
GOLDEN = "g1"
ORG = "01930001-0000-7000-8000-000000000001"
WG_A = "01930002-0000-7000-8000-00000000000a"
WG_B = "01930002-0000-7000-8000-00000000000b"
WG_C = "01930002-0000-7000-8000-00000000000c"
NOW = datetime(2026, 11, 21, 12, 0, 0, tzinfo=UTC)
# The runner's pool size: the default of `VmSettings`, fixed at 1 (ADR-009 addendum).
SETTINGS = VmSettings(cpus=4, memory_mib=8192, disk_gib=20, memory_reserve_mib=32768, vm_idle_seconds=1800, pool_size=1)


@dataclass
class Harness:
    """Builds `VmEnv`/`VmManager` over the fake Lima, a real store pool and the fake clock (see `run`)."""

    fake: LimaWithGuests
    dsn: str
    tokens_dir: Path
    clock: Any
    settings: VmSettings = SETTINGS
    # 32 GiB reserve + 4 slots of 8 GiB.
    physical_mib: int = 32768 + 4 * 8400
    now: datetime = NOW
    events: list[dict[str, Any]] = field(default_factory=list)
    logs: list[tuple[str, dict[str, str | int]]] = field(default_factory=list)
    unreachable: list[str] = field(default_factory=list)
    other: Usage = NO_USAGE
    """What the other areas hold (`VmEnv.other_usage`), e.g. work VMs that give way (ADR-059 addendum 4)."""
    reclaimed: list[int] = field(default_factory=list)
    """The MiB a workgroup VM asked the other areas for (`VmEnv.reclaim`); answered by letting them go."""
    measured: int | None = None
    """The memory the host really uses (`VmEnv.measured_used_mib`, ADR-364); None: unmeasured, the promise counts."""
    warm: bool | None = True
    """The hub's `warm_pool` of the device state (`VmEnv.warm_pool`, ADR-1824): on by default, so the pool tests keep
    their warm VM; a test of the switch sets it (False: VMs only on demand, None: no device state yet)."""
    unreadable: bool = False
    """`VmEnv.warm_pool_unreadable`: the device state names a value that is no boolean."""

    def __post_init__(self) -> None:
        # The token store creates its missing parents with the process umask; created while a guest of this process
        # binds its sockets (umask 0o177), a parent would lack the search bit and every token write would fail.
        self.tokens_dir.parent.mkdir(parents=True, exist_ok=True)

    def env(self, db: Any) -> VmEnv:
        async def sink(body: dict[str, Any]) -> None:
            self.events.append(body)

        def log(name: str, fields: dict[str, str | int]) -> None:
            self.logs.append((name, fields))

        async def other_usage() -> Usage:
            return self.other

        async def reclaim(need_mib: int) -> int:
            """The other areas' VMs give way (as if idle) and are gone."""
            self.reclaimed.append(need_mib)
            released, self.other = self.other.memory_mib, NO_USAGE
            return released

        return VmEnv(
            other_usage=other_usage,
            reclaim=reclaim,
            lima=Lima(self.fake, prefix=PREFIX),
            db=db,
            settings=self.settings,
            tokens=TokenStore(self.tokens_dir),
            physical_mib=lambda: self.physical_mib,
            sink=sink,
            log=log,
            now=lambda: self.now,
            clock=self.clock,
            sleep=self.clock.sleep,
            measured_used_mib=lambda: self.measured,
            warm_pool=lambda: self.warm,
            warm_pool_unreadable=lambda: self.unreadable,
        )

    def run(self, body: Callable[[VmManager], Awaitable[T]], *, reconcile: bool = True) -> T:
        """Run `body(manager)` in a fresh event loop with an open store pool (reconciled first by default)."""

        async def main() -> T:
            db = await open_pool(self.dsn)
            try:

                async def on_unreachable(row: VmRow) -> None:
                    self.unreachable.append(row.id)

                manager = VmManager(self.env(db), on_unreachable=on_unreachable)
                if reconcile:
                    await manager.reconcile()
                return await body(manager)
            finally:
                # like the daemon's end (`lifecycle`): the `limactl` calls still running end before the loop does
                await lima.drain()
                await db.close()

        return asyncio.run(main())

    def sql(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row) as conn:
            cursor = conn.execute(query, params)
            return list(cursor.fetchall()) if cursor.description else []

    def add_golden(
        self,
        version: str = GOLDEN,
        *,
        state: str = "ready",
        minute: int = 0,
        guest: str = "0.1.0",
        changes: tuple[str, ...] = (),
    ) -> str:
        """A golden row (guest version `guest`, guest changes `changes`) and its instance."""
        name = f"{PREFIX}golden-{version}"
        self.fake.add(name)
        self.sql(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at,"
            " state, guest_changes) VALUES (%s, %s, '2.1.330', %s, 'sha256:x', %s, %s, %s)",
            (version, name, guest, NOW.replace(minute=minute), state, list(changes)),
        )
        return name

    def vms(self) -> list[dict[str, Any]]:
        return self.sql(
            "SELECT id, lima_name, state, wg_id::text AS wg_id, golden_version FROM runner.vm ORDER BY created_at, id"
        )

    def live(self) -> list[dict[str, Any]]:
        return [row for row in self.vms() if row["state"] != "deleted"]

    def session(self, vm_id: str, wg_id: str, state: str, *, at: datetime = NOW) -> str:
        session_id = str(uuid.uuid4())
        self.sql(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (session_id, str(uuid.uuid4()), ORG, wg_id, vm_id, state, at),
        )
        return session_id


async def hub_names(manager: VmManager, wg_id: str, *, new: bool, cpus: int | None, task_id: str | None) -> NamedVm:
    """The VM a hub would name for a session of the workgroup: its live VM (a running one first; the task's own of a
    test task, ADR-112), else a new one of `cpus` cores (None: the pool's size) under an ID of its own. Starts that come
    together are named the same new VM."""
    db = manager.env.db
    known = [] if new else await records.of_workgroup(db, wg_id)
    live = [row for row in known if row.dedicated_task_id == task_id]
    for row in sorted(live, key=lambda row: row.state != "running"):
        return NamedVm(row.id)
    async with db.connection() as conn:
        cursor = await conn.execute("SELECT count(*) AS n FROM runner.vm WHERE wg_id = %s", (wg_id,))
        found = await cursor.fetchone()
    made = found["n"] if isinstance(found, dict) else found[0]
    cores = manager.env.settings.cpus if cpus is None else cpus
    size = NewVm(cores, manager.env.settings.memory_of(cores), manager.env.settings.disk_of(cores))
    return NamedVm(f"vm-{zlib.crc32(f'{wg_id} {task_id} {made}'.encode()):08x}", size)


async def hub_start(
    manager: VmManager,
    wg_id: str = WG_A,
    *,
    vm: str | None = None,
    new: bool = False,
    cpus: int | None = None,
    session_id: str | None = None,
    task_id: str | None = None,
    dedicated: str | None = None,
) -> VmRow:
    """`ensure_vm` as the hub orders it: the existing VM `vm`, else the one `hub_names` names."""
    named = await hub_names(manager, wg_id, new=new, cpus=cpus, task_id=dedicated) if vm is None else NamedVm(vm)
    session = str(uuid.uuid4()) if session_id is None else session_id
    return await manager.ensure_vm(ORG, wg_id, vm=named, session_id=session, task_id=task_id, dedicated=dedicated)
