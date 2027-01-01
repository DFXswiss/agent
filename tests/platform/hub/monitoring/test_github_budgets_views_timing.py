"""E-87 / ADR-1191 for `POST /v1/device/github-budgets`, before and after its views were read set-based
(`test_github_budgets_views.py`): the time and the statements of every single request at volume, measured at the hub.

`hub.github_budget_count` is seeded and quieted at the volume of `github_capacity_volume` (the minutes of
`COUNT_BUDGETS` budgets over `COUNT_DAYS` days, more than production holds). Two reports are posted `RUNS` times each,
as the route is now and as it was (`test_github_budgets_views.as_it_was`): `PRODUCTION` budgets (about the dozen
production reports, with two apps and one owner with an active hook) and the contract's `routes.MAX_BUDGETS`; every
budget names a session of its window, so every view reads its window's sessions. Each request is measured as ADR-1191
section 2 says (`HubTime`); its statements are those of the hub's timer line. The bound is asserted for every single
request of the route as it is now; the figures of both are printed (`pytest -s`). Then the operator's view
`GET /v1/platform/github-budgets`, which reads the same `store.views` over every budget the reports stored, is read
`RUNS` times at the same volume, each request measured by the hub's timer line, and held to the bound as well.

Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer.
"""

from __future__ import annotations

import gc
import logging
import re
import statistics
from typing import Any

import pytest

from agent_hub.github_budgets import routes
from agent_hub.http import maximum
from agent_hub.http.timing import LOGGER
from agent_hub.webhooks.deliveries import EVENTS
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring import github_capacity_volume as volume
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import PATH, SESSION_A, item
from tests.platform.hub.monitoring.test_github_budgets_report_timing import HubTime
from tests.platform.hub.monitoring.test_github_budgets_views import as_it_was
from tests.platform.hub.monitoring.test_github_webhooks import create

PRODUCTION = 6
HUB_LINE = re.compile(r"hub\.request method=POST route=/v1/device/github-budgets .* statements=(\d+) ")


def _body(watch: Watch, count: int) -> dict[str, Any]:
    """`count` budgets, the first ones those of the seeded minutes, with two apps and one hooked owner."""
    budgets = [item(watch, 4000, identity=f"installation:{n}", sessions=[SESSION_A]) for n in range(1, count + 1)]
    apps = [{"slug": "dfx-agent", "events": ["push"]}, {"slug": "full", "events": sorted(EVENTS)}]
    return {"budgets": budgets, "apps": apps, "owners": [{"owner": "dfx-org", "open": 3}]}


def _case(
    name: str, watch: Watch, hub_time: HubTime, caplog: pytest.LogCaptureFixture, body: dict[str, Any]
) -> list[float]:
    device = watch.fleet.client(watch.shared)
    hub_time.seconds.clear()
    caplog.clear()
    gc.collect()
    for run in range(volume.RUNS):
        sent = device.post(PATH, json=body, extensions={} if run == 0 else {"contract": False})
        assert sent.status_code == 200, sent.text
    statements = [int(match.group(1)) for line in caplog.messages if (match := HUB_LINE.search(line))]
    seconds = list(hub_time.seconds)
    assert len(seconds) == len(statements) == volume.RUNS
    ordered = sorted(seconds)
    print(
        f"POST {PATH} {name}: budgets={len(body['budgets'])} minutes={volume.COUNT_BUDGETS * volume.COUNT_DAYS * 1440}"
        f" runs={len(ordered)} statements={max(statements)} p50_ms={statistics.median(ordered) * 1000:.2f}"
        f" max_ms={ordered[-1] * 1000:.2f} over_maximum={len(volume.over(seconds))}"
    )
    return seconds


@pytest.mark.timing
def test_every_report_holds_the_bound_with_its_views_read_set_based(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    create(admin(watch), "DFX-Org", watch)
    volume.seed(watch, migrated_db, volume.MINUTE_TABLE)
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    over: list[str] = []
    for count in (PRODUCTION, routes.MAX_BUDGETS):
        body = _body(watch, count)
        with as_it_was(monkeypatch):
            _case("before", watch, hub_time, caplog, body)
        over += [f"budgets={count} {found}" for found in volume.over(_case("now", watch, hub_time, caplog, body))]
    assert not over, f"POST {PATH}: requests over the maximum: {over}"
    # the operator's view reads the same `store.views` over every budget the reports above stored, at the same volume
    viewed = _view(watch, caplog)
    over_view = [ms for ms, _statements in viewed if ms >= maximum.of_ms(f"GET {VIEW}")]
    assert not over_view, f"GET {VIEW}: requests over the maximum: {viewed}"


VIEW = "/v1/platform/github-budgets"
VIEW_LINE = re.compile(rf"hub\.request method=GET route={VIEW} .* ms=([\d.]+) .* statements=(\d+) ")
"""The hub's timer line of the operator's view (`agent_hub.http.timing`): its time at the hub and its statements."""


def _view(watch: Watch, caplog: pytest.LogCaptureFixture) -> list[tuple[float, int]]:
    """`volume.RUNS` reads of `GET VIEW` by an operator after the reports of the test, each measured at the hub (its
    timer line, ADR-1191 section 2): the time and the statements of every single request."""
    operator = admin(watch)
    caplog.clear()
    gc.collect()
    for _ in range(volume.RUNS):
        answer = operator.browser.get(VIEW)
        assert answer.status_code == 200, answer.text
        assert answer.json()["budgets"]
    matches = [VIEW_LINE.search(line) for line in caplog.messages]
    found = [(float(match.group(1)), int(match.group(2))) for match in matches if match]
    assert len(found) == volume.RUNS
    ordered = sorted(ms for ms, _statements in found)
    print(
        f"GET {VIEW}: minutes={volume.COUNT_BUDGETS * volume.COUNT_DAYS * 1440} runs={len(ordered)}"
        f" statements={max(statements for _ms, statements in found)} p50_ms={statistics.median(ordered):.2f}"
        f" max_ms={ordered[-1]:.2f}"
    )
    return found
