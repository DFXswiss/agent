"""U-HUB-telemetry: the anonymous UI health report `POST /v1/telemetry/ui` and its read by platform operators
`GET /v1/platform/ui-health` (ADR-086 section 5, 03-api.md section 4.11, 08-monitoring.md section 6.1): daily counters
per version and view type only, clamped values, unknown view types and versions the hub does not serve as `other`,
one upsert per report and no lock of the day (ADR-1191), every day kept (rule E-66) and 90 days read, closed bodies,
the anonymous rate limit and the right `platform:inviter`."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest

from agent_hub import __version__
from agent_hub.http import limits
from agent_hub.http.limits import ANONYMOUS_PER_MINUTE
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.telemetry import store
from agent_hub.telemetry.views import LIMITS
from tests.platform.contracts.harness import CONTRACTS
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


def counters(hub: HubHarness, where: str = "true", *params: Any) -> list[tuple[Any, ...]]:
    """The counters of each day, version and view of the days `where` selects, the slots summed with the rows of the
    previous hub code (`store.COUNTERS`), as `(day, version, view, reports, blocks, blocked_ms, max_bucket)`."""
    with hub.pool.connection() as connection:
        found = connection.execute(
            store.COUNTERS.format(where=where) + " ORDER BY day, version, view", params * 2
        ).fetchall()
    return [(row[0].isoformat(), row[1], row[2], *(int(value) for value in row[3:])) for row in found]


def stored(hub: HubHarness) -> list[tuple[Any, ...]]:
    return counters(hub)


def slots(hub: HubHarness) -> list[tuple[str, int, int]]:
    """The rows of `hub.ui_health_slot` as `(view, slot, reports)`."""
    with hub.pool.connection() as connection:
        found = connection.execute("SELECT view, slot, reports FROM hub.ui_health_slot ORDER BY view, slot").fetchall()
    return [(str(row[0]), int(row[1]), int(row[2])) for row in found]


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
"""Clients that report at once, and reports per client (`test_reports_of_a_day_at_once_lose_nothing`)."""
CROWD = 10
"""More clients at once than slots, as many as the hub's pool of this suite has connections (`conftest.HUB_POOL`):
the reports beyond the 8 slots add to the slot of their backend's process ID and wait there
(`test_more_reports_at_once_than_slots_lose_nothing`)."""


@pytest.fixture
def unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """The anonymous rate limit lifted: these tests send more reports than one source may in a minute."""
    monkeypatch.setitem(limits.PER_MINUTE, "anonymous", 10_000_000)


def stored_today(hub: HubHarness) -> list[tuple[Any, ...]]:
    """The rows of the hub's day only, in the form of `stored`: a test at a volume of many days reads no other day."""
    return counters(hub, "day = %s", hub.clock().date())


def homes(hub: HubHarness) -> int:
    """The reports of the view `home` counted on the hub's day."""
    return sum(row[3] for row in stored_today(hub) if row[2] == "home")


def beside_the_former_lock(hub: HubHarness) -> None:
    """A report while a session holds the former lock of the day (`FORMER_DAY_LOCK`): it is answered and counted while
    the lock is still held; one that waited for the lock fails after `HELD_S` instead of hanging."""
    day = hub.clock().date()
    before = homes(hub)
    statuses: list[int] = []
    sent = threading.Thread(target=lambda: statuses.append(send(hub, report(home=(1, 300, 1))).status_code))
    with hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s, %s)", (FORMER_DAY_LOCK, day.toordinal()))
        try:
            sent.start()
            sent.join(HELD_S)
            assert not sent.is_alive(), "the report waits for the lock of its day"
            assert homes(hub) == before + 1
        finally:
            holder.execute("SELECT pg_advisory_unlock(%s, %s)", (FORMER_DAY_LOCK, day.toordinal()))
            sent.join(10)
    assert statuses == [200]


