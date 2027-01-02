"""U-HUB-usage (timing, rule E-87, ADR-1191, ADR-5789 sections 3 and 4): the two reads of the prompt cache measurement,
and the pushes that write it, stay within the maximum on filled tables of stored sums, also when the devices of one
organization push into the same hour at once.

The shape (`seed`): two organizations of `SESSIONS` sessions each, a week of production
(`test_subscription_usage_timing.py`, 2026-12-25), every session with the sums of the six classes of `CLASSES`; one more
session of the workspace with a year of requests in every one of the 48 classes, the most a session can have; and for
both organizations a year of hours with the same six classes of three models. `fill` then brings the last week of the
workspace above the most rows a read adds up (`cache.ORG_READ_MAX`), with every class in every hour of eleven models and
then of `MANY_MODELS`, ten times that bound: a device names the model, so nothing but the bound limits them. The pushes
are measured on these fullest tables.

The push of one device holds one `usage` item of each of `PUSHED` sessions, more than production has at work at once on
average (its week has 75,073 five-minute slots, 37 in each five minutes), and every item names every class of `CLASSES`.
The concurrent pushes are the same sessions spread over `DEVICES` devices of the workspace, which push at the same
moment: every one of them adds to the same rows of the organization's hour, so each waits for those before it.

The test marked `timing` holds the bound and prints the plans. The tests of every run (ADR-3753) read a few rows of the
same shape and judge the answers and the sums alone."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from functools import partial
from itertools import product
from typing import Any
from urllib.parse import urlencode

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.subscriptions import cache
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import BOUND, TRIES
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item, usage_body
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.test_org_owned_timing import AtHub
from tests.platform.hub.usage.support import Meter

HOUR = datetime(2026, 11, 21, 12, tzinfo=UTC)  # the hour of the fixed clock
SESSIONS = 8342
YEAR = 365 * 24
IN_SPAN = 169
"""The hours of a span of seven days from 12:00:00.123: the one it begins in and the one it ends in are both read."""
MODELS = 3
MANY_MODELS = 100
"""Models with every class in every hour of the span: ten times the rows a read adds up."""
PUSHED = 40
DEVICES = 8
CLASSES = (
    ("first", "unknown", "5m"),
    ("lt5m", "no", "5m"),
    ("lt5m", "yes", "5m"),
    ("5m_60m", "no", "5m"),
    ("gt60m", "no", "5m"),
    ("gt60m", "yes", "1h"),
)
GAPS, TTLS = ("first", "lt5m", "5m_60m", "gt60m"), ("none", "5m", "1h", "mixed")
EVERY_CLASS = tuple(product(GAPS, ("yes", "no", "unknown"), TTLS))
_CLASSES = "unnest(%(gaps)s::text[], %(changes)s::text[], %(ttls)s::text[]) c(gap, changed, ttl)"
_COUNTS = "requests, cache_read_tokens, cache_write_tokens, cache_write_5m_tokens, cache_write_1h_tokens"
_SESSIONS = (
    f"INSERT INTO hub.cache_usage_session (session_id, gap, changed, ttl, {_COUNTS})"
    " SELECT s.id, c.gap, c.changed, c.ttl, %(requests)s, 1000, 100, 60, 40"
    f" FROM {_CLASSES} CROSS JOIN unnest(%(sessions)s::uuid[]) s(id) ORDER BY c.gap, c.changed, c.ttl, s.id"
)
"""The sums of the sessions, class by class, so the rows of one session lie far apart."""
_HOURS = (
    f"INSERT INTO hub.cache_usage_org_hour (org_id, slot, model_id, gap, changed, ttl, {_COUNTS})"
    " SELECT %(org)s::uuid, %(newest)s::timestamptz - h * interval '1 hour', 'model-' || m, c.gap, c.changed, c.ttl,"
    " %(requests)s, 1000, 100, 60, 40"
    f" FROM generate_series(0, %(hours)s - 1) h CROSS JOIN generate_series(0, %(models)s - 1) m CROSS JOIN {_CLASSES}"
    " ORDER BY h DESC, m ON CONFLICT DO NOTHING"
)
"""The sums of an organization, hour by hour as pushes write them."""


def _named(classes: tuple[tuple[str, str, str], ...]) -> dict[str, Any]:
    gaps, changes, ttls = (list(column) for column in zip(*classes, strict=True))
    return {"gaps": gaps, "changes": changes, "ttls": ttls}


def seed(meter: Meter, database: HubDatabase, sessions: int, hours: int) -> tuple[str, int]:
    """The rows of the shape (module docstring); the session with every class, and the rows of both tables."""
    _task, long = meter.session("subscription")
    usual, rows = _named(CLASSES), 0
    with database.connect(database.owner_role, autocommit=True) as connection:
        every = {**_named(EVERY_CLASS), "requests": YEAR, "sessions": [long]}
        rows += connection.execute(_SESSIONS, every).rowcount
        for org in (meter.desk.org, new_id()):
            several = {**usual, "requests": 9, "sessions": [new_id() for _ in range(sessions)]}
            rows += connection.execute(_SESSIONS, several).rowcount
            each = {**usual, "requests": 7, "org": org, "newest": HOUR, "hours": hours, "models": MODELS}
            rows += connection.execute(_HOURS, each).rowcount
    return long, rows


def fill(meter: Meter, database: HubDatabase, hours: int, models: int) -> int:
    """Every class of `models` models in the last `hours` hours of the workspace, beside the rows there are."""
    values = {"org": meter.desk.org, "newest": HOUR, "hours": hours, "models": models, "requests": 7}
    with database.connect(database.owner_role, autocommit=True) as connection:
        return connection.execute(_HOURS, {**_named(EVERY_CLASS), **values}).rowcount


def cache_rows(models: int) -> int:
    """The rows of `models` models that have every class."""
    return models * len(EVERY_CLASS)


def _of_session(meter: Meter, session: str) -> None:
    answer = meter.scene.writer.browser.get(f"/v1/sessions/{session}/cache")
    assert answer.status_code == 200, answer.text
    assert [row["requests"] for row in answer.json()["rows"]] == [YEAR] * cache_rows(1)


def _asked(meter: Meter) -> dict[str, Any]:
    """The workspace's measurement of the last seven days."""
    now = meter.hub.clock()
    query = urlencode({"since": format_time(now - cache.SPAN), "until": format_time(now)})
    answer = meter.scene.writer.browser.get(f"/v1/orgs/{meter.desk.org}/usage/cache?{query}")
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _of_week(meter: Meter, hours: int) -> None:
    found = _asked(meter)
    assert found["complete"] is True
    # the hours of the year outside the span are not in it
    assert [row["requests"] for row in found["rows"]] == [7 * min(hours, IN_SPAN)] * (MODELS * len(CLASSES))


