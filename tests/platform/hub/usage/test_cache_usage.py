"""U-HUB-usage (the prompt cache measurement, contract change CACHE-LIFETIME): every row of the `cache` of a `usage`
item adds its counts to `hub.cache_usage` per session, hour, model, gap, change of the subscription and cache lifetime,
in one statement per push and beside the item's other counters, which stay as they are; an item without `cache` adds
nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.subscriptions import cache
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import item, usage_body
from tests.platform.hub.usage.support import Meter

HOUR = datetime(2026, 11, 21, 12, tzinfo=UTC)  # the hour of the fixed clock (2026-11-21T12:00:00.123Z)
KEPT = (
    "SELECT model_id, gap, changed, ttl, requests, cache_read_tokens, cache_write_tokens, cache_write_5m_tokens,"
    " cache_write_1h_tokens FROM hub.cache_usage WHERE session_id = %s"
)
TOKENS = "SELECT requests, cache_read_tokens, cache_write_tokens FROM hub.token_usage WHERE session_id = %s"


def measured(gap: str, changed: bool | None, ttl: str, *counts: int) -> dict[str, Any]:
    """A row of an item's `cache` with the counts in the order of `cache.COUNTS`."""
    classes = {"gap": gap, "subscription_changed": changed, "cache_ttl": ttl}
    return {**classes, **dict(zip(cache.COUNTS, counts, strict=True))}


def body_of(session: str, *rows: dict[str, Any], **fields: Any) -> dict[str, Any]:
    body: dict[str, Any] = {**usage_body(session), **fields}
    if rows:
        body["cache"] = list(rows)
    return body


def kept(meter: Meter, session: str) -> dict[tuple[str, str, str, str], tuple[int, ...]]:
    return {(row[0], row[1], row[2], row[3]): tuple(row[4:]) for row in meter.rows(KEPT, session)}


# ------------------------------------------------------------------------------------------------------ the rows


@pytest.mark.parametrize(
    ("at", "hour"),
    [
        (datetime(2026, 11, 21, 12, 0, 0, 123000, tzinfo=UTC), HOUR),
        (datetime(2026, 11, 21, 12, 59, 59, 999999, tzinfo=UTC), HOUR),
        (HOUR, HOUR),
        # the hour is the UTC one, also for a time of a zone that is half an hour off
        (datetime(2026, 11, 21, 18, 15, tzinfo=timezone(timedelta(hours=5, minutes=30))), HOUR),
    ],
)
def test_the_hour_of_a_time(at: datetime, hour: datetime) -> None:
    assert cache.hour_of(at) == hour


def test_the_rows_of_an_item() -> None:
    session, org, task = UUID(new_id()), UUID(new_id()), UUID(new_id())
    rows = [
        SimpleNamespace(**measured("first", None, "5m", 1, 0, 40, 40, 0)),
        SimpleNamespace(**measured("gt60m", True, "1h", 2, 10, 50, 0, 50)),
        SimpleNamespace(**measured("lt5m", False, "none", 3, 0, 0, 0, 0)),
    ]
    at = HOUR + timedelta(minutes=35)
    found = cache.rows_of(at=at, session=session, org=org, task=task, model="m", measured=rows)
    assert found == [
        ((session, HOUR, "m", "first", "unknown", "5m", org, task), [1, 0, 40, 40, 0]),
        ((session, HOUR, "m", "gt60m", "yes", "1h", org, task), [2, 10, 50, 0, 50]),
        ((session, HOUR, "m", "lt5m", "no", "none", org, task), [3, 0, 0, 0, 0]),
    ]
    # an item without a measurement has no row
    assert cache.rows_of(at=HOUR, session=session, org=org, task=task, model="m", measured=None) == []


