"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 1 and 2, ADR-2431 decision 9 as amended): what the two calls
that create a main session - `POST /v1/tasks` and a follow-up `POST /v1/tasks/{task}/prompts` that creates one - cost
at the hub, and what the placement after the answer costs the device, measured the same way before and after #2763.

The scene is the one of `test_placement_routes_timing.py` (the estate of `test_runner_version_timing.py` and the
writer's own records with their refusals, `_seed`). Only tables, columns and hooks the hub had before #2763 are used,
so the file runs unchanged on its base: there the request places the session itself, after it the scheduler's worker
places it right after the answer (`agent_hub.scheduler.signals`). After every call the test waits for the worker
(`signals.wait`, a no-op where the request placed it), so each call's placement is counted before the next call.

Measured per route, `TRIES` calls each, and printed (the figures of #2763):

- the duration at the hub (`HubTime`, ADR-1191 section 2), held to the bound for every single call;
- the statements and their time by owner (`agent_hub.http.timing`): the route's own, and the worker's
  (`signal scheduler`);
- how long each transaction holds the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`, which the placement's
  `occupancy.lock` is): from the statement that takes it to the `COMMIT` or `ROLLBACK` of its connection, by owner;
- the delay until the device learns its session: from the call's start at the client to the `session.start` hint
  for that session (`agent_hub.stream.publish`), one hint per call."""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db import pool as pool_module
from agent_hub.http import timing
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.stream import publish
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_placement_routes_timing import _ENDED, _seed
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, TRIES, HubTime, _estate, _ok
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every request within 100 ms, each single one."""
CREATE = "POST /v1/tasks"
PROMPT = "POST /v1/tasks/{task}/prompts"
WORKER = "signal scheduler"
"""The owners of the statements in the hub's own timing (`agent_hub.http.timing.Owner.name`): the two routes and the
scheduler's worker."""
START = "session.start"
"""The device hint that tells a device its new session (`agent_hub.stream.publish.hint`)."""


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[ConnectionPool[psycopg.Connection[Any]]]:
    """The served hub's pool (as `test_placement_routes_timing.hub_pool`): the browser's calls borrow from the general
    lane as in production."""
    dsn = parse_connection_string(migrated_db.writer_url)
    served = getattr(pool_module, "open_served_pool", None)
    pool = served(dsn) if served is not None else pool_module.open_pool(dsn, general_size=pool_module.GENERAL_POOL_MAX)
    try:
        yield pool
    finally:
        pool.close()


class LockHolds:
    """How long each transaction of the hub's timed connections holds the audit lock: from the statement that takes
    it (`pg_advisory_xact_lock` or `pg_try_advisory_xact_lock` of `AUDIT_LOCK`) to the end of its transaction (the
    `COMMIT` or `ROLLBACK` psycopg sends through `TimedConnection._exec_command`), by the owner that took it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._taken: dict[int, tuple[str, float]] = {}
        self.held: dict[str, list[float]] = defaultdict(list)

    def taken(self, connection: object, query: object, params: object) -> None:
        if not isinstance(params, tuple | list) or AUDIT_LOCK not in params:
            return
        if "advisory_xact_lock" not in timing.query_text(query):
            return
        owner = timing.CURRENT.get()
        with self._lock:
            self._taken.setdefault(id(connection), (owner.name if owner is not None else "-", time.perf_counter()))

    def ended(self, connection: object) -> None:
        with self._lock:
            found = self._taken.pop(id(connection), None)
            if found is not None:
                self.held[found[0]].append(time.perf_counter() - found[1])

    def clear(self) -> None:
        with self._lock:
            self.held.clear()


def _ends(command: object) -> bool:
    """Whether `command` ends the connection's transaction (not a savepoint's)."""
    text = bytes(command).decode() if isinstance(command, bytes | bytearray) else timing.query_text(command)
    return text.strip().upper() in {"COMMIT", "ROLLBACK"}


def _watched(monkeypatch: pytest.MonkeyPatch, holds: LockHolds) -> None:
    """`holds` sees every statement and every command of the hub's timed connections."""
    execute = timing.TimedCursor.execute
    command = timing.TimedConnection._exec_command

    def timed_execute(self: Any, query: Any, params: Any = None, **kwargs: Any) -> Any:
        found = execute(self, query, params, **kwargs)
        holds.taken(self._conn, query, params)
        return found

    def timed_command(self: Any, sent: Any, *args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
        result = yield from command(self, sent, *args, **kwargs)
        if _ends(sent):
            holds.ended(self)
        return result

    monkeypatch.setattr(timing.TimedCursor, "execute", timed_execute)
    monkeypatch.setattr(timing.TimedConnection, "_exec_command", timed_command)


class Starts:
    """The publisher in front of the hub's own: when each `session.start` hint was published, by its session."""

    def __init__(self, behind: publish.Publisher) -> None:
        self.behind = behind
        self._lock = threading.Lock()
        self.at: dict[str, float] = {}

    def publish(self, item: publish.Published) -> None:
        if item.audience.kind == "device" and item.frame == START:
            with self._lock:
                self.at.setdefault(str(item.data.get("session_id")), time.perf_counter())
        self.behind.publish(item)


def _statements(owners: tuple[str, ...]) -> dict[str, tuple[int, float]]:
    """`(statements, seconds)` of each owner of `owners` so far (`timing.TIMINGS`)."""
    found = dict.fromkeys(owners, (0, 0.0))
    for item in timing.TIMINGS.snapshot().statements:
        if item.owner in found:
            count, seconds = found[item.owner]
            found[item.owner] = (count + item.count, seconds + item.seconds)
    return found


def _measured(
    name: str,
    route: str,
    call: Callable[[], str],
    *,
    hub_time: HubTime,
    holds: LockHolds,
    starts: Starts,
) -> list[float]:
    """`TRIES` calls of `call` (one request each, answering the session it created), each followed by the worker;
    printed: the figures of the module docstring. The durations at the hub."""
    before = _statements((route, WORKER))
    holds.clear()
    hub: list[float] = []
    delays: list[float] = []
    for _ in range(TRIES):
        seen = len(hub_time.seconds)
        begun = time.perf_counter()
        session = call()
        scheduler_signals.wait()
        assert len(hub_time.seconds) == seen + 1, "a measured call makes exactly one request"
        hub.append(hub_time.seconds[-1])
        assert session in starts.at, f"the device of {session} was told its session"
        delays.append(starts.at[session] - begun)
    after = _statements((route, WORKER))
    for owner in (route, WORKER):
        count = after[owner][0] - before[owner][0]
        seconds = after[owner][1] - before[owner][1]
        print(
            f"E-87 {name} statements of {owner}: {count / TRIES:.1f} per call, {seconds * 1000 / TRIES:.1f} ms per"
            " call"
        )
    for owner, held in sorted(holds.held.items()):
        print(
            f"E-87 {name} audit lock held by {owner}: {len(held)} times, longest {max(held) * 1000:.1f} ms, every"
            f" ms {[round(value * 1000, 1) for value in held]}"
        )
    print(f"E-87 {name}: {max(hub) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in hub]}")
    print(
        f"E-87 {name} until the device is told: longest {max(delays) * 1000:.1f} ms; every call ms"
        f" {[round(value * 1000, 1) for value in delays]}"
    )
    return hub


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_answer_the_audit_lock_and_the_device_before_and_after_the_placement_after_the_answer(
    world: World,
    *,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    _estate(desk, owner)
    _seed(desk, owner)
    quiet(migrated_db, *SEEDED, "hub.credential", "hub.access_limit", "hub.audit")
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    holds = LockHolds()
    _watched(monkeypatch, holds)
    starts = Starts(publish.LIVE)
    starts.behind = publish.set_publisher(starts)
    writer = desk.scene.writer
    tasks: list[str] = []

    def created() -> str:
        response = desk.create(writer)
        _ok(response)
        tasks.append(response.json()["task"]["task_id"])
        return str(response.json()["session"]["session_id"])

    figures: dict[str, list[float]] = {}
    try:
        figures[CREATE] = _measured(CREATE, CREATE, created, hub_time=hub_time, holds=holds, starts=starts)
        for task in tasks:
            desk.execute(_ENDED, hub.clock(), task)
        remaining = iter(tasks)

        def prompted() -> str:
            response = desk.prompt(writer, next(remaining))
            _ok(response)
            return str(response.json()["session_id"])

        name = f"{PROMPT} (new main session)"
        figures[name] = _measured(name, PROMPT, prompted, hub_time=hub_time, holds=holds, starts=starts)
    finally:
        publish.set_publisher(starts.behind)
    placed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND device_id IS NOT NULL"
        " AND state <> 'stopped'",
        tasks,
    )
    assert placed[0][0] == TRIES, "every follow-up's main session is placed"
    over = {name: max(values) for name, values in figures.items() if max(values) > BOUND}
    assert not over, over