def _of_full_week(meter: Meter, models: int) -> None:
    """A span that holds more stored rows than a read adds up says so and still names every class of its models, up to
    the most rows of an answer."""
    found = _asked(meter)
    assert (found["complete"], len(found["rows"])) == (False, min(cache_rows(models), cache.ORG_ROWS_MAX))


def _items(meter: Meter, sender: Actor, sessions: list[str], measured: bool, *, backwards: bool = False) -> list[Any]:
    """One `usage` item of each session, with a row of every class of `CLASSES` when `measured`."""
    shown = {"unknown": None, "no": False, "yes": True}
    counts = dict.fromkeys(cache.COUNTS, 1)
    rows = [
        {"gap": gap, "subscription_changed": shown[changed], "cache_ttl": ttl, **counts}
        for gap, changed, ttl in (reversed(CLASSES) if backwards else CLASSES)
    ]
    extra = {"cache": rows} if measured else {}
    bodies = [{**usage_body(one), "model": "model-0", **extra} for one in sessions]
    return [item(meter.next_seq(sender), "usage", body) for body in bodies]


def _push(meter: Meter, sessions: list[str], measured: bool) -> None:
    sender = meter.outbox.device
    answer = meter.outbox.push(*_items(meter, sender, sessions, measured), device=sender)
    assert answer.status_code == 200, answer.text
    assert {result["status"] for result in answer.json()["results"]} == {"ok"}


def _devices(meter: Meter, count: int, each: int) -> list[tuple[Actor, list[str]]]:
    """`count` devices of the workspace, each with `each` sessions at work."""
    scene = meter.scene
    found = [scene.device, scene.other_device]
    while len(found) < count:
        device = scene.world.device()
        scene.world.join(scene.draft, device, wgs={scene.wg: "device"})
        found.append(device)
    ids = [device.id for device in found]
    meter.execute("UPDATE hub.device SET owner_org = %s WHERE id = ANY(%s::uuid[])", meter.desk.org, ids)
    return [(device, [meter.session("subscription", device)[1] for _ in range(each)]) for device in found]