class Statements:
    """A connection that only keeps what it is asked to execute."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, query: str, params: tuple[Any, ...]) -> None:
        self.sent.append((query, params))


def test_all_rows_go_in_one_statement_in_the_order_of_their_keys() -> None:
    connection: Any = Statements()
    cache.add(connection, {})
    assert connection.sent == []  # nothing is sent without a row
    session, org, task = UUID(new_id()), UUID(new_id()), UUID(new_id())
    late = (session, HOUR + timedelta(hours=1), "m", "lt5m", "no", "5m", org, task)
    early = (session, HOUR, "m", "lt5m", "no", "5m", org, task)
    cache.add(connection, {late: [1, 2, 3, 4, 5], early: [6, 7, 8, 9, 10]})
    [(query, params)] = connection.sent
    assert query == cache.UPSERT
    assert params == (
        [session, session],
        [HOUR, HOUR + timedelta(hours=1)],
        ["m", "m"],
        ["lt5m", "lt5m"],
        ["no", "no"],
        ["5m", "5m"],
        [org, org],
        [task, task],
        [6, 1],
        [7, 2],
        [8, 3],
        [9, 4],
        [10, 5],
    )
    # one placeholder per column of the statement
    assert cache.UPSERT.count("%s") == len(params) == len(cache.KEY) + 2 + len(cache.COUNTS)


# ------------------------------------------------------------------------------------------------- the recording


def test_the_measurement_of_a_usage_item_is_added_to_its_rows(meter: Meter) -> None:
    task, session = meter.session("subscription")
    first = measured("first", None, "5m", 1, 0, 900, 900, 0)
    short = measured("lt5m", False, "5m", 2, 1800, 40, 40, 0)
    assert meter.status("usage", body_of(session, first, short, model="m-1")) == ("ok", None)
    assert kept(meter, session) == {
        ("m-1", "first", "unknown", "5m"): (1, 0, 900, 900, 0),
        ("m-1", "lt5m", "no", "5m"): (2, 1800, 40, 40, 0),
    }
    # a later item adds to the row of its classes and opens the rows of new ones; another model is another row
    long = measured("gt60m", True, "1h", 1, 0, 950, 0, 950)
    assert meter.status("usage", body_of(session, short, long, model="m-1")) == ("ok", None)
    assert meter.status("usage", body_of(session, short, model="m-2")) == ("ok", None)
    assert kept(meter, session) == {
        ("m-1", "first", "unknown", "5m"): (1, 0, 900, 900, 0),
        ("m-1", "lt5m", "no", "5m"): (4, 3600, 80, 80, 0),
        ("m-1", "gt60m", "yes", "1h"): (1, 0, 950, 0, 950),
        ("m-2", "lt5m", "no", "5m"): (2, 1800, 40, 40, 0),
    }
    # every row in the hour of its request time, of the session, its organization and its task
    placed = "SELECT DISTINCT slot, org_id::text, task_id::text FROM hub.cache_usage WHERE session_id = %s"
    rows = meter.rows(placed, session)
    assert rows == [(cache.hour_of(meter.hub.clock()), meter.desk.org, task)]


def test_the_items_of_one_push_add_to_the_same_row_once(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    _other_task, other = meter.session("subscription")
    device = meter.outbox.device
    short = measured("lt5m", False, "5m", 1, 500, 20, 20, 0)
    pushed = meter.outbox.ok(
        item(meter.next_seq(device), "usage", body_of(session, short, model="m-1")),
        item(meter.next_seq(device), "usage", body_of(other, short, model="m-1")),
        item(meter.next_seq(device), "usage", body_of(session, short, model="m-1")),
    )
    assert [result["status"] for result in pushed["results"]] == ["ok", "ok", "ok"]
    assert kept(meter, session) == {("m-1", "lt5m", "no", "5m"): (2, 1000, 40, 40, 0)}
    assert kept(meter, other) == {("m-1", "lt5m", "no", "5m"): (1, 500, 20, 20, 0)}


def test_an_item_without_a_measurement_adds_no_row_and_counts_as_before(meter: Meter) -> None:
    _task, plain = meter.session("subscription")
    _other_task, measuring = meter.session("subscription")
    assert meter.status("usage", body_of(plain, model="m-1")) == ("ok", None)
    row = measured("5m_60m", None, "mixed", 1, 7, 9, 4, 5)
    assert meter.status("usage", body_of(measuring, row, model="m-1")) == ("ok", None)
    assert kept(meter, plain) == {}
    assert kept(meter, measuring) == {("m-1", "5m_60m", "unknown", "mixed"): (1, 7, 9, 4, 5)}
    # the measurement changes nothing of what the item counts: both sessions hold the same counters
    assert meter.rows(TOKENS, plain) == meter.rows(TOKENS, measuring) == [(1, 5, 3)]
    counters = "SELECT requests, cache_read_tokens, cache_write_tokens FROM hub.usage_counter WHERE session_id = %s"
    assert meter.rows(counters, plain) == meter.rows(counters, measuring)


def test_an_item_without_a_model_is_kept_under_the_model_of_the_session(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    found = meter.rows("SELECT model_id FROM hub.session WHERE id = %s", session)
    assert meter.status("usage", body_of(session, measured("first", None, "none", 1, 0, 0, 0, 0))) == ("ok", None)
    assert kept(meter, session) == {(str(found[0][0] or ""), "first", "unknown", "none"): (1, 0, 0, 0, 0)}


@pytest.mark.parametrize(
    "row",
    [
        {**measured("lt5m", False, "5m", 1, 0, 0, 0, 0), "gap": "soon"},
        {**measured("lt5m", False, "5m", 1, 0, 0, 0, 0), "cache_ttl": "2h"},
        {**measured("lt5m", False, "5m", 1, 0, 0, 0, 0), "requests": -1},
        {"gap": "lt5m", "cache_ttl": "5m", **dict.fromkeys(cache.COUNTS, 0)},  # no `subscription_changed`
    ],
)
def test_a_malformed_measurement_refuses_the_item_and_writes_nothing(meter: Meter, row: dict[str, Any]) -> None:
    _task, session = meter.session("subscription")
    status, error = meter.status("usage", body_of(session, row, model="m-1"))
    assert (status, error) == ("rejected", "request_invalid")
    assert kept(meter, session) == {}
    assert meter.rows(TOKENS, session) == []
