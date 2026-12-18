"""U-HUB-telemetry: the anonymous UI health report `POST /v1/telemetry/ui` and its read by platform operators
`GET /v1/platform/ui-health` (ADR-086 section 5, 03-api.md section 4.11, 08-monitoring.md section 6.1): daily counters
per version and view type only, clamped values, unknown view types and versions the hub does not serve as `other`,
one upsert per report and no lock of the day (ADR-1191), every day kept (rule E-66) and 90 days read, closed bodies,
the anonymous rate limit and the right `platform:inviter`."""

from __future__ import annotations

import json
import logging
import threading
from datetime import timedelta
from typing import Any

import pytest

from agent_hub import __version__
from agent_hub.http import limits, timing
from agent_hub.http.limits import ANONYMOUS_PER_MINUTE
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.telemetry import store
from agent_hub.telemetry.views import LIMITS
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.platform.conftest import Platform

Json = dict[str, Any]


def report(version: str = "0.1.0", /, **views: tuple[int, int, int]) -> Json:
    return {
        "version": version,
        "views": {name: {"count": c, "blocked_ms": b, "max_bucket": m} for name, (c, b, m) in views.items()},
    }


def send(hub: HubHarness, body: Any, *, check: bool = True) -> Any:
    return hub.anon.post("/v1/telemetry/ui", json=body, extensions={"contract": check})


def stored(hub: HubHarness) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(
            connection.execute(
                "SELECT day::text, version, view, reports, blocks, blocked_ms, max_bucket FROM hub.ui_health_daily"
                " ORDER BY day, version, view"
            ).fetchall()
        )


def inviter(plat: Platform, hub: HubHarness) -> SignedClient:
    client = hub.browser()
    assert client.key is not None
    plat.append("role_grant", subject=str(client.key.principal.principal_id), role="inviter")
    return client


def test_reports_add_up_per_day_version_and_view(hub: HubHarness) -> None:
    response = send(hub, report(**{"task.chat": (3, 1450, 2), "monitoring": (1, 230, 0)}))
    assert (response.status_code, response.json()) == (200, {})
    assert send(hub, report(**{"task.chat": (2, 600, 1)})).status_code == 200
    hub.clock.advance(86400)
    assert send(hub, report(**{"task.chat": (1, 40000, 6)})).status_code == 200
    assert stored(hub) == [
        ("2026-11-21", "0.1.0", "monitoring", 1, 1, 230, 0),
        ("2026-11-21", "0.1.0", "task.chat", 2, 5, 2050, 2),
        ("2026-11-22", "0.1.0", "task.chat", 1, 1, 40000, 6),
    ]


def test_unknown_views_count_as_other_and_values_are_clamped(hub: HubHarness) -> None:
    huge = 2**53 - 1
    body = report(**{"task.newtab": (2, 700, 1), "brand-new": (1, 300, 9), "other": (1, 200, 0), "home": (huge,) * 3})
    assert send(hub, body).status_code == 200
    assert stored(hub) == [
        ("2026-11-21", "0.1.0", "home", 1, LIMITS["count"], LIMITS["blocked_ms"], LIMITS["max_bucket"]),
        ("2026-11-21", "0.1.0", "other", 1, 4, 1200, LIMITS["max_bucket"]),
    ]
    assert send(hub, {"version": "0.1.0", "views": {}}).status_code == 200
    assert len(stored(hub)) == 2


def test_only_the_served_version_is_kept_by_name(hub: HubHarness) -> None:
    """Review (KOR-35): a version the hub does not serve - an older tab, an invented one - counts as `other`, so
    anonymous reports cannot fill a day with versions."""
    assert frozenset({__version__}) == store.SERVED
    for version in (__version__, "0.0.9", "9.9.9", "other", __version__):
        assert send(hub, report(version, home=(1, 300, 1))).status_code == 200
    assert [(row[1], row[3]) for row in stored(hub)] == [(__version__, 2), ("other", 3)]


FORMER_DAY_LOCK = 0x75695F68
"""The first key of the advisory lock of a day the hub took before #1668 (`ui_h`, second key the day's ordinal): every
report of a day waited there for the one before it, 502.8 ms behind a held lock in #1656."""
HELD_S = 5
"""How long `test_a_report_waits_for_no_lock_of_its_day` holds the former lock of the day while the report runs."""
REPORTERS, EACH = 8, 10
"""Clients that report at once, and reports per client (`test_reports_of_a_day_at_once_lose_nothing_within_100_ms`)."""


