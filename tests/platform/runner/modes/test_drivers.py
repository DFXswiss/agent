"""U-RUN-modes (KOR-75, ADR-098 section 4): the frame of the drivers - state and take-over, the rate budget per
GitHub identity, steps as operations of the task's main session, the wake-up of the session and the report."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from agent_runner.credentials import acting
from agent_runner.errors import RunnerError
from agent_runner.modes import drivers, state
from agent_runner.modes.coordinator import CoordinatorDriver
from agent_runner.modes.drivers import Budget, TestDriver
from agent_runner.modes.steps import START, Current, Step
from agent_runner.operations import results
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import wake as prompts_wake
from agent_runner.prompts.resume import RESUMED
from agent_runner.sessions import records
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.modes.support import CHOOSER, MAIN, OTHER_TASK, TASK, WG, entry, section, session

NOW = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)


class Hub:
    def __init__(self, answer: Any = None, failure: Exception | None = None) -> None:
        self.answer = {"on": True} if answer is None else answer
        self.failure = failure
        self.calls: list[tuple[str, str, Any]] = []

    async def request(self, method: str, target: str, body: Any = None) -> dict[str, object]:
        self.calls.append((method, target, body))
        if self.failure is not None:
            raise self.failure
        return dict(self.answer)


@dataclass
class Rig:
    pool: AsyncConnectionPool[Any]
    hub: Hub
    woken: list[tuple[str, str]]

    @property
    def context(self) -> Any:
        return SimpleNamespace(pool=self.pool)

    async def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params)
            return list(await cursor.fetchall())

    async def store(self, desired: dict[str, Any]) -> None:
        async with self.pool.connection() as conn:
            await state.store(conn, desired)


@pytest.fixture(autouse=True)
def gone(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The people who no longer write in the session's workgroup; everybody else still does. These suites run without
    a verified log, so the decision of `acting.still_acting` stands in here (its own suite: `test_still_acting.py`)."""
    left: set[str] = set()

    async def still_acting(_context: Any, _conn: Any, _session_id: str, person: str | None) -> str | None:
        return None if person in left else person

    monkeypatch.setattr(acting, "still_acting", still_acting)
    return left


