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
- how long each transaction holds the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`) or, without it, the
  placement lock (`agent_hub.scheduler.occupancy.LOCK`): from the statement that takes it to the `COMMIT` or `ROLLBACK`
  of its connection, by lock and owner. The route holds the audit lock for its own events; the worker's placement holds
  the placement lock and never the audit lock (ADR-2964);
- the delay until the device learns its session: from the call's start at the client to the `session.start` hint
  for that session (`agent_hub.stream.publish`), one hint per call.

The test marked `timing` holds the bound. The test of every run (ADR-3753) makes the same calls on the scene's two
devices and judges no time: which lock the route and the worker hold, and that the device is told each session."""

from __future__ import annotations

import sys
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db import pool as pool_module
from agent_hub.http import maximum, timing
from agent_hub.scheduler import occupancy
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.stream import publish
from tests.platform.hub import scheduler_hold
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_placement_routes_timing import _ENDED, _seed
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, TRIES, HubTime, _estate, _ok
from tests.platform.hub.scheduler_hold import unwaited
from tests.platform.hub.tasks.support import Desk

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request within the maximum, each single one."""
CREATE = "POST /v1/tasks"
PROMPT = "POST /v1/tasks/{task}/prompts"
WORKER = "signal scheduler"
"""The owners of the statements in the hub's own timing (`agent_hub.http.timing.Owner.name`): the two routes and the
scheduler's worker."""
AUDIT, PLACEMENT = "audit lock", "placement lock"
"""The locks `LockHolds` tells apart; a transaction that takes both holds the audit lock."""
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
    """How long each transaction of the hub's timed connections holds the audit lock, or the placement lock without the
    audit lock: from the statement that takes it (`pg_advisory_xact_lock` or `pg_try_advisory_xact_lock` of `AUDIT_LOCK`
    or `occupancy.LOCK`) to the end of its transaction (the `COMMIT` or `ROLLBACK` psycopg sends through
    `TimedConnection._exec_command`), by the lock and the owner that took it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._taken: dict[int, tuple[tuple[str, str], float]] = {}
        self.held: dict[tuple[str, str], list[float]] = defaultdict(list)

    def taken(self, connection: object, query: object, params: object) -> None:
        if not isinstance(params, tuple | list) or not {AUDIT_LOCK, occupancy.LOCK}.intersection(
            key for key in params if isinstance(key, int)
        ):
            return
        if "advisory_xact_lock" not in timing.query_text(query):
            return
        owner = timing.CURRENT.get()
        name = owner.name if owner is not None else "-"
        with self._lock:
            found = self._taken.get(id(connection))
            if found is None or (AUDIT_LOCK in params and found[0][0] == PLACEMENT):
                lock = AUDIT if AUDIT_LOCK in params else PLACEMENT
                self._taken[id(connection)] = ((lock, name), time.perf_counter() if found is None else found[1])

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
    ahead: Callable[[], None],
) -> tuple[list[float], dict[tuple[str, str], list[float]]]:
    """`TRIES` calls of `call` (one request each, answering the session it created), each followed by the worker;
    `ahead` runs before each, outside its times and its holds. In every single call the route held the audit lock
    and the worker the placement lock, so a call whose hold the watchers do not see fails here, and so does a worker
    that held the audit lock (ADR-2964). Printed: the figures of the module docstring. The durations at the hub, and
    every hold by its lock and owner."""
    before = _statements((route, WORKER))
    every: dict[tuple[str, str], list[float]] = defaultdict(list)
    hub: list[float] = []
    delays: list[float] = []
    for number in range(1, TRIES + 1):
        ahead()
        holds.clear()
        seen = len(hub_time.seconds)
        begun = time.perf_counter()
        session = call()
        scheduler_signals.wait()
        assert len(hub_time.seconds) == seen + 1, "a measured call makes exactly one request"
        hub.append(hub_time.seconds[-1])
        assert session in starts.at, f"the device of {session} was told its session"
        delays.append(starts.at[session] - begun)
        found = {owner: list(held) for owner, held in holds.held.items()}
        assert {(AUDIT, route), (PLACEMENT, WORKER)} <= set(found), f"{name}, call {number}: held {sorted(found)}"
        assert (AUDIT, WORKER) not in found, f"{name}, call {number}: the placement held the audit lock"
        for key, held in found.items():
            every[key].extend(held)
    after = _statements((route, WORKER))
    for owner in (route, WORKER):
        count = (after[owner][0] - before[owner][0]) / TRIES
        ms = (after[owner][1] - before[owner][1]) * 1000 / TRIES
        print(f"E-87 {name} statements of {owner}: {count:.1f} per call, {ms:.1f} ms per call")
    for (lock, owner), held in sorted(every.items()):
        print(
            f"E-87 {name} {lock} held by {owner}: {len(held)} times, longest {max(held) * 1000:.1f} ms, every"
            f" ms {[round(value * 1000, 1) for value in held]}"
        )
    print(f"E-87 {name}: {max(hub) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in hub]}")
    print(
        f"E-87 {name} until the device is told: longest {max(delays) * 1000:.1f} ms; every call ms"
        f" {[round(value * 1000, 1) for value in delays]}"
    )
    return hub, every


class Watched:
    """The routes of one test measured with one set of watchers (`watched`): the seconds of every request at the hub by
    name (`requests`) and of every hold of a lock by name, lock and owner (`held`)."""

    def __init__(self, hub_time: HubTime, holds: LockHolds, starts: Starts) -> None:
        self._hub_time, self._holds, self._starts = hub_time, holds, starts
        self.requests: dict[str, list[float]] = {}
        self.held: dict[str, list[float]] = {}

    def measured(
        self, name: str, route: str, call: Callable[[], str], ahead: Callable[[], None] = lambda: None
    ) -> None:
        """`_measured` of `route` under `name`, `ahead` before each call: it checks the holds of every single call."""
        self.requests[name], found = _measured(
            name, route, call, hub_time=self._hub_time, holds=self._holds, starts=self._starts, ahead=ahead
        )
        self.held.update({f"{name}, {lock} held by {owner}": held for (lock, owner), held in found.items()})

    def over(self, bound: float) -> dict[str, list[float]]:
        """Every request and every hold of `bound` seconds or more, in ms, by name."""
        every = {**self.requests, **self.held}
        found = {name: [round(value * 1000, 1) for value in values if value >= bound] for name, values in every.items()}
        return {name: values for name, values in found.items() if values}


@contextmanager
def watched(app: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Watched]:
    """The watchers of the module docstring on `app` until the block ends (the patches until the test ends)."""
    stack = app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(app, "middleware_stack", hub_time)
    holds = LockHolds()
    _watched(monkeypatch, holds)
    starts = Starts(publish.LIVE)
    starts.behind = publish.set_publisher(starts)
    try:
        yield Watched(hub_time, holds, starts)
    finally:
        publish.set_publisher(starts.behind)


def test_a_call_measured_at_the_client_ends_with_its_answer_not_with_the_placement(
    world: World, *, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`tests/platform/hub/scheduler_hold.unwaited`: the call returns while the worker still places its session, and the
    placement is there once the block ended. The placement waits here for the test, so the order needs no clock: a
    client that waited for the worker would never return (the wait below then ends it, and the test fails)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    returned = threading.Event()
    in_time: list[bool] = []
    work = scheduler_signals.started

    def started(where: str, params: tuple[Any, ...]) -> Iterator[float]:
        in_time.append(returned.wait(10))
        return work(where, params)

    monkeypatch.setattr(scheduler_signals, "started", started)
    with unwaited():
        response = desk.create(desk.scene.writer)
        returned.set()
    _ok(response)
    assert in_time
    assert all(in_time), "the client waited for the worker's placement"
    assert desk.session(response.json()["session"]["session_id"])["device_id"] is not None


def test_a_call_measured_at_the_client_leaves_a_held_worker_held(world: World, *, fleet: Fleet) -> None:
    """`unwaited` inside `scheduler_hold.held` changes nothing: neither its start nor its end releases the worker or
    waits for it, the client still returns without the placement after it, and only the end of `held` places both
    sessions."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)

    def device_of(response: Any) -> object:
        _ok(response)
        return desk.session(response.json()["session"]["session_id"])["device_id"]

    with scheduler_hold.held():
        with unwaited():
            inside = desk.create(desk.scene.writer)
        assert scheduler_hold.SCHEDULER_HELD.is_set(), "the inner block's end switched the client's wait on again"
        after = desk.create(desk.scene.writer)
        assert (device_of(inside), device_of(after)) == (None, None)
    assert not scheduler_hold.SCHEDULER_HELD.is_set()
    assert device_of(inside) is not None
    assert device_of(after) is not None


def _placed(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[float]]:
    """`TRIES` new tasks, then a follow-up of each once its main session ended: `_measured` judges the locks and the
    hint of every call, and every follow-up's main session is placed. The seconds of the requests by name."""
    writer = desk.scene.writer
    tasks: list[str] = []

    def created() -> str:
        response = desk.create(writer)
        _ok(response)
        tasks.append(response.json()["task"]["task_id"])
        return str(response.json()["session"]["session_id"])

    with watched(desk.hub.app, monkeypatch) as placements:
        placements.measured(CREATE, CREATE, created)
        for task in tasks:
            desk.execute(_ENDED, desk.hub.clock(), task)
        remaining = iter(tasks)

        def prompted() -> str:
            response = desk.prompt(writer, next(remaining))
            _ok(response)
            return str(response.json()["session_id"])

        placements.measured(f"{PROMPT} (new main session)", PROMPT, prompted)
    placed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND device_id IS NOT NULL"
        " AND state <> 'stopped'",
        tasks,
    )
    assert placed[0][0] == TRIES, "every follow-up's main session is placed"
    return placements.requests


def test_the_worker_places_under_its_own_lock_and_never_under_the_audit_lock(
    world: World, *, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "TRIES", 2)
    desk = Desk(org_device_scene(world))
    for device in (desk.scene.device, desk.scene.other_device):
        desk.online(device)
    _placed(desk, monkeypatch)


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
    _estate(desk, owner)
    _seed(desk, owner)
    quiet(migrated_db, *SEEDED, "hub.credential", "hub.access_limit", "hub.audit")
    requests = _placed(desk, monkeypatch)
    over = {name: max(values) for name, values in requests.items() if max(values) > BOUND}
    assert not over, over