@pytest.fixture
def timer(hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> Timer:
    """The hub's whole ASGI stack timed per request (ADR-1191 section 2), the anonymous rate limit lifted: these tests
    measure the route, not the limit of one source."""
    monkeypatch.setitem(limits.PER_MINUTE, "anonymous", 10_000_000)
    found = Timer(hub.app.middleware_stack or hub.app.build_middleware_stack())
    monkeypatch.setattr(hub.app, "middleware_stack", found)
    return found


def slow_statements(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The hub's lines of statements over the budget (`agent_hub.http.timing`, `hub.statement`)."""
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith("hub.statement ")]


def test_a_report_waits_for_no_lock_of_its_day(hub: HubHarness, timer: Timer, caplog: pytest.LogCaptureFixture) -> None:
    """ADR-1191: a session that holds the former lock of the day (`FORMER_DAY_LOCK`) - before #1668 every report of
    the day waited for it, 502.8 ms in #1656 - holds no report back: the report answers below 100 ms at the hub and is
    counted while the lock is still held. A report that waited for the lock fails after `HELD_S` instead of hanging."""
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    day = hub.clock().date()
    statuses: list[int] = []
    sent = threading.Thread(target=lambda: statuses.append(send(hub, report(home=(1, 300, 1))).status_code))
    with hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s, %s)", (FORMER_DAY_LOCK, day.toordinal()))
        try:
            sent.start()
            sent.join(HELD_S)
            assert not sent.is_alive(), "the report waits for the lock of its day"
            assert [row[3] for row in stored(hub)] == [1]
        finally:
            holder.execute("SELECT pg_advisory_unlock(%s, %s)", (FORMER_DAY_LOCK, day.toordinal()))
            sent.join(10)
    assert statuses == [200]
    assert len(timer.seen) == 1
    print("ms POST /v1/telemetry/ui beside the former lock of the day", round(timer.seen[0] * 1000, 1))
    assert timer.seen[0] < BOUND_SECONDS, round(timer.seen[0] * 1000, 1)
    assert slow_statements(caplog) == []


