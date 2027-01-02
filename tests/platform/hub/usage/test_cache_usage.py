"""U-HUB-usage (the prompt cache measurement, contract change CACHE-LIFETIME): every row of the `cache` of a `usage`
item adds its counts to the sums of its session (`hub.cache_usage_session`) and of its organization per hour and model
(`hub.cache_usage_org_hour`), each per gap, change of the subscription and cache lifetime, in one statement per push and
table and beside the item's other counters, which stay as they are; an item without `cache` adds nothing.
`GET /v1/sessions/{session}/cache` answers the sums of one session to everybody who may read its task, and
`GET /v1/orgs/{org}/usage/cache` those of an organization's sessions over a span of at most seven days to its members;
anybody else gets `404 not_found`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal
from urllib.parse import urlencode
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from agent_hub.analysis.reads import period
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.http import handlers
from agent_hub.outbox.bodies import RawItem
from agent_hub.subscriptions import cache
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, item, usage_body
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import Meter

HOUR = datetime(2026, 11, 21, 12, tzinfo=UTC)  # the hour of the fixed clock (2026-11-21T12:00:00.123Z)
_COUNTS = ", ".join(cache.COUNTS)
KEPT = f"SELECT gap, changed, ttl, {_COUNTS} FROM hub.cache_usage_session WHERE session_id = %s"
KEPT_ORG = f"SELECT slot, model_id, gap, changed, ttl, {_COUNTS} FROM hub.cache_usage_org_hour WHERE org_id = %s"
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


def kept(meter: Meter, session: str) -> dict[tuple[str, str, str], tuple[int, ...]]:
    """The stored sums of a session by gap, change and lifetime."""
    return {(row[0], row[1], row[2]): tuple(row[3:]) for row in meter.rows(KEPT, session)}


def kept_org(meter: Meter) -> dict[tuple[datetime, str, str, str, str], tuple[int, ...]]:
    """The stored sums of the organization by hour, model, gap, change and lifetime."""
    rows = meter.rows(KEPT_ORG, meter.desk.org)
    return {(row[0], row[1], row[2], row[3], row[4]): tuple(row[5:]) for row in rows}


# ------------------------------------------------------------------------------------------------------ the rows


def test_the_rows_of_an_item() -> None:
    session, org = UUID(new_id()), UUID(new_id())
    rows = [
        SimpleNamespace(**measured("first", None, "5m", 1, 0, 40, 40, 0)),
        SimpleNamespace(**measured("gt60m", True, "1h", 2, 10, 50, 0, 50)),
        SimpleNamespace(**measured("lt5m", False, "none", 3, 0, 0, 0, 0)),
    ]
    found = cache.rows_of(at=HOUR + timedelta(minutes=35), session=session, org=org, model="m", measured=rows)
    assert found == (
        ((session, "first", "unknown", "5m"), (org, HOUR, "m", "first", "unknown", "5m"), (1, 0, 40, 40, 0)),
        ((session, "gt60m", "yes", "1h"), (org, HOUR, "m", "gt60m", "yes", "1h"), (2, 10, 50, 0, 50)),
        ((session, "lt5m", "no", "none"), (org, HOUR, "m", "lt5m", "no", "none"), (3, 0, 0, 0, 0)),
    )
    # an item without a measurement has no row
    assert cache.rows_of(at=HOUR, session=session, org=org, model="m", measured=None) == ()


class Statements:
    """A connection that only keeps what it is asked to execute."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, query: str, params: tuple[Any, ...]) -> None:
        self.sent.append((query, params))


