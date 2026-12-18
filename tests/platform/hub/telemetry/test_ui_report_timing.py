"""U-HUB-telemetry (timing, ADR-1191 sections 2 and 6): `POST /v1/telemetry/ui` answers each report within 100 ms at the
hub beside a held lock of the day of before #1668 and with `REPORTERS` clients at once, on a `hub.ui_health_daily` of
`DAYS` days of every view in both kept versions (the rows the hub keeps after three years, rule E-66: 1,095 days x 2
versions x every view type), quieted before the timed calls (`tests/platform/hub/quiet.py`).

Each request is measured by the timer around the hub app's whole ASGI stack of the auto-fix timing test (`Timer`), from
the hand-over of the request to the app to the hand-over of the answer's last byte, and no statement of the hub may
pass the budget (`hub.statement`). The reports of the measured day add to the rows `test_routes.at_once` checks."""

from __future__ import annotations

import logging

import pytest

from agent_hub import __version__
from agent_hub.http import limits, timing
from agent_hub.telemetry.views import OTHER_VERSION, VIEWS
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.quiet import quiet
from tests.platform.hub.telemetry.test_routes import EACH, REPORTERS, at_once, beside_the_former_lock

pytestmark = pytest.mark.timing
DAYS = 1095
"""Days of counters before the measured day: three years, all kept (rule E-66)."""
SEED = (
    "INSERT INTO hub.ui_health_daily (day, version, view, reports, blocks, blocked_ms, max_bucket)"
    " SELECT %s::date - d, v, w, 7, 3, 900, 2 FROM generate_series(1, %s) d,"
    " unnest(%s::text[]) v, unnest(%s::text[]) w"
)


def _seed(hub: HubHarness, database: HubDatabase) -> int:
    """`DAYS` days before the hub's day of every view in the served version and in `OTHER_VERSION`; the rows seeded."""
    with hub.pool.connection() as connection:
        seeded = connection.execute(
            SEED, (hub.clock().date(), DAYS, [__version__, OTHER_VERSION], list(VIEWS))
        ).rowcount
    quiet(database, "hub.ui_health_daily")
    return seeded


@pytest.fixture
def seeded(hub: HubHarness, migrated_db: HubDatabase, unlimited: None) -> int:
    return _seed(hub, migrated_db)


@pytest.fixture
def unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """The anonymous rate limit lifted: the tests measure the route, not the limit of one source."""
    monkeypatch.setitem(limits.PER_MINUTE, "anonymous", 10_000_000)


def _timed(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> Timer:
    timer = Timer(hub.app.middleware_stack or hub.app.build_middleware_stack())
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    return timer


def _held(timer: Timer, caplog: pytest.LogCaptureFixture, name: str, count: int) -> None:
    assert len(timer.seen) == count
    print("ms max/p99/median", name, [round(value, 1) for value in figures(timer.seen)])
    assert [round(value * 1000, 1) for value in timer.seen if value >= BOUND_SECONDS] == []
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("hub.statement ")] == []


def test_a_report_beside_the_former_lock_of_its_day_within_100_ms(
    hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert seeded == DAYS * 2 * len(VIEWS)
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    beside_the_former_lock(hub)  # the first report of the day: the insert of its row
    beside_the_former_lock(hub)  # the next one: the update
    _held(timer, caplog, "POST /v1/telemetry/ui beside the former lock of the day", 2)


def test_reports_of_a_day_at_once_within_100_ms(
    hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert seeded == DAYS * 2 * len(VIEWS)
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    rows = at_once(hub)  # the first reports insert the day's rows, the others update them
    assert [row[2] for row in rows] == ["home", "monitoring", "task.chat"]
    _held(timer, caplog, "POST /v1/telemetry/ui at once", REPORTERS * EACH)
