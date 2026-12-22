"""E-87 / ADR-1191 for `GET /v1/platform/github-capacity/breakdown` over 24 hours with the top 25 (ADR-1914 addendum):
every single request holds the bound of 100 ms at a volume above production's.

The tables the route reads are seeded and quieted first at the volume of `github_capacity_volume`:
`hub.github_call_hour` (`BUDGETS` budgets with `LABELS` callers, endpoints and outcomes in each of `CALL_HOURS` hours),
`hub.github_task_hour` (`TASKS` tasks per budget and hour) and `hub.github_budget_hour` (the lanes, a year of hours of
`BUDGETS` identities). Then the route runs `RUNS` times for one of the seeded budgets, each request measured as
ADR-1191 section 2 says, at the hub: from the request handed to the application to the last byte of the answer
(`HubTime`). The first request's answer is checked against its contract; the client skips that check for the others,
which give the same answer (the check is the client's work, no part of the measure). The bound is asserted for every
single request, the suite's guard holds every statement to it; the figures are printed (`pytest -s`).

Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer.
"""

from __future__ import annotations

import gc
import time

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring import github_capacity_volume as volume
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin

BREAKDOWN = "/v1/platform/github-capacity/breakdown"


class HubTime:
    """ADR-1191 section 2 at the hub for `GET BREAKDOWN` (as `test_build_rules_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: list[float] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) != ("GET", BREAKDOWN):
            await self.app(scope, receive, send)
            return
        begun = time.perf_counter()

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds.append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


@pytest.mark.timing
def test_every_request_of_the_breakdown_holds_the_bound(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume.seed(watch, migrated_db, volume.HOUR_TABLE, volume.CALL_TABLE, volume.TASK_TABLE)
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    reader = admin(watch).browser
    params = {"identity": "installation:3", "hours": "24", "top": "25"}
    gc.collect()  # the garbage of the seeding, noise the route does not cause (as `autofix/test_autofix_timing.py`)
    for run in range(volume.RUNS):
        day = reader.get(BREAKDOWN, params=params, extensions={} if run == 0 else {"contract": False})
        assert day.status_code == 200, day.text
        assert len(day.json()["by_hour"]) == 24
    volume.figures(f"GET {BREAKDOWN}", hub_time.seconds)
    assert len(hub_time.seconds) == volume.RUNS
    over = volume.over(hub_time.seconds)
    assert not over, f"GET {BREAKDOWN}: {len(over)} requests over 100 ms: {over}"