def test_all_rows_go_in_one_statement_per_table_in_the_order_of_their_keys() -> None:
    """The tables always in the same order, each row once in the order of its key, so two pushes never wait for each
    other at once."""
    connection: Any = Statements()
    cache.add(connection, [])
    assert connection.sent == []  # nothing is sent without a row
    first, second, org = UUID(int=1), UUID(int=2), UUID(new_id())
    later = HOUR + timedelta(hours=1)
    classes = ("lt5m", "no", "5m")
    cache.add(
        connection,
        [
            ((second, *classes), (org, later, "m", *classes), (1, 2, 3, 4, 5)),
            ((first, *classes), (org, HOUR, "m", *classes), (6, 7, 8, 9, 10)),
            # another hour of the second session, which the first one's row of the organization has as well
            ((second, *classes), (org, HOUR, "m", *classes), (100, 100, 100, 100, 100)),
        ],
    )
    [sessions, orgs] = connection.sent
    pair = (["lt5m", "lt5m"], ["no", "no"], ["5m", "5m"])
    by_session = ([6, 101], [7, 102], [8, 103], [9, 104], [10, 105])
    by_hour = ([106, 1], [107, 2], [108, 3], [109, 4], [110, 5])
    assert sessions == (cache.UPSERT_SESSION, ([first, second], *pair, *by_session))
    assert orgs == (cache.UPSERT_ORG, ([org, org], [HOUR, later], ["m", "m"], *pair, *by_hour))
    # one placeholder per column of each statement
    for (query, params), key in ((sessions, cache.SESSION_KEY), (orgs, cache.ORG_KEY)):
        assert query.count("%s") == len(params) == len(key) + len(cache.COUNTS)


# ------------------------------------------------------------------------------------------------- the recording