def test_reports_of_a_day_at_once_lose_nothing_within_100_ms(
    hub: HubHarness, timer: Timer, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-1191: `REPORTERS` clients report the same views of one day at once, half of them naming the views in the
    reverse order: every request answers below 100 ms at the hub, no statement passes the budget, no report fails
    (no deadlock: the upsert takes the rows in the sorted order of the views) and every count is added."""
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)
    views = {"home": (1, 300, 1), "task.chat": (2, 500, 2), "monitoring": (1, 250, 0)}
    backwards = dict(reversed(views.items()))
    statuses: list[int] = []
    start = threading.Barrier(REPORTERS)

    def reporter(index: int) -> None:
        body = report(**(views if index % 2 else backwards))
        start.wait()
        statuses.extend(send(hub, body).status_code for _ in range(EACH))

    threads = [threading.Thread(target=reporter, args=(index,)) for index in range(REPORTERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    total = REPORTERS * EACH
    assert statuses == [200] * total
    assert [(row[2], row[3], row[4], row[5]) for row in stored(hub)] == [
        ("home", total, total, 300 * total),
        ("monitoring", total, total, 250 * total),
        ("task.chat", total, 2 * total, 500 * total),
    ]
    assert len(timer.seen) == total
    print("ms max/p99/median POST /v1/telemetry/ui at once", [round(value, 1) for value in figures(timer.seen)])
    assert [round(value * 1000, 1) for value in timer.seen if value >= BOUND_SECONDS] == []
    assert slow_statements(caplog) == []


def test_counters_older_than_90_days_are_kept(hub: HubHarness) -> None:
    """Rule E-66: no job purges the counters any more, and a delete of the previous hub code changes nothing (the
    trigger `ui_health_daily_kept`); the read stays bounded to its 90 days."""
    assert not any(job.name.startswith("telemetry.") for job in concat_sequences(JOBS))
    assert send(hub, report(home=(1, 300, 1))).status_code == 200
    first = hub.clock().date()
    hub.clock.advance(86400 * 120)
    assert send(hub, report(home=(1, 300, 1))).status_code == 200
    with hub.pool.connection() as connection:
        deleted = connection.execute(
            "DELETE FROM hub.ui_health_daily WHERE day <= %s", (hub.clock().date() - timedelta(days=90),)
        )
        assert deleted.rowcount == 0
        assert store.rows(connection, hub.clock().date(), 90)["rows"][0]["day"] == hub.clock().date().isoformat()
        assert len(store.rows(connection, hub.clock().date(), 90)["rows"]) == 1
    assert [row[0] for row in stored(hub)] == [first.isoformat(), hub.clock().date().isoformat()]


@pytest.mark.parametrize(
    "body",
    [
        {"version": "0.1.0"},
        {"views": {}},
        {"version": "0.1.0", "views": {}, "user": "x"},
        {"version": "-1 beta", "views": {}},
        {"version": "0.1.0", "views": {"Home": {"count": 1, "blocked_ms": 300, "max_bucket": 0}}},
        {"version": "0.1.0", "views": {"task.chat.x": {"count": 1, "blocked_ms": 300, "max_bucket": 0}}},
        {"version": "0.1.0", "views": {"a" * 65: {"count": 1, "blocked_ms": 300, "max_bucket": 0}}},
        {"version": "0.1.0", "views": {"home": {"count": -1, "blocked_ms": 300, "max_bucket": 0}}},
        {"version": "0.1.0", "views": {"home": {"count": True, "blocked_ms": 300, "max_bucket": 0}}},
        {"version": "0.1.0", "views": {"home": {"count": 1, "blocked_ms": 2.5, "max_bucket": 0}}},
        {"version": "0.1.0", "views": {"home": {"count": 1, "blocked_ms": 300}}},
        {"version": "0.1.0", "views": {"home": {"count": 1, "blocked_ms": 300, "max_bucket": 0, "task": "x"}}},
        {"version": "0.1.0", "views": {"home": {"count": 2**53, "blocked_ms": 300, "max_bucket": 0}}},
        {
            "version": "0.1.0",
            "views": {
                f"v-{chr(97 + n // 26)}{chr(97 + n % 26)}": {"count": 1, "blocked_ms": 300, "max_bucket": 0}
                for n in range(65)
            },
        },
        [],
    ],
)
def test_malformed_reports_are_refused(hub: HubHarness, body: Any) -> None:
    response = send(hub, body, check=False)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert stored(hub) == []


def test_a_report_may_hold_64_views_within_8_kib(hub: HubHarness) -> None:
    views = {f"v-{chr(97 + n // 26)}{chr(97 + n % 26)}": (1, 300, 0) for n in range(64)}
    assert send(hub, report(**views)).status_code == 200
    assert stored(hub) == [("2026-11-21", "0.1.0", "other", 1, 64, 19200, 0)]
    oversized = json.dumps({**report(), "padding": "x" * LIMITS["body_bytes"]})
    response = hub.anon.post(
        "/v1/telemetry/ui",
        content=oversized,
        headers={"Content-Type": "application/json"},
        extensions={"contract": False},
    )
    assert (response.status_code, response.json()["error"]) == (413, "size_exceeded")


def test_the_anonymous_rate_limit_applies(hub: HubHarness) -> None:
    for _ in range(ANONYMOUS_PER_MINUTE):
        assert send(hub, report(home=(1, 300, 0))).status_code == 200
    response = send(hub, report(home=(1, 300, 0)))
    assert (response.status_code, response.json()["error"]) == (429, "rate_limited")
    assert stored(hub)[0][3] == ANONYMOUS_PER_MINUTE


def test_operators_read_the_last_days(plat: Platform, hub: HubHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    client = inviter(plat, hub)
    assert client.get("/v1/platform/ui-health").json() == {"from": "2026-11-15", "rows": []}
    hub.clock.advance(-86400 * 8)
    send(hub, report(home=(1, 300, 0)))
    hub.clock.advance(86400 * 7)
    send(hub, report(home=(2, 500, 1)))
    hub.clock.advance(86400)
    send(hub, report("0.0.8", **{"task.chat": (1, 300, 0)}))
    send(hub, report(**{"task.chat": (1, 300, 0)}))
    rows = client.get("/v1/platform/ui-health").json()
    assert rows == {
        "from": "2026-11-15",
        "rows": [
            {
                "day": "2026-11-21",
                "version": "0.1.0",
                "view": "task.chat",
                "reports": 1,
                "count": 1,
                "blocked_ms": 300,
                "max_bucket": 0,
            },
            {
                "day": "2026-11-21",
                "version": "other",
                "view": "task.chat",
                "reports": 1,
                "count": 1,
                "blocked_ms": 300,
                "max_bucket": 0,
            },
            {
                "day": "2026-11-20",
                "version": "0.1.0",
                "view": "home",
                "reports": 1,
                "count": 2,
                "blocked_ms": 500,
                "max_bucket": 1,
            },
        ],
    }
    assert len(client.get("/v1/platform/ui-health", params={"days": "9"}).json()["rows"]) == 4
    assert len(client.get("/v1/platform/ui-health", params={"days": "1"}).json()["rows"]) == 2
    monkeypatch.setattr(store, "ROWS_MAX", 1)
    capped = client.get("/v1/platform/ui-health").json()
    assert (len(capped["rows"]), capped["truncated"]) == (1, True)
    hub.flush_read_log()
    # one row per distinct query (no parameter, days=9, days=1); the repeats are counted (ADR-063 section 3)
    assert plat.query("SELECT count(*) FROM hub.audit WHERE action = 'read.platform.ui_health'") == [(3,)]


def test_only_platform_operators_read(plat: Platform, hub: HubHarness) -> None:
    plat.init()
    response = hub.browser().get("/v1/platform/ui-health")
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    assert hub.anon.get("/v1/platform/ui-health").status_code == 401
    client = inviter(plat, hub)
    for days in ("0", "91", "x"):
        response = client.get("/v1/platform/ui-health", params={"days": days}, extensions={"contract": False})
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), days


def test_the_report_holds_no_identity() -> None:
    """The table and the request carry no field that could name a person, org, device, address or object."""
    schema = json.loads((CONTRACTS / "api" / "telemetry-ui.request.json").read_text(encoding="utf-8"))
    assert set(schema["properties"]) == {"version", "views"}
    assert set(schema["$defs"]["view_counts"]["properties"]) == {"count", "blocked_ms", "max_bucket"}


def test_days_reach_back_from_today(hub: HubHarness) -> None:
    today = hub.clock().date()
    with hub.pool.connection() as connection:
        assert store.rows(connection, today, 3)["from"] == (today - timedelta(days=2)).isoformat()