@pytest.fixture
def rig_factory(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    def build(hub: Hub | None = None, sync: bool = True, answers: list[bool] | None = None) -> Any:
        found = hub or Hub()
        woken: list[tuple[str, str]] = []
        later = list(answers or [])

        async def wake(_context: Any, session_id: str, ref: str, actor: str | None = None) -> bool:
            assert actor == CHOOSER  # the wake acts for the person who chose the mode
            woken.append((session_id, ref))
            return later.pop(0) if later else True

        monkeypatch.setattr(drivers, "wake", wake)
        monkeypatch.setattr(drivers, "runtime", lambda _c: SimpleNamespace(client=found) if sync else None)
        return found, woken

    return build


def _run(store_dsn: str, body: Any) -> None:
    async def main() -> None:
        async with AsyncConnectionPool(store_dsn, open=False, kwargs={"autocommit": True}) as pool:
            await pool.open()
            await body(pool)

    asyncio.run(main())


def test_the_test_driver() -> None:
    driver = TestDriver()
    first = asyncio.run(driver.step(Current(TASK, "test", CHOOSER, START, {})))
    assert first == Step("woken", {"runs": 1}, None, (("github.list_identities", {}),), wake=True)
    again = asyncio.run(driver.step(Current(TASK, "test", CHOOSER, "woken", {"runs": 1})))
    assert again == Step("woken", {"runs": 1}, None)
    assert driver.reads_github is False
    assert (driver.watches, driver.pulls) == (frozenset(), False)
    assert set(drivers.DRIVERS) == {"test", "coordinator"}
    assert isinstance(drivers.DRIVERS["coordinator"], CoordinatorDriver)


def test_a_step_becomes_an_operation_of_the_main_session(store_dsn: str, rig_factory: Any) -> None:
    hub, woken = rig_factory()

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        async with pool.connection() as conn:
            await session(conn)
            await session(conn, "0193000c-0000-7000-8000-000000000011", depth=1)
        await rig.store(section())
        assert await drivers.run_once(rig.context, now=NOW) == 1
        [(op_id, session_id, op_type, actor, params, op_state)] = await rig.rows(
            "SELECT id::text, session_id::text, type, actor_id::text, params, state FROM runner.operation"
        )
        assert (session_id, op_type, actor, params, op_state) == (
            MAIN,
            "github.list_identities",
            CHOOSER,
            {},
            "received",
        )
        assert woken == [(MAIN, op_id)]
        assert await rig.rows("SELECT step, counters, next_at FROM runner.mode_driver") == [
            ("woken", {"runs": 1}, None)
        ]
        [(method, target, report)] = hub.calls
        assert (method, target) == ("PUT", f"/v1/device/tasks/{TASK}/modes/test/driver")
        assert report == {
            "driver": {"step": "woken", "counters": {"runs": 1}, "next_at": None, "at": "2026-11-26T10:00:00.000Z"}
        }
        assert await drivers.run_once(rig.context, now=NOW) == 0  # nothing new: no operation, no report
        assert len(hub.calls) == 1
        await rig.store(section({}))  # the mode is off: the driver stops at its step boundary
        assert await drivers.run_once(rig.context, now=NOW) == 0
        assert await rig.rows("SELECT count(*) FROM runner.mode_driver") == [(0,)]

    _run(store_dsn, body)


def test_a_mode_whose_chooser_no_longer_writes_in_the_workgroup_is_held(
    store_dsn: str, gone: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person who chose the mode lost the write right on the session's workgroup: until the hub switches the mode
    off (`chooser_left`) the driver takes no step, requests nothing, keeps its state and hands over no wake."""
    ref = "0193000c-0000-7000-8000-000000000034"

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Deliverer(env)

        async def vm_running(_env: Any, _session: Any) -> Any:
            return SimpleNamespace(id="vm-00000001")

        monkeypatch.setattr(prompts_wake, "vm_running", vm_running)
        monkeypatch.setattr(drivers, "deliverer_for", lambda _c: deliverer)
        monkeypatch.setattr(drivers, "runtime", lambda _c: None)
        rig = Rig(pool, Hub(), [])
        async with pool.connection() as conn:
            await session(conn)
        await rig.store(section())
        stored = "SELECT actor_id::text FROM runner.platform_prompt WHERE prompt_id = %s"
        held = stable_ping_id("mode.wake", ref)
        env.failure = RunnerError("guest_unreachable", "x")
        assert not await drivers.wake(rig.context, MAIN, ref, CHOOSER)  # stored for the chooser, not handed over
        assert await rig.rows(stored, held) == [(CHOOSER,)]
        env.failure = None
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="suspended")
        gone.add(CHOOSER)
        assert await drivers.run_once(rig.context, now=NOW) == 0
        assert await rig.rows("SELECT count(*) FROM runner.operation") == [(0,)]
        assert await rig.rows("SELECT count(*) FROM runner.mode_driver") == [(0,)]
        assert not await drivers.wake(rig.context, MAIN, ref, CHOOSER)  # a wake left from before is held as well
        assert await rig.rows(stored, held) == [(None,)]  # and its stored person is cleared
        assert env.prompts == []
        assert deliverer.resumed == []  # a held wake leaves the paused session as it is
        gone.clear()  # writes again (or the mode was chosen anew): the driver goes on from where it stood
        assert await drivers.run_once(rig.context, now=NOW) == 1
        [(op_id, actor)] = await rig.rows("SELECT id::text, actor_id::text FROM runner.operation")
        assert actor == CHOOSER
        assert [sent for _sid, sent, _text in env.prompts] == [stable_ping_id("mode.wake", op_id)]
        assert deliverer.resumed == [MAIN]
        assert await rig.rows(stored, stable_ping_id("mode.wake", op_id)) == [(CHOOSER,)]
        # the wake held before goes out once the chooser writes again, and its row names the chooser again
        assert await drivers.wake(rig.context, MAIN, ref, CHOOSER)
        assert await rig.rows(stored, held) == [(CHOOSER,)]
        assert [sent for _sid, sent, _text in env.prompts][-1] == held

    _run(store_dsn, body)


def test_a_wake_that_must_wait_is_handed_over_at_a_later_pass(store_dsn: str, rig_factory: Any) -> None:
    """A wake that cannot go out now (an instruction of a person comes first, no VM) stays in `wake_ref` and goes out
    at the next pass; it is never lost and never repeated once handed over."""
    hub, woken = rig_factory(answers=[False, False])

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        async with pool.connection() as conn:
            await session(conn)
        await rig.store(section())
        assert await drivers.run_once(rig.context, now=NOW) == 1
        [(op_id,)] = await rig.rows("SELECT id::text FROM runner.operation")
        assert await rig.rows("SELECT wake_ref::text FROM runner.mode_driver") == [(op_id,)]
        assert await drivers.run_once(rig.context, now=NOW) == 0  # tried again, must still wait
        assert await rig.rows("SELECT wake_ref::text FROM runner.mode_driver") == [(op_id,)]
        assert await drivers.run_once(rig.context, now=NOW) == 0  # handed over now
        assert await rig.rows("SELECT wake_ref FROM runner.mode_driver") == [(None,)]
        assert woken == [(MAIN, op_id)] * 3
        assert await drivers.run_once(rig.context, now=NOW) == 0
        assert len(woken) == 3  # never again
        # a later step without a wake keeps a wake that still waits
        async with pool.connection() as conn:
            await conn.execute("UPDATE runner.mode_driver SET wake_ref = %s", (op_id,))
            mode = state.TaskMode(TASK, "test", CHOOSER, None)
            await drivers._save(conn, mode, step="woken", counters={"runs": 1}, next_at=None, at=NOW)
        assert await rig.rows("SELECT wake_ref::text FROM runner.mode_driver") == [(op_id,)]

    _run(store_dsn, body)


def test_a_wake_without_a_main_session_waits(store_dsn: str, rig_factory: Any) -> None:
    hub, woken = rig_factory()

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        await rig.store(section())
        mode = state.TaskMode(TASK, "test", CHOOSER, None)
        ref = "0193000c-0000-7000-8000-000000000031"
        async with pool.connection() as conn:
            await drivers._save(conn, mode, step="woken", counters={}, next_at=None, at=NOW, wake_ref=ref)
        assert not await drivers._wake_due(rig.context, mode)  # no live main session with a VM
        assert woken == []

    _run(store_dsn, body)


def test_a_device_takes_over_the_reported_state(store_dsn: str, rig_factory: Any) -> None:
    hub, woken = rig_factory()

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        async with pool.connection() as conn:
            await session(conn)
        reported = {"step": "woken", "counters": {"runs": 3}, "next_at": None, "at": "2026-11-26T09:00:00.000Z"}
        await rig.store(section({TASK: [entry(driver=reported)]}))
        assert await drivers.run_once(rig.context, now=NOW) == 0  # nothing left to do in that step
        assert await rig.rows("SELECT count(*) FROM runner.operation") == [(0,)]
        later = {**reported, "step": START, "next_at": "2026-11-26T11:00:00.000Z"}
        await rig.store(section({TASK: [entry(driver=later)]}))
        assert await drivers.run_once(rig.context, now=NOW) == 0  # not due yet
        assert await drivers.run_once(rig.context, now=NOW + timedelta(hours=2)) == 1
        odd = {"step": 1, "counters": [], "next_at": 2}
        await rig.store(section({TASK: [entry("other", driver=odd)]}))
        assert await drivers.run_once(rig.context, now=NOW) == 0  # a mode without a driver on this device

    _run(store_dsn, body)


def test_without_a_main_session_with_a_vm_nothing_runs(store_dsn: str, rig_factory: Any) -> None:
    hub, woken = rig_factory()

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        async with pool.connection() as conn:
            await session(conn, vm=None)
        await rig.store(section())
        assert await drivers.run_once(rig.context, now=NOW) == 0
        assert hub.calls == []

    _run(store_dsn, body)


def test_switched_off_meanwhile_and_unreachable_reports(store_dsn: str, rig_factory: Any) -> None:
    async def body(pool: AsyncConnectionPool[Any]) -> None:
        async with pool.connection() as conn:
            await session(conn)
            await state.store(conn, section())
        rig_factory(Hub(answer={"on": False}))
        assert await drivers.run_once(SimpleNamespace(pool=pool), now=NOW) == 1
        async with pool.connection() as conn:
            cursor = await conn.execute("SELECT count(*) FROM runner.mode_driver")
            assert await cursor.fetchone() == (0,)  # the hub said off: the driver forgets its state

    _run(store_dsn, body)


def test_the_report_without_a_sync_runtime_or_a_reachable_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    mode = state.TaskMode(TASK, "test", CHOOSER, None)
    monkeypatch.setattr(drivers, "runtime", lambda _c: None)
    assert asyncio.run(drivers._report(None, mode, Step("s", {}, None), NOW))
    for failure in (HubRefusal(404, "not_found"), HubTransportError("unreachable")):
        hub = Hub(failure=failure)
        monkeypatch.setattr(drivers, "runtime", lambda _c, hub=hub: SimpleNamespace(client=hub))
        assert asyncio.run(drivers._report(None, mode, Step("s", {}, 5.0), NOW))
        assert hub.calls[0][2]["driver"]["next_at"] == "2026-11-26T10:00:05.000Z"


def test_the_rate_budget_per_identity(store_dsn: str, rig_factory: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    hub, woken = rig_factory()

    @dataclass(frozen=True)
    class Reader:
        reads_github: bool = True
        watches: frozenset[str] = frozenset()
        pulls: bool = False

        async def step(self, current: Current) -> Step:
            return Step("read", {"reads": int(current.counters.get("reads", 0)) + 1}, 0.0)

    monkeypatch.setattr(drivers, "DRIVERS", {"test": Reader()})

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        async with pool.connection() as conn:
            await session(conn)
        await rig.store(section())
        budget = Budget(per_hour=2)
        assert await drivers.run_once(rig.context, now=NOW, budget=budget) == 1
        assert await drivers.run_once(rig.context, now=NOW, budget=budget) == 1
        assert await drivers.run_once(rig.context, now=NOW, budget=budget) == 0  # used up: waits for the window
        assert await rig.rows("SELECT next_at FROM runner.mode_driver") == [(NOW + timedelta(hours=1),)]
        assert await rig.rows("SELECT identity, used FROM runner.mode_rate") == [(f"github:{CHOOSER}", 2)]
        assert await drivers.run_once(rig.context, now=NOW + timedelta(hours=1), budget=budget) == 1
        assert await rig.rows("SELECT used FROM runner.mode_rate") == [(1,)]
        assert woken == []

    _run(store_dsn, body)


@dataclass
class Watcher:
    """A driver that keeps what its steps see and changes nothing (ADR-840 section 2: the frame's new inputs)."""

    seen: list[Current]
    rest: float | None = None
    reads_github: bool = False
    watches: frozenset[str] = frozenset({"github.push"})
    pulls: bool = True

    async def step(self, current: Current) -> Step:
        self.seen.append(current)
        return Step(current.step, current.counters, self.rest)


def test_a_step_sees_the_watched_records_the_turn_and_the_pull_requests(
    store_dsn: str, rig_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, woken = rig_factory()
    watcher = Watcher([])
    monkeypatch.setattr(drivers, "DRIVERS", {"test": watcher})
    monkeypatch.setattr(drivers, "RECORDS_PER_TYPE", 2)
    monkeypatch.setattr(drivers, "runtime", lambda _c: SimpleNamespace(client=hub, storage_key=b"key"))
    asked: list[tuple[str, str, bytes, bool]] = []
    local: set[tuple[str, int]] = set()

    async def task_pulls(
        _context: Any, _pool: Any, task_id: str, *, wg_id: str, storage_key: bytes, hub: bool = False
    ) -> set[tuple[str, int]]:
        asked.append((task_id, wg_id, storage_key, hub))
        return {("example-org/example-repo", 7)} if hub else set(local)

    monkeypatch.setattr(results, "task_pulls", task_pulls)

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        async with pool.connection() as conn:
            await session(conn)
            await session(conn, "0193000c-0000-7000-8000-000000000012", task=OTHER_TASK)
            await records.update(conn, MAIN, state="idle")
            main = await records.get(conn, MAIN)
            other = await records.get(conn, "0193000c-0000-7000-8000-000000000012")
            assert main is not None
            assert other is not None
            for minute, (owner, op_type) in enumerate(
                [
                    (main, "github.push"),
                    (main, "github.push"),
                    (main, "github.commit"),
                    (other, "github.push"),
                    (main, "github.push"),
                ]
            ):
                ref = await drivers.request(conn, owner, CHOOSER, op_type, {"n": minute})
                at = NOW - timedelta(minutes=10 - minute)
                await conn.execute("UPDATE runner.operation SET created_at = %s WHERE id = %s", (at, ref))
        await rig.store(section())
        assert await drivers.run_once(rig.context, now=NOW) == 0  # nothing changed: no step taken, no report
        [seen] = watcher.seen
        assert (seen.at, seen.turn_ended) == (NOW, True)
        # the task's own records of the watched type, newest first, at most RECORDS_PER_TYPE
        assert [(record.type, dict(record.params)) for record in seen.records] == [
            ("github.push", {"n": 4}),
            ("github.push", {"n": 1}),
        ]
        assert seen.records[0].state == "received"
        assert seen.records[0].result is None
        # no pull request on this device: the hub's registration of another device
        assert seen.pulls == frozenset({("example-org/example-repo", 7)})
        assert asked == [(TASK, WG, b"key", False), (TASK, WG, b"key", True)]
        assert hub.calls == []
        # a driver that rests keeps the time of its next look, without a report
        watcher.rest = 60.0
        local.add(("example-org/example-repo", 9))
        asked.clear()
        assert await drivers.run_once(rig.context, now=NOW) == 0
        assert await rig.rows("SELECT step, next_at FROM runner.mode_driver") == [(START, NOW + timedelta(seconds=60))]
        assert watcher.seen[-1].pulls == frozenset({("example-org/example-repo", 9)})
        assert asked == [(TASK, WG, b"key", False)]  # this device knows one: the hub is not asked
        assert hub.calls == []
        # not due: nothing is read, not even the pull requests
        assert await drivers.run_once(rig.context, now=NOW + timedelta(seconds=30)) == 0
        assert len(watcher.seen) == 2
        assert len(asked) == 1
        # a working session: its turn has not ended
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="working")
        assert await drivers.run_once(rig.context, now=NOW + timedelta(seconds=60)) == 0
        assert watcher.seen[-1].turn_ended is False

    _run(store_dsn, body)


def test_the_pull_requests_need_a_main_session_and_the_sync_runtime(
    store_dsn: str, rig_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, woken = rig_factory()
    watcher = Watcher([])
    monkeypatch.setattr(drivers, "DRIVERS", {"test": watcher})

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        rig = Rig(pool, hub, woken)
        await rig.store(section())
        assert await drivers.run_once(rig.context, now=NOW) == 0  # no main session: no step
        assert watcher.seen == []
        async with pool.connection() as conn:
            await session(conn)
            main = await records.get(conn, MAIN)
        assert main is not None
        monkeypatch.setattr(drivers, "runtime", lambda _c: None)
        assert await drivers._pulls(rig.context, main) == frozenset()
        assert await drivers.run_once(rig.context, now=NOW) == 0
        assert watcher.seen[-1].pulls == frozenset()
        assert watcher.seen[-1].turn_ended is False

    _run(store_dsn, body)


class Env:
    def __init__(self, pool: AsyncConnectionPool[Any]) -> None:
        self.pool = pool
        self.prompts: list[tuple[str, str, str]] = []
        self.failure: Exception | None = None
        self.lines: list[str] = []

    def log(self, line: str) -> None:
        self.lines.append(line)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection[Any]]:
        async with self.pool.connection() as conn:
            yield conn

    async def client(self, _row: Any) -> Any:
        env = self

        class Guest:
            async def __aenter__(self) -> Guest:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            async def register_prompt(
                self, session_id: str, prompt_id: str, text: str, line: str | None = None
            ) -> None:
                if env.failure is not None:
                    raise env.failure
                env.prompts.append((session_id, prompt_id, text))

        return Guest()


class Deliverer:
    """The deliverer's parts the wake uses; `advance` hands the session's pending rows to the guest when `hands`."""

    def __init__(self, env: Env, outcome: str = RESUMED) -> None:
        self.env = env
        self.outcome = outcome
        self.resumed: list[str] = []
        self.resumer = self
        self.wanted: dict[str, int] = {}
        self.hands = True
        self.advanced: list[str] = []

    def lock(self, _session_id: str) -> Any:
        return asyncio.Lock()

    async def resume(self, session: Any) -> str:
        self.resumed.append(session.id)
        return self.outcome

    async def advance(self, session_id: str) -> None:
        self.advanced.append(session_id)
        if self.hands:
            async with self.env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.prompt_delivery SET state = 'typed' WHERE session_id = %s AND state = 'pending'",
                    (session_id,),
                )


def test_an_instruction_of_a_person_goes_before_the_wake(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A wake never displaces an instruction of a person (PROMPT-UNDELIVERED): a waiting one is handed over first; when
    the delivery cannot hand it over now, or waits for the session's lock, the wake waits (`wake_deferred`)."""
    ref = "0193000c-0000-7000-8000-000000000032"
    event = "0193000c-0000-7000-8000-000000000033"

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Deliverer(env)

        async def vm_running(_env: Any, _session: Any) -> Any:
            return SimpleNamespace(id="vm-00000001")

        monkeypatch.setattr(prompts_wake, "vm_running", vm_running)
        monkeypatch.setattr(drivers, "deliverer_for", lambda _c: deliverer)
        async with pool.connection() as conn:
            await session(conn)
            await conn.execute(
                "INSERT INTO runner.prompt_delivery (event_id, session_id, task_id, scope_seq, state)"
                " VALUES (%s, %s, %s, 1, 'pending')",
                (event, MAIN, TASK),
            )
        deliverer.hands = False  # the delivery cannot hand it over now (a backoff, a running turn)
        assert not await drivers.wake(None, MAIN, ref, CHOOSER)
        assert env.prompts == []
        assert deliverer.advanced == [MAIN]
        assert any(f"wake_deferred session_id={MAIN}" in line for line in env.lines)
        deliverer.wanted[MAIN] = 1  # a delivery waits for the session's lock
        assert not await drivers.wake(None, MAIN, ref, CHOOSER)
        deliverer.wanted.clear()
        deliverer.hands = True
        assert await drivers.wake(None, MAIN, ref, CHOOSER)  # the instruction first, then the wake
        assert deliverer.advanced == [MAIN, MAIN, MAIN]
        assert [prompt_id for _sid, prompt_id, _text in env.prompts] == [stable_ping_id("mode.wake", ref)]

    _run(store_dsn, body)


def test_the_wake_up(store_dsn: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ref = "0193000c-0000-7000-8000-000000000030"

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Deliverer(env)
        running: dict[str, Any] = {"row": SimpleNamespace(id="vm-00000001")}

        async def vm_running(_env: Any, _session: Any) -> Any:
            return running["row"]

        monkeypatch.setattr(prompts_wake, "vm_running", vm_running)
        monkeypatch.setattr(drivers, "deliverer_for", lambda _c: None)
        assert not await drivers.wake(None, MAIN, ref)
        monkeypatch.setattr(drivers, "deliverer_for", lambda _c: deliverer)
        assert not await drivers.wake(None, MAIN, ref, CHOOSER)  # no such session
        async with pool.connection() as conn:
            await session(conn)
        assert await drivers.wake(None, MAIN, ref, CHOOSER)
        [(session_id, prompt_id, text)] = env.prompts
        assert (session_id, text) == (MAIN, drivers.WAKE.format(ref=ref))
        assert prompt_id == stable_ping_id("mode.wake", ref)
        # stored as the platform's prompt with the person who chose the mode (its turn never counts as an instruction)
        stored = await Rig(pool, Hub(), []).rows(
            "SELECT session_id::text, actor_id::text, cause FROM runner.platform_prompt WHERE prompt_id = %s",
            prompt_id,
        )
        assert stored == [(MAIN, CHOOSER, drivers.CAUSE)]
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="suspended")
        assert await drivers.wake(None, MAIN, ref)
        assert deliverer.resumed == [MAIN]
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="resuming")
        assert await drivers.wake(None, MAIN, ref)  # resumed for an instruction just now: not resumed again
        assert deliverer.resumed == [MAIN]
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="suspended")
        deliverer.outcome = "retry"
        assert not await drivers.wake(None, MAIN, ref)
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="idle")
        running["row"] = None
        assert not await drivers.wake(None, MAIN, ref)
        running["row"] = SimpleNamespace(id="vm-00000001")
        env.failure = RunnerError("guest_unreachable", "x")
        assert not await drivers.wake(None, MAIN, ref)
        async with pool.connection() as conn:
            await records.update(conn, MAIN, state="stopped")
        assert not await drivers.wake(None, MAIN, ref)

    _run(store_dsn, body)