def test_the_measurement_of_a_usage_item_is_added_to_both_sums(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    first = measured("first", None, "5m", 1, 0, 900, 900, 0)
    short = measured("lt5m", False, "5m", 2, 1800, 40, 40, 0)
    assert meter.status("usage", body_of(session, first, short, model="m-1")) == ("ok", None)
    assert kept(meter, session) == {
        ("first", "unknown", "5m"): (1, 0, 900, 900, 0),
        ("lt5m", "no", "5m"): (2, 1800, 40, 40, 0),
    }
    assert kept_org(meter) == {(HOUR, "m-1", *classes): counts for classes, counts in kept(meter, session).items()}
    # a later item adds to the row of its classes and opens the rows of new ones
    long = measured("gt60m", True, "1h", 1, 0, 950, 0, 950)
    assert meter.status("usage", body_of(session, short, long, model="m-1")) == ("ok", None)
    assert meter.status("usage", body_of(session, short, model="m-2")) == ("ok", None)
    _other_task, other = meter.session("subscription")
    assert meter.status("usage", body_of(other, short, model="m-1")) == ("ok", None)
    # a session has one row per class whatever the model, the organization one per hour and model of all its sessions
    assert kept(meter, session) == {
        ("first", "unknown", "5m"): (1, 0, 900, 900, 0),
        ("lt5m", "no", "5m"): (6, 5400, 120, 120, 0),
        ("gt60m", "yes", "1h"): (1, 0, 950, 0, 950),
    }
    assert kept_org(meter) == {
        (HOUR, "m-1", "first", "unknown", "5m"): (1, 0, 900, 900, 0),
        (HOUR, "m-1", "lt5m", "no", "5m"): (6, 5400, 120, 120, 0),
        (HOUR, "m-1", "gt60m", "yes", "1h"): (1, 0, 950, 0, 950),
        (HOUR, "m-2", "lt5m", "no", "5m"): (2, 1800, 40, 40, 0),
    }


def test_a_row_of_the_organization_is_in_the_hour_of_the_request(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    short = measured("lt5m", False, "5m", 1, 500, 20, 20, 0)
    earlier = format_time(HOUR - timedelta(minutes=25))
    assert meter.status("usage", body_of(session, short, model="m-1", at=earlier)) == ("ok", None)
    assert meter.status("usage", body_of(session, short, model="m-1")) == ("ok", None)
    counts = (1, 500, 20, 20, 0)
    assert kept_org(meter) == {
        (HOUR - timedelta(hours=1), "m-1", "lt5m", "no", "5m"): counts,
        (HOUR, "m-1", "lt5m", "no", "5m"): counts,
    }
    assert kept(meter, session) == {("lt5m", "no", "5m"): (2, 1000, 40, 40, 0)}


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
    assert kept(meter, session) == {("lt5m", "no", "5m"): (2, 1000, 40, 40, 0)}
    assert kept(meter, other) == {("lt5m", "no", "5m"): (1, 500, 20, 20, 0)}
    assert kept_org(meter) == {(HOUR, "m-1", "lt5m", "no", "5m"): (3, 1500, 60, 60, 0)}


def test_an_item_without_a_measurement_adds_no_row_and_counts_as_before(meter: Meter) -> None:
    _task, plain = meter.session("subscription")
    _other_task, measuring = meter.session("subscription")
    assert meter.status("usage", body_of(plain, model="m-1")) == ("ok", None)
    row = measured("5m_60m", None, "mixed", 1, 7, 9, 4, 5)
    assert meter.status("usage", body_of(measuring, row, model="m-1")) == ("ok", None)
    assert kept(meter, plain) == {}
    assert kept(meter, measuring) == {("5m_60m", "unknown", "mixed"): (1, 7, 9, 4, 5)}
    assert kept_org(meter) == {(HOUR, "m-1", "5m_60m", "unknown", "mixed"): (1, 7, 9, 4, 5)}
    # the measurement changes nothing of what the item counts: both sessions hold the same counters
    assert meter.rows(TOKENS, plain) == meter.rows(TOKENS, measuring) == [(1, 5, 3)]
    counters = "SELECT requests, cache_read_tokens, cache_write_tokens FROM hub.usage_counter WHERE session_id = %s"
    assert meter.rows(counters, plain) == meter.rows(counters, measuring)


def test_an_item_without_a_model_is_kept_under_the_model_of_the_session(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    found = meter.rows("SELECT model_id FROM hub.session WHERE id = %s", session)
    assert meter.status("usage", body_of(session, measured("first", None, "none", 1, 0, 0, 0, 0))) == ("ok", None)
    assert kept_org(meter) == {(HOUR, str(found[0][0] or ""), "first", "unknown", "none"): (1, 0, 0, 0, 0)}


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
    # the contract of the request names these forms, so the test client sends the item unchecked and the hub judges it
    response = meter.push("usage", body_of(session, row, model="m-1"), extensions=NOT_CONTRACT)
    assert response.json()["results"] == [{"origin_seq": 1, "status": "rejected", "error": "request_invalid"}]
    assert (kept(meter, session), kept_org(meter)) == ({}, {})
    assert meter.rows(TOKENS, session) == []


# ------------------------------------------------------------------------------------------- the read of a session


def shown(gap: str, changed: bool | None, ttl: str, *counts: int, model: str | None = "") -> dict[str, Any]:
    """A row of an answer; with `model` (a text or None) one of an organization's answer."""
    return {**({} if model == "" else {"model_id": model}), **measured(gap, changed, ttl, *counts)}


def stored(meter: Meter, at: datetime, row: tuple[Any, ...], *, org: str | None = None) -> None:
    """A row of `hub.cache_usage_org_hour` as the intake writes it: `row` is its model, gap, change, lifetime and five
    counts."""
    meter.execute(
        f"INSERT INTO hub.cache_usage_org_hour (org_id, slot, model_id, gap, changed, ttl, {_COUNTS})"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        *(org or meter.desk.org, at, *row),
    )


def session_cache(actor: Actor, session: str) -> Any:
    response = actor.browser.get(f"/v1/sessions/{session}/cache")
    assert response.status_code == 200, response.text
    answer = response.json()
    contracts_registry().validate("api/session-cache.response.json", answer)
    return answer


def test_the_measurement_of_a_session_is_summed_per_gap_change_and_lifetime(meter: Meter) -> None:
    scene = meter.scene
    _task, session = meter.session("subscription")
    first = measured("first", None, "5m", 1, 0, 900, 900, 0)
    short = measured("lt5m", False, "5m", 2, 1800, 40, 40, 0)
    long = measured("gt60m", True, "1h", 1, 0, 950, 0, 950)
    middle = measured("5m_60m", False, "mixed", 1, 10, 20, 5, 15)
    assert meter.status("usage", body_of(session, first, short, long, middle, model="m-1")) == ("ok", None)
    assert meter.status("usage", body_of(session, short, model="m-2")) == ("ok", None)  # another model: the same row
    # an earlier day of the session, and a row of another session
    early = measured("lt5m", False, "5m", 10, 100, 1, 1, 0)
    before = format_time(HOUR - timedelta(hours=30))
    assert meter.status("usage", body_of(session, early, model="m-1", at=before)) == ("ok", None)
    _other_task, other = meter.session("subscription")
    strange = measured("lt5m", False, "5m", 500, 500, 500, 500, 500)
    assert meter.status("usage", body_of(other, strange, model="m-1")) == ("ok", None)
    answer = session_cache(scene.writer, session)
    assert answer == {
        "session_id": session,
        "rows": [
            shown("5m_60m", False, "mixed", 1, 10, 20, 5, 15),
            shown("first", None, "5m", 1, 0, 900, 900, 0),
            shown("gt60m", True, "1h", 1, 0, 950, 0, 950),
            shown("lt5m", False, "5m", 14, 3700, 81, 81, 0),
        ],
    }
    # everybody who may read the task reads the same, also a reader of the workgroup
    assert session_cache(scene.reader, session) == answer
    rows = audit_rows(meter.desk, "read.session.cache")
    assert rows
    assert {(str(row[1]), str(row[2])) for row in rows} <= {(scene.writer.id, session), (scene.reader.id, session)}


def test_a_session_without_a_measurement_has_no_row(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    assert meter.usage(session) == ("ok", None)
    assert session_cache(meter.scene.writer, session) == {"session_id": session, "rows": []}


def test_an_unknown_and_an_unreadable_session_are_not_found(meter: Meter) -> None:
    _task, session = meter.session("subscription")
    assert meter.status("usage", body_of(session, measured("first", None, "5m", 1, 0, 9, 9, 0))) == ("ok", None)
    refused = [
        meter.scene.stranger.browser.get(f"/v1/sessions/{session}/cache"),
        meter.scene.writer.browser.get(f"/v1/sessions/{new_id()}/cache"),
        meter.scene.writer.browser.get("/v1/sessions/not-an-id/cache"),
    ]
    assert [(response.status_code, response.json()) for response in refused] == [(404, {"error": "not_found"})] * 3


# ---------------------------------------------------------------------------------------- the read of a workspace


def org_cache(actor: Actor, org: str, **query: str) -> Any:
    response = actor.browser.get(f"/v1/orgs/{org}/usage/cache?{urlencode(query)}")
    assert response.status_code == 200, response.text
    answer = response.json()
    contracts_registry().validate("api/org-usage-cache.response.json", answer)
    return answer


@pytest.fixture
def week(meter: Meter) -> None:
    """Rows of the organization's sessions in and around the span from 08:30 to 11:00 of the day of the clock, and of
    another organization."""
    at = HOUR.replace(hour=0)
    for hour, row in (
        (7, ("m-1", "lt5m", "no", "5m", 1000, 1, 1, 1, 0)),  # the hour before the span
        (8, ("m-1", "lt5m", "no", "5m", 2, 200, 20, 20, 0)),  # the hour the span begins in
        (9, ("m-1", "lt5m", "no", "5m", 3, 300, 30, 30, 0)),  # another hour, the same classes
        (9, ("m-1", "gt60m", "yes", "1h", 1, 0, 900, 0, 900)),
        (10, ("m-2", "first", "unknown", "none", 1, 0, 0, 0, 0)),
        (10, ("", "5m_60m", "no", "mixed", 1, 5, 6, 2, 4)),  # no model known
        (11, ("m-1", "lt5m", "no", "5m", 1000, 1, 1, 1, 0)),  # the hour the span ends at
    ):
        stored(meter, at + timedelta(hours=hour), row)
    stored(meter, at + timedelta(hours=9), ("m-1", "lt5m", "no", "5m", 7000, 7, 7, 7, 0), org=new_id())


SINCE, UNTIL = "2026-11-21T08:30:00.000Z", "2026-11-21T11:00:00.000Z"
WEEK = [
    shown("5m_60m", False, "mixed", 1, 5, 6, 2, 4, model=None),
    shown("gt60m", True, "1h", 1, 0, 900, 0, 900, model="m-1"),
    shown("lt5m", False, "5m", 5, 500, 50, 50, 0, model="m-1"),
    shown("first", None, "none", 1, 0, 0, 0, 0, model="m-2"),
]


def test_the_measurement_of_a_workspace_over_a_span(meter: Meter, week: None) -> None:
    scene, org = meter.scene, meter.desk.org
    answer = org_cache(scene.reader, org, since=SINCE, until=UNTIL)
    # the hours that begin in the span, from the full hour it begins in; nothing of another organization
    assert answer == {
        "org_id": org,
        "since": "2026-11-21T08:00:00.000Z",
        "until": UNTIL,
        "complete": True,
        "rows": WEEK,
    }
    # the same figures for every member
    assert org_cache(scene.writer, org, since=SINCE, until=UNTIL) == answer
    assert org_cache(scene.admin, org, since=SINCE, until=UNTIL) == answer
    rows = audit_rows(meter.desk, "read.org.usage.cache")
    assert rows
    members = (scene.reader, scene.writer, scene.admin)
    assert {(str(row[1]), str(row[2])) for row in rows} <= {(actor.id, org) for actor in members}
    # without an end the span ends now: the hour of the clock is in it
    until_now = org_cache(scene.reader, org, since=SINCE)
    assert format_time(HOUR) <= until_now["until"] < format_time(HOUR + timedelta(hours=1))
    assert shown("lt5m", False, "5m", 1005, 501, 51, 51, 0, model="m-1") in until_now["rows"]
    # a span without any row
    empty = org_cache(scene.reader, org, since="2026-11-14T12:00:00.000Z", until="2026-11-21T07:00:00.000Z")
    assert (empty["rows"], empty["complete"]) == ([], True)


def test_an_answer_that_is_cut_says_so(meter: Meter, week: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache, "ORG_ROWS_MAX", 3)
    answer = org_cache(meter.scene.reader, meter.desk.org, since=SINCE, until=UNTIL)
    assert (answer["complete"], answer["rows"]) == (False, WEEK[:3])
    monkeypatch.setattr(cache, "ORG_ROWS_MAX", 4)
    answer = org_cache(meter.scene.reader, meter.desk.org, since=SINCE, until=UNTIL)
    assert (answer["complete"], answer["rows"]) == (True, WEEK)


def test_a_span_with_more_stored_rows_than_a_read_adds_up_says_so(
    meter: Meter, week: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound of the read holds whatever model names a device sends: the newest stored rows are added up, exactly as
    many as the bound says, and the answer says that it is not whole. The span holds five stored rows."""
    newer = shown("lt5m", False, "5m", 3, 300, 30, 30, 0, model="m-1")  # without the hour the span begins in
    for bound, complete, rows in (
        (5, True, WEEK),
        (4, False, [WEEK[0], WEEK[1], newer, WEEK[3]]),
        # the row behind the bound says that there is more, and its counts are in no figure
        (3, False, [WEEK[0], newer, WEEK[3]]),
        (1, False, [WEEK[3]]),
    ):
        monkeypatch.setattr(cache, "ORG_READ_MAX", bound)
        answer = org_cache(meter.scene.reader, meter.desk.org, since=SINCE, until=UNTIL)
        assert (answer["complete"], answer["rows"]) == (complete, rows), bound


def nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """A node of a plan and all below it."""
    return [plan, *(node for child in plan.get("Plans", ()) for node in nodes(child))]


def test_the_newest_rows_come_in_the_order_of_the_key(meter: Meter, week: None) -> None:
    """The read walks the key from the newest hour back and ends at its bound: what it costs does not grow with the
    rows of the span, as sorting them would."""
    values = cache.org_values(meter.desk.org, HOUR - cache.SPAN, HOUR)
    with meter.hub.pool.connection() as connection, connection.transaction():
        connection.execute(cache.IN_ORDER, prepare=False)
        [[whole]] = connection.execute(f"EXPLAIN (FORMAT JSON) {cache.ORG}", values).fetchone() or [[]]
    [read] = [node for node in nodes(whole["Plan"]) if node.get("Subplan Name") == "CTE read"]
    found = nodes(read)
    assert not [node for node in found if "Sort" in node["Node Type"]]
    [scan] = [node for node in found if node.get("Index Name") == "cache_usage_org_hour_pkey"]
    assert (scan["Node Type"], scan["Scan Direction"]) == ("Index Scan", "Backward")


# ------------------------------------------------------------------------------------------- the size of the sums


MOST = 2**53 - 1
"""The largest count of an item (`contracts/common.json#/$defs/count`)."""


@pytest.mark.parametrize("before", [0, 1, 2**63 - 1, 10**30], ids=["count", "above-2^53", "above-2^63", "any"])
def test_a_sum_has_no_largest_value_and_never_fails_a_push(meter: Meter, before: int) -> None:
    """The largest counts an item may name are added to what the sums hold already: the item is taken with its billing,
    the sums are exact, and both answers hold them by their contracts."""
    _task, session = meter.session("subscription")
    if before:
        stored(meter, HOUR, ("m-1", "lt5m", "no", "5m", *[before] * 5))
        meter.execute(
            f"INSERT INTO hub.cache_usage_session (session_id, gap, changed, ttl, {_COUNTS})"
            " VALUES (%s, 'lt5m', 'no', '5m', %s, %s, %s, %s, %s)",
            *(session, *[before] * 5),
        )
    row = measured("lt5m", False, "5m", *[MOST] * 5)
    assert meter.status("usage", body_of(session, row, model="m-1")) == ("ok", None)
    assert meter.rows(TOKENS, session) == [(1, 5, 3)]  # what the item counts, as without the measurement
    total = before + MOST
    assert session_cache(meter.scene.reader, session)["rows"] == [shown("lt5m", False, "5m", *[total] * 5)]
    answer = org_cache(meter.scene.reader, meter.desk.org, since=SINCE, until="2026-11-21T12:00:00.100Z")
    assert answer["rows"] == [shown("lt5m", False, "5m", *[total] * 5, model="m-1")]


# ------------------------------------------------------------------------------------------ the need of a push


class RequestBefore(BaseModel):
    """`agent_hub.outbox.bodies.OutboxRequest` as it was before `cache`: `needs` knows `ticks` alone."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    needs: list[Literal["ticks"]] = Field(default=[], min_length=1, max_length=1)
    items: list[RawItem] = Field(min_length=1, max_length=500)
    ahead: bool = False


def test_a_hub_from_before_the_measurement_refuses_the_whole_push() -> None:
    """The old request form behind the hub's own error handlers: a push that names `cache`, alone or with `ticks`, never
    reaches the route, so no item has a receipt; without the name it does."""
    app, reached = FastAPI(), list[int]()
    handlers.install(app)

    @app.post("/v1/device/outbox")
    def outbox(body: RequestBefore) -> None:
        reached.append(len(body.items))

    client = TestClient(app)
    session = new_id()
    usage = item(1, "usage", body_of(session, measured("lt5m", False, "5m", 1, 1, 1, 1, 0), model="m-1"))
    for needs in (["cache"], ["cache", "ticks"]):
        answer = client.post("/v1/device/outbox", json={"items": [usage], "needs": needs})
        assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    assert reached == []
    plain = item(1, "usage", body_of(session, model="m-1"))
    for named in ({}, {"needs": ["ticks"]}):
        assert client.post("/v1/device/outbox", json={"items": [plain], **named}).status_code == 200
    assert reached == [1, 1]


@pytest.mark.parametrize("needs", [["cache"], ["cache", "ticks"]], ids=["alone", "with-ticks"])
def test_the_hub_takes_a_push_that_needs_the_measurement(meter: Meter, needs: list[str]) -> None:
    _task, session = meter.session("subscription")
    device = meter.outbox.device
    sent = item(meter.next_seq(device), "usage", body_of(session, measured("lt5m", False, "5m", 1, 2, 3, 3, 0)))
    client = meter.outbox.fleet.client(device)
    for named, status in (({"needs": needs}, "ok"), ({}, "replayed")):  # the need is no part of the item
        meter.hub.clock.advance(0.3)
        answer = client.post("/v1/device/outbox", json={"items": [sent], **named})
        assert answer.status_code == 200, answer.text
        assert [result["status"] for result in answer.json()["results"]] == [status]
    assert kept(meter, session) == {("lt5m", "no", "5m"): (1, 2, 3, 3, 0)}


def test_a_person_who_is_no_member_reads_no_workspace(meter: Meter, week: None) -> None:
    for org in (meter.desk.org, new_id(), "not-an-id"):
        response = meter.scene.stranger.browser.get(f"/v1/orgs/{org}/usage/cache?{urlencode({'since': SINCE})}")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"}), org


NOW = datetime(2026, 11, 21, 12, 0, 0, 123000, tzinfo=UTC)


@pytest.mark.parametrize(
    ("since", "until", "span"),
    [
        ("2026-11-21T08:30:00.000Z", None, (datetime(2026, 11, 21, 8, 30, tzinfo=UTC), NOW)),
        # exactly seven days
        ("2026-11-14T12:00:00.123Z", None, (datetime(2026, 11, 14, 12, 0, 0, 123000, tzinfo=UTC), NOW)),
        (
            "2026-11-01T00:00:00.000Z",
            "2026-11-08T00:00:00.000Z",
            (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 8, tzinfo=UTC)),
        ),
    ],
)
def test_the_span_of_a_request(since: str, until: str | None, span: tuple[datetime, datetime]) -> None:
    found = period({"since": since, "until": until}, NOW, since_required=True, max_span=cache.SPAN)
    assert (found.since, found.until) == span


@pytest.mark.parametrize(
    ("since", "until", "pointer"),
    [
        (None, None, "/since"),
        (None, "2026-11-21T09:00:00.000Z", "/since"),
        ("2026-11-21", None, "/since"),
        ("2026-11-21T10:00:00Z", None, "/since"),
        ("2026-11-21T10:00:00.000Z", "soon", "/until"),
        ("2026-11-21T10:00:00.000Z", "2026-11-21T09:00:00.000Z", "/since"),  # it ends before it begins
        ("2026-11-21T10:00:00.000Z", "2026-11-21T10:00:00.000Z", "/since"),  # an empty span
        ("2026-11-21T12:00:00.124Z", None, "/since"),  # it begins after now
        ("2026-11-14T12:00:00.122Z", None, "/since"),  # a millisecond more than seven days
        ("2026-11-01T00:00:00.000Z", "2026-11-08T00:00:00.001Z", "/since"),
    ],
)
def test_a_span_outside_the_bound_is_refused(since: str | None, until: str | None, pointer: str) -> None:
    """The query the contract refuses (the test client checks requests against it) is refused by the hub too."""
    with pytest.raises(HubError) as refused:
        period({"since": since, "until": until}, NOW, since_required=True, max_span=cache.SPAN)
    assert refused.value.code == "request_invalid"
    assert refused.value.detail == {"pointers": [pointer]}


def test_a_span_of_more_than_seven_days_is_refused_by_the_route(meter: Meter) -> None:
    query = urlencode({"since": "2026-11-01T00:00:00.000Z", "until": "2026-11-08T00:00:00.001Z"})
    response = meter.scene.reader.browser.get(f"/v1/orgs/{meter.desk.org}/usage/cache?{query}")
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"
