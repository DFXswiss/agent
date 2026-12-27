"""Timing (ADR-1191): the calls of the passes answer within 100 ms in the hub's process on a real PostgreSQL, and so
does every step the job, the fetch of the notices and the attention record take for them.

Volume: 1,000 users with a hosted orchestrator and 200 watched tasks each, none of which works; 2,000 tasks that work,
each watched by another user, which every look reads; 200,000 leads of other users; the measured user with 5,600 watched
tasks, each with an open event, 5,000 of them led by another orchestrator; 200,000 turns and rests of 2,000 sessions of
other tasks; 20 earlier sessions of the measured orchestrator with 1,000 turns each, all with a platform prompt.

The paths beside the routes: the transitions with which the orchestrator's session begins a turn (`delivery.began`) - of
the largest pass, which it delivers, of a pass cancelled meanwhile, of a person after a pass and of a person after a
person - and the hosted orchestrator's writes while another orchestrator holds the claim: a write refused by the first
check, the second check alone under the audit lock, a Telegram text to the orchestrator's own task, and, after a person
began a turn, a write that goes on after both checks.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.http import limits, timing
from agent_hub.monitorops import messages
from agent_hub.orchestration import delivery, events, gate, passes
from agent_hub.orchestration.holder import HOSTED
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orchestration.hosted_support import PASSES, Hosted
from tests.platform.hub.orchestration.support import Crew, refusal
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
SELECT {V7}, 'some/repo#' || n, 'some/repo', n, 'hosted', %(old)s, %(end)s, 'set' FROM generate_series(1, 200000) n;
CREATE TEMP TABLE ran AS SELECT {V7} AS session, task, 100 AS steps FROM works;
INSERT INTO ran SELECT {V7}, %(task)s, 2000 FROM generate_series(1, 20);
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)
SELECT session, task, %(org)s, %(wg)s, %(user)s, {V7}, 0, 'stopped', %(old)s FROM ran;
SET agent_hub.restoring = 'on';
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)
SELECT session, n, CASE WHEN mod(n, 2) = 1 THEN 'working' ELSE 'idle' END,
  CASE WHEN mod(n, 2) = 1 THEN 'platform_prompt' END, %(old)s::timestamptz + n * interval '10 minutes',
  %(old)s::timestamptz + n * interval '10 minutes' FROM ran, generate_series(1, steps) n
"""
"""`agent_hub.restoring`: the trigger that keeps a session's last activity leaves the seeded transitions alone."""
SEEDED = (
    "hub.session",
    "hub.session_transition",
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


OLD = timedelta(days=30)
"""How long before the test's time the seeded rows begin."""


def seed(hosted: Hosted, database: HubDatabase) -> None:
    """The volume of the module docstring, in a quiet database."""
    now = hosted.hub.clock()
    values = {
        "user": hosted.crew.user,
        "task": hosted.task,
        "org": hosted.desk.org,
        "wg": hosted.desk.wg,
        "old": now - OLD,
        "last": now - timedelta(minutes=15),
        "end": now + timedelta(days=7),
    }
    with database.admin() as admin:
        # the seed is what the routes left over months: the triggers of the other tables (history, counters) have run
        admin.execute("SET session_replication_role = replica")
        for statement in SEED.split(";"):
            admin.execute(statement, values if "%(" in statement else None)
    quiet(database, *SEEDED)


@pytest.mark.timing
def test_the_passes_stay_below_100_ms(
    crew: Crew, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hosted, now = Hosted(crew), crew.hub.clock()
    seed(hosted, migrated_db)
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
    measured |= delivered(hosted, owner, bench, traced)
    steer("pause")  # the session rests, so the claim is free
    measured |= turns(hosted, owner, bench, traced)
    measured |= lost(hosted, owner, bench, traced)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: max(durations) for name, durations in measured.items() if max(durations) >= BOUND_SECONDS}
    assert not over, over


REOPEN = (
    "UPDATE hub.orchestrator_passes SET pass_id = %s, cause = %s, ordered_at = %s, event_tasks = %s::uuid[],"
    " event_kinds = %s::text[], led_tasks = %s::uuid[] WHERE user_id = %s"
)


def begin(hosted: Hosted, reason: str | None, **named: str) -> None:
    """The resting session begins a turn, as its device's outbox reports it in one request."""
    outbox = hosted.crew.checkpoints.outbox
    item = outbox.transition(outbox.position() + 1, hosted.session, "working", reason, **named)
    [(_seq, _status, error)] = outbox.statuses(item)
    assert error is None, error


def delivered(hosted: Hosted, owner: psycopg.Connection[Any], bench: Bench, traced: Traced) -> dict[str, list[float]]:
    """The transition that delivers the largest open pass (module docstring), each call with a pass of its own."""
    hosted.sweep()
    row, key = hosted.row(), uuid7()
    assert len(row.event_tasks) == events.EVENTS_MAX

    def reopen() -> None:
        nonlocal key
        key = uuid7()
        hosted.hub.clock.advance(1)
        hosted.rest()
        order = (row.cause, row.ordered_at, list(row.event_tasks), list(row.event_kinds), list(row.led_tasks))
        owner.execute(REOPEN, (key, *order, hosted.user))

    def turn() -> None:
        prompt = messages.stable_id(delivery.PROMPT_KIND, UUID(key))
        begin(hosted, "platform_prompt", platform_prompt_id=str(prompt))
        found = hosted.row()
        assert (found.pass_id, found.last_pass, found.turn_pass) == (None, UUID(key), UUID(key))

    name = "POST /v1/device/outbox: the turn that delivers the largest pass"
    bench.routes[name], bench.resets[name] = turn, reopen
    found = {name: traced.measure(bench, name)}
    hosted.rest()
    return found


MARK = "UPDATE hub.orchestrator_passes SET turn_pass = %s WHERE user_id = %s"


def turns(hosted: Hosted, owner: psycopg.Connection[Any], bench: Bench, traced: Traced) -> dict[str, list[float]]:
    """The turns that deliver no pass (module docstring), each from a session that rests."""
    cancelled = passes.key_of(hosted.user, 1_790_000_000_000)
    prompt = str(messages.stable_id(delivery.PROMPT_KIND, cancelled))

    def resting(marked: UUID | None) -> Callable[[], None]:
        def reset() -> None:
            hosted.hub.clock.advance(1)
            hosted.rest()
            owner.execute(MARK, (marked, hosted.user))

        return reset

    def late() -> None:
        begin(hosted, "platform_prompt", platform_prompt_id=prompt)
        assert hosted.row().turn_pass == cancelled

    def person() -> None:
        begin(hosted, None)
        assert hosted.row().turn_pass is None

    outbox = "POST /v1/device/outbox: the turn of "
    cases = {
        outbox + "a cancelled pass": (late, None),
        outbox + "a person after a pass": (person, cancelled),
        outbox + "a person after a person": (person, None),
    }
    found = {}
    for name, (turn, marked) in cases.items():
        bench.routes[name], bench.resets[name] = turn, resting(marked)
        found[name] = traced.measure(bench, name)
    resting(cancelled)()
    return found


def lost(hosted: Hosted, owner: psycopg.Connection[Any], bench: Bench, traced: Traced) -> dict[str, list[float]]:
    """The hosted orchestrator's writes while another orchestrator holds the claim (module docstring)."""
    crew, tasks = hosted.crew, [hosted.crew.task()]
    owner.execute(MARK, (uuid7(), hosted.user))
    hosted.state("working")
    route, path = ("POST", "/v1/tasks/{task}/close"), {"task": tasks[0]}
    again = gate.check(crew.hub.app.state.hub, hosted.user, HOSTED, route, path, b"{}")  # nobody holds the claim
    assert again is not None
    crew.hub.clock.advance(1)
    assert crew.main.claim("take")[0] == 200

    def close() -> tuple[int, Any]:
        return crew.hosted.send("POST", f"/v1/tasks/{tasks[-1]}/close", {}, contract=False)

    def refused() -> None:
        assert refusal(close()) == (409, "claim_held", crew.main.holder)

    def closed() -> None:
        answer = close()
        assert answer[0] == 200, answer

    def judged() -> float:
        """The second check of the lost pass under the audit lock, without the wait for it."""
        with crew.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            started = time.perf_counter()
            with pytest.raises(HubError, match="conflict"):
                again(connection)
            return time.perf_counter() - started

    def fresh() -> None:
        crew.hub.clock.advance(1)
        tasks.append(crew.task())

    scene = crew.checkpoints.scene
    text: dict[str, Any] = {}

    def texted() -> None:
        answer = crew.hosted.send("POST", f"/v1/tasks/{hosted.task}/prompts", text, contract=False)
        assert answer[0] == 200, answer

    def sealed() -> None:
        crew.hub.clock.advance(1)
        text.update(event=scene.prompt(scene.writer, hosted.task), running_only=True)

    first, on = "check: a write of a pass whose claim is lost", "a write after both checks of the claim"
    telegram = "a Telegram text in the turn of a pass whose claim is lost"
    bench.routes |= {first: refused, telegram: texted, on: closed}
    bench.resets |= {first: lambda: crew.hub.clock.advance(1), telegram: sealed, on: fresh}
    found = {first: traced.measure(bench, first)}
    found["second check alone: a write of a pass whose claim is lost"] = [judged() for _ in range(110)][10:]
    found[telegram] = traced.measure(bench, telegram)
    crew.hub.clock.advance(1)
    hosted.rest()
    begin(hosted, None)  # a person's prompt
    return found | {on: traced.measure(bench, on)}


def _alone(crew: Crew, work: Callable[[psycopg.Connection[Any]], object]) -> float:
    """The seconds of `work` in a transaction that is rolled back, so every call starts from the same rows."""
    with crew.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        started = time.perf_counter()
        work(connection)
        return time.perf_counter() - started
