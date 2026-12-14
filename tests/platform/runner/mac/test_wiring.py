"""Wiring of the dedicated Macs (17-dedicated-mac.md sections 2, 5 and 9): the production `Macs`, the executors, the
daemon task, the session observer, the reconcile step, the runtime meter source, the capacity counters and the
extension points that find them."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import io
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import agent_runner.sessions.service as sessions_service
from agent_runner import registry
from agent_runner.billing import meter
from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.mac import billing_vms, capacity, executors, reconcile, service, session_state, tasks
from agent_runner.mac import records as mac_records
from agent_runner.mac.box import BoxShell, SshControl
from agent_runner.mac.manager import NO_STOCK, Macs, _no_offer
from agent_runner.mac.mdm import MdmEraser
from agent_runner.mac.restore import DfuRestore
from agent_runner.mac.screen import MacScreen
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.records import Operation
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_pool
from agent_runner.vm.capacity import NO_USAGE
from agent_runner.workvm.manager import Identity

from ..workvm.kit import ORG, SESSION, TASK, TASK_B, session
from .kit import MacWorld

WALL = 1_795_000_000.0
CONTEXT = SimpleNamespace(name="daemon")
ACTOR = "0192f3a4-0000-7000-8000-0000000000a1"


def config(home: Path, **changes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "home": home,
        "mac_idle_seconds": 3600,
        "mac_queue_seconds": 3600,
        "mac_lost_seconds": 300,
        "mac_mdm_command": None,
        "mac_operators": frozenset(),
        "log_max_mib": 1,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def context(home: Path) -> SimpleNamespace:
    async def host_sleep(_seconds: float) -> None:
        return None

    return SimpleNamespace(config=config(home), host=SimpleNamespace(sleep=host_sleep), log=io.StringIO())


class FakeEnv:
    def __init__(self) -> None:
        self.conn = object()
        self.outbox = object()
        self.entered: list[str] = []
        self.db = None
        self.wall = lambda: WALL
        self.device_kind = "platform"
        self.desired: dict[str, Any] | None = {
            "billing": {"api": 1, "active": True, "orgs": {ORG: {"exhausted": True}}}
        }

    def at(self) -> str:
        return "2026-11-26T18:00:00.000Z"

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[object]:
        self.entered.append("begin")
        yield self.conn
        self.entered.append("commit")


def test_macs_for_builds_once_and_none_before_enrollment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    found: dict[str, Any] = {"service": None}
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: found["service"])
    ctx = context(tmp_path)
    assert service.macs_for(ctx) is None
    env = FakeEnv()
    found["service"] = SimpleNamespace(env=env)
    macs = service.macs_for(ctx)
    assert macs is not None
    assert service.macs_for(ctx) is macs
    assert service.existing(ctx) is macs
    assert service.existing(SimpleNamespace()) is None
    deps = macs.deps
    assert deps.now() == datetime.fromtimestamp(WALL, UTC)
    assert (deps.settings.idle_seconds, deps.settings.queue_seconds, deps.settings.lost_seconds) == (3600, 3600, 300)
    assert isinstance(deps.control, SshControl)
    assert isinstance(deps.erasers["mdm"], MdmEraser)
    restore = deps.erasers["restore"]
    assert isinstance(restore, DfuRestore)
    assert restore.follow is None  # no MDM connector: the operator finishes the set-up after a restore
    assert deps.offer_screen is _no_offer  # until the VNC block offers the screen of a box (ADR-325 section 6a)
    assert asyncio.run(_no_offer(cast(Any, None), "x")) is None
    with_mdm = service.build_erasers(config(tmp_path, mac_mdm_command=Path("/opt/mdm")), None, deps.now, None)
    assert cast(DfuRestore, with_mdm["restore"]).follow is with_mdm["mdm"]
    a_box = cast(Any, SimpleNamespace(name="mini-01", host="h", ssh_port=22))
    assert isinstance(deps.shell_for(a_box), BoxShell)
    assert deps.screen_for is not None
    screen = deps.screen_for(a_box)
    assert isinstance(screen, MacScreen)
    assert screen.argv(["true"])[-3:] == ["agentctl@h", "--", "true"]
    assert deps.exhausted(ORG) is True
    env.device_kind = "org"
    assert deps.exhausted(ORG) is False
    deps.log("runner.mac line")
    assert ctx.log.getvalue() == "runner.mac line\n"
    assert service.directory(ctx.config) == tmp_path / "mac"


def test_emit_writes_a_session_event(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = FakeEnv()
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    written: list[tuple[Any, ...]] = []

    async def session_event(conn: Any, outbox: Any, local: Any, *, kind: str, body: Any, ts: str) -> None:
        written.append((conn, local.id, local.task_id, kind, dict(body), ts))

    monkeypatch.setattr(service, "session_event", session_event)
    macs = service.macs_for(context(tmp_path))
    assert macs is not None

    async def emit() -> None:
        await macs.deps.emit(Identity(ORG, "w", TASK, SESSION), "mac.state", {"state": "assigned"})

    asyncio.run(emit())
    assert written == [(env.conn, SESSION, TASK, "mac.state", {"state": "assigned"}, "2026-11-26T18:00:00.000Z")]
    assert env.entered == ["begin", "commit"]


def test_the_capturer_stores_the_output_as_a_log(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_runner.contexts.env as contexts_env  # noqa: PLC0415
    import agent_runner.contexts.logs as contexts_logs  # noqa: PLC0415

    stored: list[tuple[str, int]] = []

    async def store_log(env: Any, owner: Any, *, ref: str, total: int, pieces: Any) -> dict[str, Any]:
        stored.append((ref, total))
        return {"object_id": "x"}

    found: dict[str, Any] = {"env": None}
    monkeypatch.setattr(contexts_logs, "store_log", store_log)
    monkeypatch.setattr(contexts_env, "contexts_for", lambda ctx: found["env"])
    capture = service.Capturer(SimpleNamespace(config=SimpleNamespace(log_max_mib=1)))
    identity = Identity("o", "w", "t", "s")
    shell: Any = None
    assert asyncio.run(capture(cast(Any, None), shell, identity, "j-00000000000a", 10)) is None
    found["env"] = "env"
    assert asyncio.run(capture(cast(Any, None), shell, identity, "j-00000000000a", 10)) == {"object_id": "x"}
    assert stored == [("j-00000000000a", 10)]


# -- executors ---------------------------------------------------------------------------------------------------


def operation_context(params: dict[str, Any], checked: dict[str, Any] | None = None) -> OperationContext:
    return OperationContext(
        context=CONTEXT,
        operation=cast(Operation, SimpleNamespace(type="mac.request", actor_id=ACTOR, checked=checked)),
        session=session(),
        params=params,
        data={},
        attempt=1,
        env=SimpleNamespace(),
    )


def test_executors(monkeypatch: pytest.MonkeyPatch) -> None:
    assert {"mac.request": executors.request_mac, "mac.release": executors.release_mac} == executors.EXECUTORS
    monkeypatch.setattr(executors, "macs_for", lambda context: None)
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(executors.request_mac(operation_context({"purpose": "x"})))
    assert (caught.value.code, caught.value.message) == ("workvm_unavailable", NO_STOCK)
    assert asyncio.run(executors.release_mac(operation_context({}))) == {"released": False}

    class FakeMacs:
        async def request(self, local: Any, params: Any, *, triggered_by: str | None = None, order: Any = None) -> Any:
            return {"requested": dict(params), "by": triggered_by, "order": order}

        async def release(self, local: Any, params: Any, *, order: Any = None) -> Any:
            return {"released": True, "order": order}

    monkeypatch.setattr(executors, "macs_for", lambda context: FakeMacs())
    assert asyncio.run(executors.request_mac(operation_context({"purpose": "x"}))) == {
        "requested": {"purpose": "x"},
        "by": ACTOR,
        "order": None,
    }
    assert asyncio.run(executors.release_mac(operation_context({}))) == {"released": True, "order": None}
    # ADR-1106: the hub's booking order the pipeline kept with the checks reaches the manager; any other form none
    order = {"booking_id": "0192f3a4-0000-7000-8000-0000000000b1"}
    kept = {"mac_booking": order}
    assert asyncio.run(executors.release_mac(operation_context({}, kept))) == {"released": True, "order": order}
    assert asyncio.run(executors.request_mac(operation_context({"purpose": "x"}, kept)))["order"] == order
    assert asyncio.run(executors.release_mac(operation_context({}, {"mac_booking": "x"})))["order"] is None


# -- daemon task, observer, reconcile ----------------------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def reconcile(self) -> None:
        self.calls.append("reconcile")

    async def idle_pass(self) -> list[str]:
        self.calls.append("idle")
        return []

    async def erase_pass(self) -> None:
        self.calls.append("erase")

    async def session_ended(self, local: Any, *, reason: str) -> None:
        self.calls.append(("ended", local.id, reason))

    async def close_task(self, task_id: str) -> list[str]:
        self.calls.append(("close", task_id))
        return []

    async def end(self, mac: Any, *, reason: str) -> None:
        self.calls.append(("end", mac.id, reason))


def test_the_daemon_task(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [spec.name for spec in tasks.TASKS] == ["mac"]
    monkeypatch.setattr(tasks, "macs_for", lambda context: None)
    stopping = asyncio.Event()
    asyncio.run(tasks.run_mac(SimpleNamespace(stopping=stopping)))
    recorder = Recorder()
    monkeypatch.setattr(tasks, "macs_for", lambda context: recorder)
    monkeypatch.setattr(tasks, "INTERVAL", 0.01)

    async def run() -> None:
        stop = asyncio.Event()
        runner = asyncio.ensure_future(tasks.run_mac(SimpleNamespace(stopping=stop)))
        await asyncio.sleep(0.05)
        stop.set()
        await runner

    asyncio.run(run())
    assert recorder.calls[:3] == ["reconcile", "idle", "erase"]
    assert recorder.calls.count("idle") >= 2


def test_the_session_observer(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [observer.name for observer in session_state.OBSERVERS] == ["mac.session_end"]
    recorder = Recorder()
    found: dict[str, Any] = {"macs": None}
    monkeypatch.setattr(session_state, "existing", lambda context: found["macs"])
    local = session()

    async def run(state: str, desired: Any) -> None:
        journal = SimpleNamespace(env=SimpleNamespace(context=None, desired=desired))
        await session_state.observe(journal, cast(Any, None), local, {"state": state})
        await asyncio.gather(*session_state.PENDING)

    asyncio.run(run("stopped", None))
    found["macs"] = recorder
    asyncio.run(run("working", None))
    asyncio.run(run("stopped", None))
    asyncio.run(run("failed", {"sessions": [{"task_id": TASK, "task_closed": True}]}))
    assert recorder.calls == [("ended", SESSION, "session_ended"), ("ended", SESSION, "task_closed")]


def test_the_reconcile_step(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [(step.order, step.name) for step in reconcile.STEPS] == [(46, "mac")]
    recorder = Recorder()
    now = datetime.fromtimestamp(WALL, UTC)
    recorder.deps = SimpleNamespace(  # type: ignore[attr-defined]
        db="db", exhausted=lambda org: org == ORG, now=lambda: now
    )
    found: dict[str, Any] = {"macs": None}
    monkeypatch.setattr(reconcile, "existing", lambda context: found["macs"])
    live = [
        SimpleNamespace(id="mac-0000000a", org_id=ORG, minimum_until=None, booking_id=None),
        SimpleNamespace(id="mac-0000000b", org_id="other", minimum_until=None, booking_id=None),
    ]

    async def assigned(db: Any, *states: str) -> list[Any]:
        assert (db, states) == ("db", ("assigned",))
        return live

    monkeypatch.setattr(mac_records, "live", assigned)
    desired = {"sessions": [{"task_id": TASK_B, "task_closed": True}]}
    asyncio.run(reconcile.step(cast(Any, SimpleNamespace(context=None, desired=desired))))
    found["macs"] = recorder
    asyncio.run(reconcile.step(cast(Any, SimpleNamespace(context=None, desired=None))))
    asyncio.run(reconcile.step(cast(Any, SimpleNamespace(context=None, desired=desired))))
    assert recorder.calls == [("close", TASK_B), ("end", "mac-0000000a", "credit_exhausted")]


# -- billing and capacity against the store ----------------------------------------------------------------------


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MacWorld:
    assert migrate(runner_dsn).status == "applied"
    created = MacWorld(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def test_assigned_macs_are_metered_as_vm_kind_mac(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    other = "0193000a-0000-7000-8000-0000000000b2"
    world.session_row(SESSION, TASK, state="working")
    world.session_row(other, TASK, state="working")

    async def body(macs: Macs) -> list[meter.MeteredVm]:
        await macs.request(session(), {"purpose": "x"}, triggered_by=ACTOR)
        await macs.request(
            session("0193000a-0000-7000-8000-0000000000b3", task_id=TASK_B), {"purpose": "y", "scope": "session"}
        )
        async with macs.deps.db.connection() as conn:
            return await billing_vms.VMS(None, conn)

    found = world.run(body)
    by_kind = sorted(found, key=lambda vm: len(vm.sessions))
    assert [(vm.vm_kind, vm.size) for vm in found] == [("mac", "mac"), ("mac", "mac")]
    assert by_kind[0].sessions == ("0193000a-0000-7000-8000-0000000000b3",)
    assert by_kind[0].triggered_by == (None,)
    assert set(by_kind[1].sessions) == {SESSION, other}
    assert by_kind[1].triggered_by == (ACTOR, ACTOR)
    assert billing_vms.VMS in list(meter.sources())


def test_the_capacity_counts_the_stock(world: MacWorld) -> None:
    async def report() -> dict[str, int]:
        db = await open_pool(world.dsn)
        try:
            return await capacity.REPORT(db)
        finally:
            await db.close()

    assert asyncio.run(capacity.USAGE(None)) == NO_USAGE
    assert asyncio.run(capacity.RECLAIM(None, 4096)) == 0  # a box holds no RAM of the controller
    assert asyncio.run(report()) == {}
    for name, state in (("a", "free"), ("b", "assigned"), ("c", "erasing"), ("d", "setup"), ("e", "retired")):
        world.add(name, state=state)
    assert asyncio.run(report()) == {"macs_total": 4, "macs_free": 1, "macs_assigned": 1, "macs_erasing": 2}
    assert capacity.REPORT in registry.capacity_reports()


def test_capacity_reports_refuse_a_value_that_is_not_callable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "pkgroot" / "fakereports"
    for area, text in (("good", "async def REPORT(db):\n    return {}\n"), ("plain", "USAGE = None\n")):
        (root / area).mkdir(parents=True)
        (root / area / "__init__.py").write_text("")
        (root / area / "capacity.py").write_text(text)
    (root / "__init__.py").write_text("")
    (root / "nocap").mkdir()
    (root / "nocap" / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path / "pkgroot"))
    assert len(registry.capacity_reports("fakereports")) == 1
    (root / "bad").mkdir()
    (root / "bad" / "__init__.py").write_text("")
    (root / "bad" / "capacity.py").write_text("REPORT = 5\n")
    importlib.invalidate_caches()  # the path finder cached the package's directory before `bad` existed
    with pytest.raises(RunnerError) as caught:
        registry.capacity_reports("fakereports")
    assert caught.value.code == "registry_invalid"


def test_records_of_the_stock(world: MacWorld) -> None:
    from agent_runner.mac import records  # noqa: PLC0415

    box = world.add("mini-01")

    async def body(macs: Macs) -> None:
        db = macs.deps.db
        with pytest.raises(RunnerError) as caught:
            await records.add_box(db, box)
        assert caught.value.code == "mac_box_exists"
        added = await records.add_box(db, SimpleNamespace(**{**box.__dict__, "id": "mb-0000000b", "name": "mini-02"}))  # type: ignore[arg-type]
        assert added.name == "mini-02"
        assert [found.name for found in await records.boxes(db)] == ["mini-01", "mini-02"]
        assert await records.box(db, "mb-ffffffff") is None
        assert await records.box_named(db, "nope") is None
        assert await records.set_box(db, box.id, expect=("assigned",), state="failed") is None
        assert await records.mac(db, "mac-ffffffff") is None
        assert await records.holder(db, box.id) is None
        assert await records.erase_ended(db, box.id, "erased", world.now) is None
        await records.erase_started(db, box.id, None, "mdm", world.now)
        await records.erase_started(db, box.id, None, "mdm", world.now + timedelta(seconds=5))  # kept: one open
        assert await records.erase_ended(db, box.id, "erased", world.now + timedelta(seconds=42)) == 42
        last = await records.last_erase(db, box.id)
        assert last is not None
        assert last["outcome"] == "erased"
        assert await records.last_erase(db, "mb-0000000b") is None
        assert await records.session_active(db, SESSION) is False
        assert await records.task_active(db, TASK) is False
        assert await records.mirror(db, "mac-ffffffff", SESSION, ".") is None

    world.run(body)
