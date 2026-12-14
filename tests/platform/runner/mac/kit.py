"""Test kit of the dedicated Macs (docs/platform/spec/17-dedicated-mac.md section 11): doubles for the box
(`FakeControl`: host key, probe, account; the work VM's fake job helper for every command) and for the erase
(`FakeEraser`), a migrated store and a fake guest."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import psycopg

from agent_runner.errors import RunnerError
from agent_runner.mac import records
from agent_runner.mac.box import CONTROL_USER, MacError, Probe
from agent_runner.mac.erase import Status
from agent_runner.mac.manager import Deps, Macs, Settings
from agent_runner.mac.records import Box
from agent_runner.store.pool import open_pool
from agent_runner.workvm.jobs import ShellResult

from ..workvm.kit import START, FakeGuest, FakeHelper

KEY_A = "ssh-ed25519 " + "A" * 68
KEY_B = "ssh-ed25519 " + "B" * 68


def new_key() -> str:
    return "ssh-ed25519 " + secrets.token_hex(34)


@dataclass
class BoxState:
    """What a box double holds: its installation (host key, generation, accounts, /workspace)."""

    host_key: str = KEY_A
    generation: str = "0000aaaa-0000-0000-0000-000000000001"
    accounts: list[str] = field(default_factory=lambda: [CONTROL_USER])
    workspace: bool = False
    helper: bool = True
    screen_local: bool = True
    reachable: bool = True

    def erased(self) -> None:
        """What an erase and a new set-up do."""
        self.host_key = new_key()
        self.generation = secrets.token_hex(16)
        self.accounts = [CONTROL_USER]
        self.workspace = False
        self.screen_local = True


class FakeControl:
    def __init__(self, world: MacWorld) -> None:
        self.world = world

    def _box(self, box: Box) -> BoxState:
        state = self.world.boxes[box.name]
        if not state.reachable:
            raise MacError("mac_unreachable")
        return state

    async def host_key(self, box: Box) -> str:
        return self._box(box).host_key

    async def probe(self, box: Box, host_key: str) -> Probe:
        state = self._box(box)
        self.world.pinned[box.name] = host_key
        return Probe(state.generation, tuple(sorted(state.accounts)), state.workspace, state.helper, state.screen_local)

    async def add_account(self, box: Box, account: str) -> None:
        state = self._box(box)
        if self.world.account_error is not None:
            raise self.world.account_error
        state.accounts.append(account)
        state.workspace = True
        self.world.accounts.append((box.name, account))


class FakeEraser:
    """An erase double: `start` begins it, `status` answers from `script` per box (default `done`, which also
    erases the box double); `fail_start` makes `start` answer failed, `crash` raise. `done`, and `setup` of the
    restore, come `confirmed` (`erase.Status`)."""

    def __init__(self, world: MacWorld, method: str) -> None:
        self.world = world
        self.method = method
        self.started: list[str] = []
        self.script: dict[str, list[str]] = {}
        self.fail_start = False
        self.crash: Exception | None = None
        self.status_crash: Exception | None = None

    async def start(self, box: Box) -> Status:
        if self.crash is not None:
            raise self.crash
        self.started.append(box.name)
        return Status("failed", "") if self.fail_start else Status("running", "")

    async def status(self, box: Box) -> Status:
        if self.status_crash is not None:
            raise self.status_crash
        steps = self.script.get(box.name) or ["done"]
        state = steps.pop(0) if len(steps) > 1 else steps[0]
        if state == "done" and self.world.erase_really:
            self.world.boxes[box.name].erased()
        detail = "" if state != "failed" else "MDM refused"
        # like the real erasers: `done` is confirmed by its source; `setup` only after a restore (an MDM erase that
        # waits on a pane has not seen the box enroll again)
        return Status(state, detail, confirmed=state == "done" or (state == "setup" and self.method == "restore"))


@dataclass
class MacWorld:
    dsn: str
    tmp: Path
    boxes: dict[str, BoxState] = field(default_factory=dict)
    pinned: dict[str, str] = field(default_factory=dict)
    accounts: list[tuple[str, str]] = field(default_factory=list)
    account_error: Exception | None = None
    erase_really: bool = True
    """`False`: the erase command says `done` but nothing happened on the box (a lying MDM)."""
    logs: list[str] = field(default_factory=list)
    events: list[tuple[Any, str, dict[str, Any]]] = field(default_factory=list)
    emit_error: Exception | None = None
    now: datetime = START
    settings: Settings = field(default_factory=lambda: Settings(idle_seconds=600, queue_seconds=30, lost_seconds=60))
    sleeps: list[float] = field(default_factory=list)
    on_sleep: Callable[[MacWorld], Any] | None = None
    exhausted: set[str] = field(default_factory=set)
    offers: list[tuple[str, str]] = field(default_factory=list)
    """The screens offered (box name, problem) while a box waits for a click in Setup Assistant."""
    offer_error: Exception | None = None
    # the work VM kit's doubles read these
    shell_calls: list[tuple[str, str]] = field(default_factory=list)
    on_shell: Callable[[MacWorld], None] | None = None
    helper_fail: dict[str, ShellResult] = field(default_factory=dict)
    started: list[dict[str, Any]] = field(default_factory=list)
    scripts: dict[str, tuple[bytes, str, int | None]] = field(default_factory=dict)
    workspace: dict[str, bytes] = field(default_factory=dict)
    exports: list[str] = field(default_factory=list)
    known: list[int | None] = field(default_factory=list)
    excludes: list[Mapping[str, Any] | None] = field(default_factory=list)
    """The `exclude` rule of each export (the shared `FakeGuest` records it; a Mac's mirror never names one)."""
    transferred: list[int] = field(default_factory=list)
    old_guest: Exception | None = None
    also_omit: list[str] = field(default_factory=list)
    executable: set[str] | None = None
    imports: list[tuple[str, bytes, bool]] = field(default_factory=list)
    export_error: Exception | None = None
    import_error: Exception | None = None
    packed: list[str] = field(default_factory=list)
    dead: set[str] = field(default_factory=set)
    """Boxes (by name) whose job helper does not answer."""
    helper: FakeHelper = field(init=False)
    erasers: dict[str, FakeEraser] = field(init=False)

    def __post_init__(self) -> None:
        self.helper = FakeHelper(cast(Any, self))
        self.erasers = {"mdm": FakeEraser(self, "mdm"), "restore": FakeEraser(self, "restore")}

    def guest(self) -> FakeGuest:
        return FakeGuest(cast(Any, self))

    def add(self, name: str, *, method: str = "mdm", state: str = "free", ecid: str | None = None) -> Box:
        """A box of the stock (in the store and as a double), `free` and verified unless `state` says otherwise;
        `ecid` cables it for the DFU restore."""
        double = self.boxes.setdefault(name, BoxState())
        box = Box(
            id="mb-" + secrets.token_hex(4),
            name=name,
            host=f"192.0.2.{len(self.boxes) + 1}",
            ssh_port=22,
            serial="C02" + secrets.token_hex(4).upper(),
            model="Mac mini (M6)",
            chip="Apple M6",
            cpus=10,
            memory_gib=32,
            disk_gib=1024,
            erase_method=method,
            state=state,
            state_since=self.now,
            host_key=double.host_key if state == "free" else None,
            generation=double.generation if state == "free" else None,
            problem=None,
            added_at=self.now + timedelta(milliseconds=len(self.boxes)),
            ecid=ecid,
        )
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(
                f"INSERT INTO runner.mac_box ({records.BOX_COLUMNS}) VALUES ({', '.join(['%s'] * 18)})",
                (
                    box.id,
                    box.name,
                    box.host,
                    box.ssh_port,
                    box.serial,
                    box.model,
                    box.chip,
                    box.cpus,
                    box.memory_gib,
                    box.disk_gib,
                    box.erase_method,
                    box.state,
                    box.state_since,
                    box.host_key,
                    box.generation,
                    box.problem,
                    box.added_at,
                    box.ecid,
                ),
            )
        return box

    def session_row(self, session_id: str, task_id: str, state: str = "working", parent: str | None = None) -> None:
        """A row of `runner.session` (what `active_sessions` and the meter read)."""
        from ..workvm.kit import ORG, WG  # noqa: PLC0415

        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, parent_id, depth, state, created_at)"
                " VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s)",
                (session_id, task_id, ORG, WG, parent, 0 if parent is None else 1, state, START),
            )

    def run[T](self, body: Callable[[Macs], Coroutine[Any, Any, T]]) -> T:
        async def main() -> T:
            db = await open_pool(self.dsn)
            try:
                return await body(Macs(self.deps(db)))
            finally:
                await db.close()

        return asyncio.run(main())

    def deps(self, db: Any) -> Deps:
        world = self

        async def sleep(seconds: float) -> None:
            world.sleeps.append(seconds)
            world.now += timedelta(seconds=seconds)
            if world.on_sleep is not None:
                result = world.on_sleep(world)
                if asyncio.iscoroutine(result):
                    await result

        def shell_for(box: Box) -> Any:
            async def call(argv: Sequence[str], **kwargs: Any) -> ShellResult:
                if box.name in world.dead:
                    raise MacError("mac_unreachable")
                return await world.helper(cast(Any, box), argv, **kwargs)

            return call

        async def emit(identity: Any, kind: str, body: Mapping[str, Any]) -> None:
            if world.emit_error is not None:
                raise world.emit_error
            world.events.append((identity, kind, dict(body)))

        async def offer_screen(box: Box, problem: str) -> None:
            if world.offer_error is not None:
                raise world.offer_error
            world.offers.append((box.name, problem))

        return Deps(
            db=db,
            settings=self.settings,
            now=lambda: world.now,
            control=FakeControl(self),
            shell_for=shell_for,
            erasers=cast(Any, self.erasers),
            log=self.logs.append,
            emit=emit,
            sleep=sleep,
            scratch=self.tmp,
            exhausted=lambda org_id: org_id in world.exhausted,
            offer_screen=offer_screen,
        )

    def states(self, kind: str = "mac.state") -> list[dict[str, Any]]:
        return [body for _identity, found, body in self.events if found == kind]

    def box_rows(self) -> dict[str, dict[str, Any]]:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            cursor = conn.execute("SELECT name, state, problem, host_key, generation FROM runner.mac_box ORDER BY name")
            return {
                str(name): {"state": state, "problem": problem, "host_key": key, "generation": generation}
                for name, state, problem, key, generation in cursor.fetchall()
            }

    def mac_rows(self) -> list[dict[str, Any]]:
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            cursor = conn.execute(
                "SELECT m.id, b.name, m.scope, m.state, m.release_reason FROM runner.mac m"
                " JOIN runner.mac_box b ON b.id = m.box_id ORDER BY m.created_at, m.id"
            )
            return [
                {"id": mac_id, "box": box, "scope": scope, "state": state, "reason": reason}
                for mac_id, box, scope, state, reason in cursor.fetchall()
            ]


def not_reachable() -> RunnerError:
    return MacError("mac_unreachable")
