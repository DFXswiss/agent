"""E-87 / ADR-1191 for `POST /v1/device/github-budgets` at the contract's maximum (ADR-1914 section 2b): every single
request - the words, minutes and windows of the report and the report kept for the fold - holds the bound of 100 ms at
a volume above production's.

The table the route adds to and reads back, `hub.github_budget_count`, is seeded and quieted first at the volume of
`github_capacity_volume` (the minutes of `COUNT_BUDGETS` budgets over `COUNT_DAYS` days); the words, windows and kept
reports are the route's own. Then each of the two largest reports the route takes (`largest_reports`) is posted `RUNS`
times, each request measured as ADR-1191 section 2 says, at the hub: from the request handed to the application to the
last byte of the answer (`HubTime`). The fold is measured by `test_github_budgets_fold_timing.py`; here the kept
reports stay. The first request of each report and its answer are checked against their contracts; the client skips
those checks for the others (the check is the client's work, no part of the measure). The bound is asserted for every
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
from tests.platform.hub.monitoring.test_github_budgets import PATH


class HubTime:
    """ADR-1191 section 2 at the hub for `POST PATH` (as `test_build_rules_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: list[float] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) != ("POST", PATH):
            await self.app(scope, receive, send)
            return
        begun = time.perf_counter()

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds.append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


@pytest.mark.timing
def test_every_report_at_the_contract_maximum_holds_the_bound(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume.seed(watch, migrated_db, volume.MINUTE_TABLE)
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    device = watch.fleet.client(watch.shared)
    reports = volume.largest_reports(watch)
    gc.collect()  # the garbage of the seeding, noise the route does not cause (as `autofix/test_autofix_timing.py`)
    for run in range(volume.RUNS):
        for budgets in reports:
            sent = device.post(PATH, json={"budgets": budgets}, extensions={} if run == 0 else {"contract": False})
            assert sent.status_code == 200, sent.text
    kept = watch.desk.rows("SELECT count(*) FROM hub.github_budget_report WHERE folded_at IS NULL")
    assert kept == [(volume.RUNS * len(reports),)]  # every report kept for the fold
    volume.figures(f"POST {PATH}", hub_time.seconds)
    assert len(hub_time.seconds) == volume.RUNS * len(reports)
    over = volume.over(hub_time.seconds)
    assert not over, f"POST {PATH}: {len(over)} requests over 100 ms: {over}"
