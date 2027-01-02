"""Timing (ADR-1191): each call of a user's orchestrators, and the check of a lead before a write, answers within the
maximum in the hub's process on a real PostgreSQL.

Volume: 200,000 leads and 200,000 watched tasks of other users, and 5,000 ended leads, 600 live leads and 600 watched
tasks of the measured user: what a long use leaves, since the hub never deletes one (E-66). Beside them 200,000 links of
other pull requests, among which the check finds the task of a pull request.
Calls: every route with its largest answer, and three writes of a named orchestrator on a led target, refused by the
check (`POST /v1/tasks/{task}/prompts` by its task, `POST /v1/workgroups/{wg}/merge-requests` by its pull request,
`POST /v1/events` with the largest batch, the led task last).
The check alone, for each write it guards: called by the leading orchestrator itself, so every statement runs and
nothing is refused. This is what the check adds to a write that goes on; its bound covers each of its statements. The
second check of the same write is measured apart, in a transaction that holds the audit lock.
"""

from __future__ import annotations

import gc
import json
import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, Check
from agent_hub.boards.ranks import MOVE_MAX
from agent_hub.crypto.ids import uuid7
from agent_hub.events.routes import MAX_EVENTS
from agent_hub.http import limits
from agent_hub.http.routing import EVENT_BATCH_BYTES
from agent_hub.orchestration.gate import GUARDED, check
from agent_hub.orchestration.holder import Holder
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orchestration.support import PATH, Crew, refusal
from tests.platform.hub.orchestration.test_gate import NUMBER, Scene
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

ADDRESSES = (
    "/v1/me/orchestration",
    "/v1/me/orchestration/claim",
    "/v1/me/orchestration/leads",
    "/v1/me/orchestration/watched",
)
"""The measured routes, by which `scripts/measure_response_time.py` finds this test."""
VOLUME = f"""
INSERT INTO hub.orchestrator_lead (user_id, target, repo, number, holder_name, since, until, way)
SELECT {V7}, 'some/repo#' || n, 'some/repo', n, 'hosted', %(old)s, %(end)s, 'set' FROM generate_series(1, 200000) n;
INSERT INTO hub.orchestrator_lead (user_id, target, repo, number, holder_name, since, until, way, ended_at)
SELECT %(user)s, 'own/repo#' || n, 'own/repo', n, 'hosted', %(old)s, %(end)s, 'set',
  CASE WHEN n > 600 THEN %(old)s::timestamptz END FROM generate_series(1, 5600) n;
INSERT INTO hub.orchestrator_watch (user_id, task_id, since)
SELECT {V7}, {V7}, %(old)s FROM generate_series(1, 200000) n;
INSERT INTO hub.orchestrator_watch (user_id, task_id, since)
SELECT %(user)s, {V7}, %(old)s FROM generate_series(1, 600) n;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)
SELECT %(wg)s, 1, lpad(n::text, 42, '0') || 'A', %(task)s, %(session)s, %(old)s FROM generate_series(1, 200000) n;
INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)
SELECT %(wg)s, 1, lpad(n::text, 42, '0') || 'A', %(org)s, 'dfxswiss/agent', 100 + n, 'device', %(old)s
  FROM generate_series(1, 200000) n
"""
SEEDED = ("hub.orchestrator_lead", "hub.orchestrator_watch", "hub.pr_link", "hub.pr_link_pull")


