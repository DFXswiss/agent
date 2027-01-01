"""U-HUB-telemetry (timing, ADR-1191 sections 2 and 6): `POST /v1/telemetry/ui` answers each report within the maximum
at the hub beside a held lock of the day of before #1668, beside another report's open transaction, with `REPORTERS`
clients at once and with `CROWD` (more than the slots, as many as the hub's pool has connections), and
`GET /v1/platform/ui-health` answers within the maximum for its default 7 and its longest 90 days - on a
`hub.ui_health_slot` of `DAYS` days of every view in both kept versions in every one of its `SLOTS` slots, beside a
`hub.ui_health_daily` of the same days (the rows the hub keeps after three years, rule E-66: 1,095 days x 2 versions x
every view type, and the slots at their most), quieted before the timed calls (`tests/platform/hub/quiet.py`).

Each request is measured by the timer around the hub app's whole ASGI stack of the auto-fix timing test (`Timer`), from
the hand-over of the request to the app to the hand-over of the answer's last byte, and no statement of the hub may
pass the budget (`hub.statement`). The reports of the measured day add to the rows `test_routes.at_once` checks.

On develop e326b1f2 the reports at once took 169.3 to 215.4 ms in CI (run 50420114762, part 13/20; 16 of 80 over 100
ms): each report waited for the row locks of every report before it until that one's commit had flushed. A work VM
reproduces it when its database's disk delays each write by 5 ms (inventory entry V35)."""

from __future__ import annotations

import logging

import pytest

from agent_hub import __version__
from agent_hub.http import limits, timing
from agent_hub.telemetry.store import SLOTS
from agent_hub.telemetry.views import OTHER_VERSION, VIEWS
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.platform.conftest import Platform
from tests.platform.hub.quiet import quiet
from tests.platform.hub.telemetry.test_routes import (
    CROWD,
    EACH,
    REPORTERS,
    at_once,
    beside_an_open_report,
    beside_the_former_lock,
    every_slot_taken,
    inviter,
)

pytestmark = pytest.mark.timing
DAYS = 1095
"""Days of counters before the measured day: three years, all kept (rule E-66)."""
SEED = (
    "INSERT INTO hub.ui_health_daily (day, version, view, reports, blocks, blocked_ms, max_bucket)"
    " SELECT %s::date - d, v, w, 7, 3, 900, 2 FROM generate_series(1, %s) d,"
    " unnest(%s::text[]) v, unnest(%s::text[]) w"
)
SEED_SLOTS = (
    "INSERT INTO hub.ui_health_slot (day, version, view, slot, reports, blocks, blocked_ms, max_bucket)"
    " SELECT %s::date - d, v, w, s, 7, 3, 900, 2 FROM generate_series(1, %s) d,"
    " unnest(%s::text[]) v, unnest(%s::text[]) w, generate_series(0, %s - 1) s"
)
READS = 20
"""Timed reads of `GET /v1/platform/ui-health` per number of days."""


def _seed(hub: HubHarness, database: HubDatabase) -> int:
    """`DAYS` days before the hub's day of every view in the served version and in `OTHER_VERSION`, in every slot and
    in the rows of the previous hub code; the rows seeded."""
    values = (hub.clock().date(), DAYS, [__version__, OTHER_VERSION], list(VIEWS))
    with hub.pool.connection() as connection:
        seeded = connection.execute(SEED, values).rowcount
        seeded += connection.execute(SEED_SLOTS, (*values, SLOTS)).rowcount
    quiet(database, "hub.ui_health_daily", "hub.ui_health_slot")
    return seeded


@pytest.fixture
def seeded(hub: HubHarness, migrated_db: HubDatabase, unlimited: None) -> int:
    """The seed of `_seed` as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk inserts are the
    test's own SQL, reported with the test, not hub work."""
    with statement_budget.fixture_setup("seeded"):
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


SEEDED = DAYS * 2 * len(VIEWS) * (1 + SLOTS)


def test_a_report_beside_the_former_lock_of_its_day_within_the_maximum(
    hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert seeded == SEEDED
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    beside_the_former_lock(hub)  # the first report of the day: the insert of its row
    beside_the_former_lock(hub)  # the next one: the update
    _held(timer, caplog, "POST /v1/telemetry/ui beside the former lock of the day", 2)


def test_a_report_beside_another_reports_open_transaction_within_the_maximum(
    hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert seeded == SEEDED
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    beside_an_open_report(hub)  # the first report of the day in its slot: the insert of its row
    beside_an_open_report(hub)  # the next one: the update
    _held(timer, caplog, "POST /v1/telemetry/ui beside another report's open transaction", 2)


def test_the_operators_read_within_the_maximum(
    plat: Platform, hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`GET /v1/platform/ui-health` for its default and its longest span: every slot of every view of every day summed
    with the rows of the previous hub code (`store.rows`)."""
    assert seeded == SEEDED
    client = inviter(plat, hub)
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    for days in ("7", "90"):
        for _ in range(READS):
            response = client.get("/v1/platform/ui-health", params={"days": days})
            assert response.status_code == 200, response.text
            assert len(response.json()["rows"]) == (int(days) - 1) * 2 * len(VIEWS)  # today has no counters yet
        found = [round(value, 1) for value in figures(timer.seen[-READS:])]
        print("ms max/p99/median", f"GET /v1/platform/ui-health?days={days}", found)
    _held(timer, caplog, "GET /v1/platform/ui-health", 2 * READS)


def test_reports_of_a_day_at_once_within_the_maximum(
    hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert seeded == SEEDED
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    rows = at_once(hub)  # the first reports insert the day's rows, the others update them
    assert [row[2] for row in rows] == ["home", "monitoring", "task.chat"]
    _held(timer, caplog, "POST /v1/telemetry/ui at once", REPORTERS * EACH)


def test_more_reports_at_once_than_slots_within_the_maximum(
    hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`CROWD` clients at once, more than the slots and as many as the hub's pool has connections: the reports beyond
    the slots add to the slot of their process and wait for its holder, and every report holds the bound all the
    same."""
    assert seeded == SEEDED
    assert hub.pool.max_size == CROWD
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    rows = at_once(hub, CROWD)
    assert [row[2] for row in rows] == ["home", "monitoring", "task.chat"]
    _held(timer, caplog, f"POST /v1/telemetry/ui {CROWD} at once", CROWD * EACH)


def test_reports_at_once_with_every_slot_taken_within_the_maximum(
    hub: HubHarness, seeded: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`REPORTERS` clients at once while a session holds every slot's lock: each report adds to the slot of its
    backend's process ID and waits for that slot's other writers until their commits (the path beyond `SLOTS` reports
    at once), and every report holds the bound all the same."""
    assert seeded == SEEDED
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    timer = _timed(hub, monkeypatch)
    with every_slot_taken(hub):
        rows = at_once(hub)
    assert [row[2] for row in rows] == ["home", "monitoring", "task.chat"]
    _held(timer, caplog, "POST /v1/telemetry/ui at once with every slot taken", REPORTERS * EACH)