def _push_at_once(meter: Meter, devices: list[tuple[Actor, list[str]]], measured: bool) -> None:
    """One push of every device at the same moment; every second device names its classes the other way round."""
    meter.hub.clock.advance(0.3)  # the pacer's refill for one push of each device
    barrier, errors = threading.Barrier(len(devices), timeout=30), list[BaseException]()

    def send(device: Actor, items: list[Any]) -> None:
        try:
            barrier.wait()
            answer = meter.outbox.fleet.client(device).post("/v1/device/outbox", json={"items": items})
            assert answer.status_code == 200, answer.text
            assert {result["status"] for result in answer.json()["results"]} == {"ok"}
        except BaseException as error:  # raised in the test's own thread below
            errors.append(error)

    threads = [
        threading.Thread(
            target=send, args=(device, _items(meter, device, sessions, measured, backwards=place % 2 == 1))
        )
        for place, (device, sessions) in enumerate(devices)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []


def test_the_stored_sums_are_answered_whole(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _rows = seed(meter, migrated_db, 3, 200)
    _of_session(meter, session)
    _of_week(meter, 200)
    fill(meter, migrated_db, 2, 4)
    monkeypatch.setattr(cache, "ORG_READ_MAX", 2 * cache_rows(4) - 1)
    _of_full_week(meter, 4)
    for measured in (False, True):
        _push(meter, [meter.session("subscription")[1]], measured)


def test_devices_of_one_organization_that_push_at_once_lose_no_count(meter: Meter) -> None:
    """Every push adds to the same rows of the organization's hour: each is answered, and the sums hold every item."""
    devices, rounds = _devices(meter, 4, 2), 3
    for _ in range(rounds):
        _push_at_once(meter, devices, True)
    hour = "SELECT slot, model_id, gap, changed, ttl, requests, cache_read_tokens FROM hub.cache_usage_org_hour"
    pushed = rounds * sum(len(sessions) for _device, sessions in devices)
    assert sorted(meter.rows(f"{hour} WHERE org_id = %s", meter.desk.org)) == sorted(
        (HOUR, "model-0", *classes, pushed, pushed) for classes in CLASSES
    )
    for _device, sessions in devices:
        for session in sessions:
            kept = "SELECT gap, changed, ttl, requests FROM hub.cache_usage_session WHERE session_id = %s"
            assert sorted(meter.rows(kept, session)) == sorted((*classes, rounds) for classes in CLASSES)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_measurement_is_answered_and_written_within_the_maximum(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables = ("hub.cache_usage_session", "hub.cache_usage_org_hour")
    session, rows = seed(meter, migrated_db, SESSIONS, YEAR)
    pushed = [meter.session("subscription")[1] for _ in range(PUSHED)]
    devices = _devices(meter, DEVICES, PUSHED // DEVICES)
    at_hub = AtHub(meter, monkeypatch)
    over: list[str] = []

    def measure(name: str, call: Any) -> None:
        """`TRIES` calls: the slowest single request of them and the longest statement."""
        held = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", held)
        before = len(at_hub.time.seconds)
        for _ in range(TRIES):
            call()
        times = at_hub.time.seconds[before:]
        longest = max(found.largest for found in held.snapshot().statements)
        figures = (
            f"E-87 {name} ({rows} rows in the tables): slowest of {len(times)} requests {max(times) * 1000:.1f} ms,"
            f" longest statement {longest * 1000:.1f} ms"
        )
        print("\n" + figures)
        if max(longest, *times) >= BOUND:
            over.append(figures)

    for table in tables:
        quiet(migrated_db, table)
    measure("GET /v1/sessions/{session}/cache", partial(_of_session, meter, session))
    measure("GET /v1/orgs/{org}/usage/cache", partial(_of_week, meter, YEAR))
    for models in (11, MANY_MODELS):
        rows += fill(meter, migrated_db, IN_SPAN, models)
        for table in tables:
            quiet(migrated_db, table)
        span = IN_SPAN * cache_rows(models)
        name = f"GET /v1/orgs/{{org}}/usage/cache of a span with {span} rows, {span / cache.ORG_READ_MAX:.1f} times"
        measure(f"{name} the most a read adds up", partial(_of_full_week, meter, models))
    outbox = "POST /v1/device/outbox"
    for measured in (False, True):
        form = "with the measurement" if measured else "without the measurement"
        measure(f"{outbox} {form}", partial(_push, meter, pushed, measured))
        measure(f"{outbox} {form}, {DEVICES} devices at once", partial(_push_at_once, meter, devices, measured))
    now = meter.hub.clock()
    week = cache.org_values(meter.desk.org, HOUR - cache.SPAN, now)
    plans: dict[str, tuple[str, tuple[Any, ...]]] = {
        "GET /v1/sessions/{session}/cache": (cache.SESSION, (session,)),
        "GET /v1/orgs/{org}/usage/cache": (cache.ORG, week),
    }
    for endpoint, (query, values) in plans.items():
        with meter.hub.pool.connection() as connection, connection.transaction():
            if query == cache.ORG:
                connection.execute(cache.IN_ORDER, prepare=False)
            plan = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {query}", values).fetchall()
        print("\n".join([f"  {endpoint}", *(f"  {line}" for (line,) in plan)]))
    assert over == []