def at_once(hub: HubHarness, reporters: int = REPORTERS) -> list[tuple[Any, ...]]:
    """`reporters` clients report the same views of one day at once, half of them naming the views in the reverse
    order: no report fails (no deadlock: the upsert takes the rows in the sorted order of the views) and every count
    is added; the rows of that day."""
    before = {row[2]: row for row in stored_today(hub)}
    views = {"home": (1, 300, 1), "task.chat": (2, 500, 2), "monitoring": (1, 250, 0)}
    backwards = dict(reversed(views.items()))
    statuses: list[int] = []
    start = threading.Barrier(reporters)

    def reporter(index: int) -> None:
        body = report(**(views if index % 2 else backwards))
        start.wait()
        statuses.extend(send(hub, body).status_code for _ in range(EACH))

    threads = [threading.Thread(target=reporter, args=(index,)) for index in range(reporters)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    total = reporters * EACH
    assert statuses == [200] * total
    after = {row[2]: row for row in stored_today(hub)}

    def added(view: str) -> tuple[int, int, int]:
        old = before.get(view, (None, None, None, 0, 0, 0, 0))
        return after[view][3] - old[3], after[view][4] - old[4], after[view][5] - old[5]

    assert {view: added(view) for view in views} == {
        "home": (total, total, 300 * total),
        "monitoring": (total, total, 250 * total),
        "task.chat": (total, 2 * total, 500 * total),
    }
    return list(after.values())


def test_a_report_waits_for_no_lock_of_its_day(hub: HubHarness) -> None:
    """ADR-1191: before #1668 every report of a day waited for the advisory lock of that day (`FORMER_DAY_LOCK`), 502.8
    ms behind a held lock in #1656 and without a bound behind a longer holder; now nothing holds a report back there
    (its time at a volume like production's: `test_ui_report_timing.py`)."""
    beside_the_former_lock(hub)
    assert [row[3] for row in stored(hub)] == [1]


def test_reports_of_a_day_at_once_lose_nothing(hub: HubHarness, unlimited: None) -> None:
    """ADR-1191: reports at once add every count and never deadlock (their time at a volume like production's:
    `test_ui_report_timing.py`)."""
    assert [row[2] for row in at_once(hub)] == ["home", "monitoring", "task.chat"]


def test_more_reports_at_once_than_slots_lose_nothing(hub: HubHarness, unlimited: None) -> None:
    """More reporters than slots, as many as the hub's pool has connections: every count is added without a deadlock
    (their time: `test_ui_report_timing.py`)."""
    assert hub.pool.max_size == CROWD
    assert [row[2] for row in at_once(hub, CROWD)] == ["home", "monitoring", "task.chat"]


def test_reports_at_once_with_every_slot_taken_lose_nothing(hub: HubHarness, unlimited: None) -> None:
    """Every slot taken: the reports at once all add to the slots of their processes and wait for each other there, and
    still every count is added without a deadlock (their time: `test_ui_report_timing.py`)."""
    with every_slot_taken(hub):
        assert [row[2] for row in at_once(hub)] == ["home", "monitoring", "task.chat"]
    assert {slot for _view, slot, _reports in slots(hub)} <= set(range(store.SLOTS))


def beside_an_open_report(hub: HubHarness) -> None:
    """A report of the same view while another report's transaction holds its rows uncommitted: it is answered and
    counted before that one commits (ADR-1191, V35); one that waited for the rows fails after `HELD_S` instead of
    hanging. Before `20261219013056_ui_health_slot` every report of a view waited there for the commit of the one
    before it."""
    before = homes(hub)
    statuses: list[int] = []
    sent = threading.Thread(target=lambda: statuses.append(send(hub, report(home=(1, 300, 1))).status_code))
    with hub.pool.connection() as holder, holder.transaction():
        store.record(holder, hub.clock().date(), "0.1.0", {"home": store.Counts(1, 200, 0)})
        sent.start()
        sent.join(HELD_S)
        assert not sent.is_alive(), "the report waits for the commit of another report"
        assert homes(hub) == before + 1  # the open report is not committed yet
    sent.join(10)
    assert statuses == [200]
    assert homes(hub) == before + 2


def test_a_report_waits_for_no_other_reports_commit(hub: HubHarness) -> None:
    beside_an_open_report(hub)
    # the open report took the first slot, the other one the next: two rows, summed by the read
    assert slots(hub) == [("home", 0, 1), ("home", 1, 1)]
    assert stored(hub) == [(hub.clock().date().isoformat(), "0.1.0", "home", 2, 2, 500, 1)]
    # a later report takes the first slot again: its lock ended with the transaction that held it
    assert send(hub, report(home=(1, 300, 1))).status_code == 200
    assert slots(hub) == [("home", 0, 2), ("home", 1, 1)]


@contextmanager
def every_slot_taken(hub: HubHarness) -> Iterator[None]:
    """A session holds the lock of every slot (as `SLOTS` reports at once would), so each report meanwhile adds to the
    slot of its backend's process ID and waits for that slot's other writers until their commits."""
    with hub.pool.connection() as holder:
        holder.execute(
            "SELECT pg_advisory_lock(%s, s) FROM generate_series(0, %s - 1) s", (store.SLOT_LOCK, store.SLOTS)
        )
        try:
            yield
        finally:
            holder.execute("SELECT pg_advisory_unlock_all()")


def test_with_every_slot_taken_a_report_adds_to_the_slot_of_its_process(hub: HubHarness) -> None:
    """More reports at once than `SLOTS`: the report gets no slot's lock and adds to the slot of its backend's process
    ID, still counted once."""
    with every_slot_taken(hub), hub.pool.connection() as connection, connection.transaction():
        store.record(connection, hub.clock().date(), "0.1.0", {"home": store.Counts(1, 300, 1)})
        [(pid,)] = connection.execute("SELECT pg_backend_pid()").fetchall()
    assert slots(hub) == [("home", int(pid) % store.SLOTS, 1)]
    assert stored(hub) == [(hub.clock().date().isoformat(), "0.1.0", "home", 1, 1, 300, 1)]


def test_the_read_sums_the_slots_with_the_rows_of_the_previous_hub_code(plat: Platform, hub: HubHarness) -> None:
    """The previous hub code added to `hub.ui_health_daily`, and does so while it still runs beside the new one: its
    rows count with the slots of the same day, version and view, and a day of its rows alone is read as it was."""
    client = inviter(plat, hub)
    today = hub.clock().date()
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.ui_health_daily (day, version, view, reports, blocks, blocked_ms, max_bucket)"
            " VALUES (%s, '0.1.0', 'home', 4, 6, 2000, 3), (%s, '0.1.0', 'home', 1, 1, 250, 0)",
            (today, today - timedelta(days=1)),
        )
    beside_an_open_report(hub)
    assert client.get("/v1/platform/ui-health", params={"days": "2"}).json()["rows"] == [
        {
            "day": today.isoformat(),
            "version": "0.1.0",
            "view": "home",
            "reports": 6,
            "count": 8,
            "blocked_ms": 2500,
            "max_bucket": 3,
        },
        {
            "day": (today - timedelta(days=1)).isoformat(),
            "version": "0.1.0",
            "view": "home",
            "reports": 1,
            "count": 1,
            "blocked_ms": 250,
            "max_bucket": 0,
        },
    ]


def test_counters_older_than_90_days_are_kept(hub: HubHarness) -> None:
    """Rule E-66: no job purges the counters any more, and a delete of the previous hub code changes nothing (the
    triggers `ui_health_daily_kept` and `ui_health_slot_kept`); the read stays bounded to its 90 days."""
    assert not any(job.name.startswith("telemetry.") for job in concat_sequences(JOBS))
    assert send(hub, report(home=(1, 300, 1))).status_code == 200
    first = hub.clock().date()
    hub.clock.advance(86400 * 120)
    assert send(hub, report(home=(1, 300, 1))).status_code == 200
    with hub.pool.connection() as connection:
        for table in ("ui_health_daily", "ui_health_slot"):
            deleted = connection.execute(
                f"DELETE FROM hub.{table} WHERE day <= %s",
                (hub.clock().date() - timedelta(days=90),),
            )
            assert deleted.rowcount == 0, table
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
