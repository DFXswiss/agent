"""E-87 / ADR-1191 for `GET /v1/platform/github-capacity?hours=168` (ADR-1914): every single request holds the bound of
100 ms at a volume above production's.

The table the route reads, `hub.github_budget_hour`, is seeded and quieted first at the volume of
`github_capacity_volume` (`BUDGETS` identities with a year of hours each). The plan of the capacity statement must use
the index on `hour`, never the year of every budget. Then the route runs `RUNS` times, each request measured as
ADR-1191 section 2 says, at the hub: from the request handed to the application to the last byte of the answer
(`HubTime`). The first request's answer is checked against its contract; the client skips that check for the others,
which give the same answer (the check is the client's work, no part of the measure). The bound is asserted for every
single request, the suite's guard holds every statement to it; the figures and the plan are printed (`pytest -s`).

That test is marked `timing` like the other volume tests of the hub: it runs without the coverage tracer, in a measuring
run (ADR-3753). In every test run `test_the_capacity_view_answers_a_week_through_the_index_on_the_hour` asserts the plan
and the answer, on `PLAN_HOURS` hours of each budget.
"""

from __future__ import annotations

import gc
import time
from datetime import timedelta

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.github_budgets import capacity
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring import github_capacity_volume as volume
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin

CAPACITY = "/v1/platform/github-capacity"
PLAN_HOURS = 24 * 90
"""The hours per budget in every test run: from a month on PostgreSQL reads the week through the index, a table of two
weeks it reads whole."""


class HubTime:
    """ADR-1191 section 2 at the hub for `GET CAPACITY` (as `test_build_rules_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: list[float] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) != ("GET", CAPACITY):
            await self.app(scope, receive, send)
            return
        begun = time.perf_counter()

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds.append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


def _plan(watch: Watch) -> str:
    end = watch.now().replace(minute=0, second=0, microsecond=0)
    with watch.hub.pool.connection() as connection:
        rows = connection.execute(
            "EXPLAIN (ANALYZE, BUFFERS) " + capacity.ROWS, (end - timedelta(hours=capacity.MAX_HOURS - 1), end)
        ).fetchall()
    text = "\n".join(str(row[0]) for row in rows)
    print(f"plan:\n{text}")
    return text


def test_the_capacity_view_answers_a_week_through_the_index_on_the_hour(watch: Watch, migrated_db: HubDatabase) -> None:
    end = watch.now().replace(minute=0, second=0, microsecond=0)
    with migrated_db.admin() as connection:
        connection.execute(volume.SEED_HOURS, {"end": end, "budgets": volume.BUDGETS, "hours": PLAN_HOURS})
        connection.execute(f"ANALYZE {volume.HOUR_TABLE}")
    plan = _plan(watch)
    assert "github_budget_hour_hour" in plan
    assert "Index Cond: ((hour >= " in plan, plan  # the week alone, not a walk through the whole index
    answer = admin(watch).browser.get(CAPACITY, params={"hours": "168"})
    assert answer.status_code == 200, answer.text
    assert [len(budget["hours"]) for budget in answer.json()["budgets"]] == [168] * volume.BUDGETS


@pytest.mark.timing
def test_every_request_of_the_capacity_view_holds_the_bound(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume.seed(watch, migrated_db, volume.HOUR_TABLE)
    assert "github_budget_hour_hour" in _plan(watch)  # the index on `hour`, never the year of every budget
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    reader = admin(watch).browser
    gc.collect()  # the garbage of the seeding, noise the route does not cause (as `autofix/test_autofix_timing.py`)
    for run in range(volume.RUNS):
        answer = reader.get(CAPACITY, params={"hours": "168"}, extensions={} if run == 0 else {"contract": False})
        assert answer.status_code == 200, answer.text
        assert len(answer.json()["budgets"]) >= volume.BUDGETS
    volume.figures(f"GET {CAPACITY}", hub_time.seconds)
    assert len(hub_time.seconds) == volume.RUNS
    over = volume.over(hub_time.seconds)
    assert not over, f"GET {CAPACITY}: {len(over)} requests over 100 ms: {over}"
