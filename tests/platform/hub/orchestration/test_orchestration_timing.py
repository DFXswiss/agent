"""Timing (ADR-1191): each call of a user's orchestrators, and the check of a lead before a write, answers within 100 ms
in the hub's process on a real PostgreSQL.

Volume: 200,000 leads and 200,000 watched tasks of other users, and 5,000 ended leads, 600 live leads and 600 watched
tasks of the measured user: what a long use leaves, since the hub never deletes one (E-66).
Calls: every route with its largest answer, and two writes of a named orchestrator on a led target, refused by the check
(`POST /v1/tasks/{task}/prompts` by its task, `POST /v1/workgroups/{wg}/merge-requests` by its pull request).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.merging.support import pull
from tests.platform.hub.orchestration.support import PATH, Crew, refusal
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
ANALYZE hub.orchestrator_lead, hub.orchestrator_watch
"""


@pytest.mark.timing
def test_the_orchestrators_calls_stay_below_100_ms(
    crew: Crew, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    now = crew.hub.clock()
    values = {"user": crew.user, "old": now - timedelta(days=30), "end": now + timedelta(days=7)}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, "hub.orchestrator_lead", "hub.orchestrator_watch")
    assert {
        path.removesuffix(part) for path, part in zip(ADDRESSES, ("", "/claim", "/leads", "/watched"), strict=True)
    } == {PATH}
    task, target = pull(crew.checkpoints, 7), {"repo": "DFXswiss/agent", "number": 7}
    assert crew.release.lead("set", {"task_id": task}, until=crew.later(days=1))[0] == 200
    timer = Timer(crew.hub.app.middleware_stack)
    monkeypatch.setattr(crew.hub.app, "middleware_stack", timer)
    bench = Bench(crew.checkpoints, timer)

    def ok(answer: tuple[int, Any]) -> None:
        assert answer[0] == 200, answer

    def refused(answer: tuple[int, Any]) -> None:
        assert refusal(answer)[1] == "led_by_other", answer

    wg = crew.checkpoints.scene.wg
    bench.routes = {
        f"GET {PATH}": lambda: ok(crew.main.send("GET", PATH)),
        f"GET {PATH} of a pull request": lambda: ok(crew.main.send("GET", f"{PATH}?repo=dfxswiss/agent&number=7")),
        f"POST {PATH}/claim": lambda: ok(crew.main.claim("take")),
        f"POST {PATH}/leads": lambda: ok(crew.main.lead("set", target, until=crew.later(hours=2))),
        f"POST {PATH}/watched": lambda: ok(crew.main.watch("add", task)),
        "check: a prompt of a led task": lambda: refused(
            crew.main.send("POST", f"/v1/tasks/{task}/prompts", {}, contract=False)
        ),
        "check: a merge of a led task's pull request": lambda: refused(
            crew.away.send("POST", f"/v1/workgroups/{wg}/merge-requests", target, contract=False)
        ),
    }
    bench.resets = {name: lambda: crew.hub.clock.advance(1) for name in bench.routes}
    bench.resets[f"POST {PATH}/watched"] = lambda: crew.main.watch("remove", task)
    measured = {name: bench.measure(name, calls=100, warm=10) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    listed = crew.main.read()
    assert (len(listed["leads"]), listed["leads_cut"], listed["watched_cut"]) == (500, True, True)
    over = {name: max(durations) for name, durations in measured.items() if max(durations) >= BOUND_SECONDS}
    assert not over, over
