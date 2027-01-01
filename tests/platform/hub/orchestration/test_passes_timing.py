"""Timing (ADR-1191): the calls of the passes answer within the maximum in the hub's process on a real PostgreSQL, and
so does every step the job, the fetch of the notices and the attention record take for them.

Volume: 1,000 users with a hosted orchestrator and 200 watched tasks each, none of which works; 2,000 tasks that work,
each watched by another user, which every look reads; 200,000 leads of other users; the measured user with 5,600 watched
tasks, each with an open event, 5,000 of them led by another orchestrator.

Measured beside the routes: a write of the hosted orchestrator that goes on after both checks of the lead (`gate`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.orchestration import events, passes
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orchestration.hosted_support import PASSES, Hosted
from tests.platform.hub.orchestration.support import Crew
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

ADDRESSES = ("/v1/me/orchestration/passes",)
"""The measured route, by which `scripts/measure_response_time.py` finds this test."""
SEED = f"""
CREATE TEMP TABLE others AS SELECT {V7} AS usr, {V7} AS task FROM generate_series(1, 1000);
CREATE TEMP TABLE looked AS SELECT usr, {V7} AS task FROM others, generate_series(1, 200);
INSERT INTO looked SELECT %(user)s, {V7} FROM generate_series(1, 5600);
CREATE TEMP TABLE works AS SELECT {V7} AS usr, {V7} AS task FROM generate_series(1, 2000);
CREATE TEMP TABLE made AS SELECT task, state, row_number() OVER () AS n
  FROM (SELECT task, 'idle' AS state FROM others UNION ALL SELECT task, 'idle' FROM looked
    UNION ALL SELECT task, 'working' FROM works) t;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number, status_at,
  rank)
SELECT task, %(org)s, %(wg)s, {V7}, state, %(old)s, %(old)s, %(old)s, 1000000 + n, %(old)s,
  'i' || lpad(n::text, 9, '0') || 'i'
  FROM made;
INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number)
SELECT task, usr, %(old)s, 1 FROM others;
INSERT INTO hub.orchestrator_passes (user_id, last_pass, last_cause, last_at, last_session)
SELECT usr, {V7}, 'schedule', %(last)s, {V7} FROM others;
INSERT INTO hub.orchestrator_watch (user_id, task_id, since) SELECT usr, task, %(old)s FROM looked
  UNION ALL SELECT usr, task, %(old)s FROM works;
UPDATE hub.orchestrator_watch SET event = 'idle', event_at = %(last)s WHERE user_id = %(user)s;
INSERT INTO hub.orchestrator_lead (user_id, target, task_id, holder_agent, holder_name, since, until, way)
SELECT user_id, task_id::text, task_id, user_id, 'release-lead', %(old)s, %(end)s, 'set'
  FROM hub.orchestrator_watch WHERE user_id = %(user)s LIMIT 5000;