def largest_events(task: str) -> dict[str, Any]:
    """The most events of one request at the largest body the route takes, the last one of `task`."""
    text = "A" * (EVENT_BATCH_BYTES // MAX_EVENTS - 200)
    tasks = [*(uuid7() for _ in range(MAX_EVENTS - 1)), task]
    return {"events": [{"event": {"header": {"kind": "task.meta", "task": item}, "body": text}} for item in tasks]}


def checked(crew: Crew, scene: Scene, route: tuple[str, str], calls: int = 100, warm: int = 10) -> list[list[float]]:
    """The seconds of the first and of the second check of each write by the orchestrator that leads its target (module
    docstring)."""
    holder, user = Holder(UUID(str(crew.release.agent)), "release-lead"), UUID(crew.user)
    context, body = crew.hub.app.state.hub, json.dumps(scene.bodies.get(route[1], {})).encode()
    first, second = [], []
    for number in range(warm + calls):
        if number == warm:
            gc.collect()
        started = time.perf_counter()
        again = check(context, user, holder, route, scene.values, body)
        first.append(time.perf_counter() - started)
        assert again is not None, route
        second.append(under_the_lock(crew, again))
    return [first[warm:], second[warm:]]


def under_the_lock(crew: Crew, again: Check) -> float:
    """The seconds of the second check of a write in a transaction that holds the audit lock, without the wait for
    it."""
    with crew.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        started = time.perf_counter()
        again(connection)
        return time.perf_counter() - started


@pytest.mark.timing
def test_the_orchestrators_calls_stay_below_the_maximum(
    crew: Crew, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    now, scene = crew.hub.clock(), Scene(crew)
    task, target = scene.task, {"repo": "DFXswiss/agent", "number": NUMBER}
    scene.bodies["/v1/events"] = largest_events(task)
    scene.bodies["/v1/tasks/rank"] = {"task_ids": [*(uuid7() for _ in range(MOVE_MAX - 1)), task]}
    values = {"user": crew.user, "old": now - timedelta(days=30), "end": now + timedelta(days=7)}
    values |= {name: scene.values[name] for name in ("wg", "org", "task", "session")}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)
    assert {
        path.removesuffix(part) for path, part in zip(ADDRESSES, ("", "/claim", "/leads", "/watched"), strict=True)
    } == {PATH}
    assert crew.release.lead("set", {"task_id": task}, until=crew.later(days=1))[0] == 200
    alone = {
        f"{name} alone: {' '.join(route)}": durations
        for route in GUARDED
        for name, durations in zip(("check", "second check"), checked(crew, scene, route), strict=True)
    }
    timer = Timer(crew.hub.app.middleware_stack)
    monkeypatch.setattr(crew.hub.app, "middleware_stack", timer)
    bench = Bench(crew.checkpoints, timer)

    def ok(answer: tuple[int, Any]) -> None:
        assert answer[0] == 200, answer

    def refused(answer: tuple[int, Any]) -> None:
        assert refusal(answer)[1] == "led_by_other", answer

    def passed(answer: tuple[int, Any]) -> None:
        assert answer[0] < 500, answer
        assert refusal(answer)[1] != "led_by_other", answer

    wg, limited = crew.checkpoints.scene.wg, crew.limited()
    events, query = scene.bodies["/v1/events"], f"?repo=dfxswiss/agent&number={NUMBER}"
    bench.routes = {
        f"GET {PATH}": lambda: ok(crew.main.send("GET", PATH)),
        f"GET {PATH} of a pull request": lambda: ok(crew.main.send("GET", PATH + query)),
        f"POST {PATH}/claim": lambda: ok(crew.main.claim("take")),
        f"POST {PATH}/leads": lambda: ok(crew.main.lead("set", target, until=crew.later(hours=2))),
        f"POST {PATH}/watched": lambda: ok(crew.main.watch("add", task)),
        "check: a prompt of a led task": lambda: refused(
            limited.send("POST", f"/v1/tasks/{task}/prompts", {}, contract=False)
        ),
        "check: a merge of a led task's pull request": lambda: refused(
            limited.send("POST", f"/v1/workgroups/{wg}/merge-requests", target, contract=False)
        ),
        "check: the largest batch of events": lambda: refused(
            limited.send("POST", "/v1/events", events, contract=False)
        ),
        # an agent with full access passes the lead (ADR-5431): the check reads its row, and the route refuses the body
        "check: a prompt of a led task by an agent with full access": lambda: passed(
            crew.away.send("POST", f"/v1/tasks/{task}/prompts", {}, contract=False)
        ),
    }
    bench.resets = {name: lambda: crew.hub.clock.advance(1) for name in bench.routes}
    bench.resets[f"POST {PATH}/watched"] = lambda: crew.main.watch("remove", task)
    measured = {name: bench.measure(name, calls=100, warm=10) for name in bench.routes} | alone
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    listed = crew.main.read()
    assert (len(listed["leads"]), listed["leads_cut"], listed["watched_cut"]) == (500, True, True)
    over = {name: max(durations) for name, durations in measured.items() if max(durations) >= BOUND_SECONDS}
    assert not over, over