INSERT INTO hub.orchestrator_lead (user_id, target, repo, number, holder_name, since, until, way)
SELECT {V7}, 'some/repo#' || n, 'some/repo', n, 'hosted', %(old)s, %(end)s, 'set' FROM generate_series(1, 200000) n
"""
SEEDED = (
    "hub.task",
    "hub.hosted_orchestrator_task",
    "hub.orchestrator_passes",
    "hub.orchestrator_watch",
    "hub.orchestrator_lead",
)


class Traced:
    """Keeps the longest statements of each measured request, so that a slow one names what it waited for."""

    def __init__(self, timer: Timer, monkeypatch: pytest.MonkeyPatch) -> None:
        self.timer, self.done = timer, timing.statement_done
        self.noted: list[tuple[float, str]] = []
        self.calls: list[tuple[float, list[tuple[float, str]]]] = []
        monkeypatch.setattr(timing, "statement_done", self.note)

    def note(self, query: Any, seconds: float, *, command: bool = False, fixed: timing.Shape | None = None) -> None:
        shape = fixed or (timing.command_shape(query) if command else timing.shape_of(query))
        self.noted.append((round(seconds * 1000, 1), shape.text[:80]))
        self.done(query, seconds, command=command, fixed=fixed)

    def call(self, work: Callable[[], object]) -> Callable[[], None]:
        def run() -> None:
            self.noted.clear()
            work()
            self.calls.append((round(self.timer.seen[-1] * 1000, 1), sorted(self.noted, reverse=True)[:3]))

        return run

    def measure(self, bench: Bench, name: str) -> list[float]:
        bench.routes[name] = self.call(bench.routes[name])
        durations = bench.measure(name, calls=100, warm=10)
        for whole, statements in sorted(self.calls, reverse=True)[:3]:
            print("the longest calls", name, whole, statements)
        self.calls.clear()
        return durations


@pytest.mark.timing
def test_the_passes_stay_below_the_maximum(
    crew: Crew, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hosted, now = Hosted(crew), crew.hub.clock()
    values = {
        "user": crew.user,
        "org": hosted.desk.org,
        "wg": hosted.desk.wg,
        "old": now - timedelta(days=30),
        "last": now - timedelta(minutes=15),
        "end": now + timedelta(days=7),
    }
    with migrated_db.admin() as admin:
        # the seed is what the routes left over months: the triggers of the other tables (history, counters) have run
        admin.execute("SET session_replication_role = replica")
        for statement in SEED.split(";"):
            admin.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)
    assert ADDRESSES == (PASSES,)
    timer = Timer(crew.hub.app.middleware_stack)
    monkeypatch.setattr(crew.hub.app, "middleware_stack", timer)
    bench = Bench(crew.checkpoints, timer)
    traced = Traced(timer, monkeypatch)

    def steer(action: str) -> None:
        answer = crew.main.send("POST", PASSES, {"action": action})
        assert answer[0] == 200, answer

    def opened() -> None:
        """A pass is open."""
        steer("resume")
        hosted.sweep()

    hosted.sweep()
    assert len(hosted.row().event_tasks) == events.EVENTS_MAX  # the largest open pass
    bench.routes = {
        f"GET {PASSES}": hosted.seen,
        f"POST {PASSES} pause": lambda: steer("pause"),
        f"POST {PASSES} resume": lambda: steer("resume"),
        "GET /v1/device/notices with the largest pass": hosted.listed,
    }
    bench.resets = {name: lambda: crew.hub.clock.advance(1) for name in bench.routes}
    bench.resets[f"POST {PASSES} pause"] = opened
    bench.resets[f"POST {PASSES} resume"] = lambda: steer("pause")
    measured: dict[str, list[float]] = {}
    for name in bench.routes:
        opened()
        measured[name] = traced.measure(bench, name)
    steer("pause")
    steer("resume")  # no pass is open: the next step orders one
    user, at = UUID(crew.user), crew.hub.clock()
    pages: list[float] = []
    with crew.hub.pool.connection() as connection:
        found = [(event.task, "failed") for event in events.opened(connection, user, at)]

    def looked(connection: psycopg.Connection[Any]) -> None:
        """One whole look of the job at every user, each page a statement of its own."""
        after: UUID | None = UUID(int=0)
        while after is not None:
            started = time.perf_counter()
            _users, after = passes.candidates(connection, now, after)
            pages.append(time.perf_counter() - started)

    measured["the job's step that orders a pass"] = [
        _alone(crew, lambda c: passes.step(c, user, at)) for _ in range(30)
    ]
    measured["100 events of attention records"] = [
        _alone(crew, lambda c: events.record(c, found, at)) for _ in range(30)
    ]
    for _ in range(3):
        _alone(crew, looked)
    assert len(pages) == 3 * 21  # 1,001 users
    measured["a page of the job's look at the users"] = pages
    measured |= writes(hosted, bench, traced)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: max(durations) for name, durations in measured.items() if max(durations) >= BOUND_SECONDS}
    assert not over, over


def writes(hosted: Hosted, bench: Bench, traced: Traced) -> dict[str, list[float]]:
    """A write of the hosted orchestrator that goes on after both checks of the lead (module docstring)."""
    crew, tasks = hosted.crew, [""]

    def close() -> None:
        answer = crew.hosted.send("POST", f"/v1/tasks/{tasks[-1]}/close", {}, contract=False)
        assert answer[0] == 200, answer

    def fresh() -> None:
        crew.hub.clock.advance(1)
        tasks.append(crew.task())

    name = "a write after both checks of the lead"
    bench.routes[name], bench.resets[name] = close, fresh
    return {name: traced.measure(bench, name)}


def _alone(crew: Crew, work: Callable[[psycopg.Connection[Any]], object]) -> float:
    """The seconds of `work` in a transaction that is rolled back, so every call starts from the same rows."""
    with crew.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        started = time.perf_counter()
        work(connection)
        return time.perf_counter() - started
