"""U-HUB-usage (token use per hour, SUB-HOURS): `GET /v1/me/subscriptions/usage/hours` answers per hour of a span the
tokens the usage overview counts - every use of the caller's own subscriptions and the caller's own use of other
owners' subscriptions, nothing else -, every hour of the span also without use, its sum equal to the overview's for the
same span, hours that begin at the viewer's minute after the full UTC hour, and refuses a malformed span."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import hours
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.usage.support import Meter

DAY = datetime(2026, 11, 21, tzinfo=UTC)  # the day of the fixed clock (2026-11-21T12:00:00.123Z)


def _at(hour: int, minute: int = 0) -> datetime:
    return DAY + timedelta(hours=hour, minutes=minute)


def _record(meter: Meter, owner: Actor) -> str:
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, %s, false)",
        record,
        owner.id,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
    )
    return record


def _use(meter: Meter, record: str, *, owner: Actor, person: Actor, slot: datetime, tokens: int) -> None:
    """A row of `hub.subscription_usage` (as `agent_hub.subscriptions.outbox` writes it) whose four token counts add
    up to `tokens`."""
    meter.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
        " VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s)",
        record,
        owner.id,
        person.id,
        meter.desk.org,
        new_id(),
        slot,
        tokens - 3,
        1,
        1,
        1,
    )


def _get(actor: Actor, path: str, **query: str) -> Any:
    response = actor.browser.get(f"{path}?{urlencode(query)}")
    assert response.status_code == 200, response.text
    return response.json()


def _hours(actor: Actor, **query: str) -> list[tuple[str, int]]:
    answer = _get(actor, "/v1/me/subscriptions/usage/hours", **query)
    return [(item["start"], item["tokens"]) for item in answer["hours"]]


def _overview(actor: Actor, since: datetime, until: datetime) -> int:
    """The tokens the usage overview counts for the span: the totals of the own subscriptions and the caller's row on
    the others."""
    answer = _get(
        actor,
        "/v1/me/subscriptions/usage",
        period="range",
        since=format_time(since),
        until=format_time(until),
    )
    found = 0
    for entry in answer["subscriptions"]:
        found += entry["total"]["tokens"] if entry["own"] else sum(person["tokens"] for person in entry["people"])
    return found


@pytest.fixture
def scene(meter: Meter) -> dict[str, Any]:
    """The writer's subscription used by the writer and the reader, the reader's used by both, a stranger's used only
    by the stranger; and a row before and after the span of the tests."""
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    mine, theirs, other = _record(meter, writer), _record(meter, reader), _record(meter, stranger)
    for record, owner, person, slot, tokens in (
        (mine, writer, writer, _at(7, 55), 5000),  # before the span
        (mine, writer, writer, _at(9, 5), 1000),
        (mine, writer, writer, _at(9, 5), 100),  # another session in the same slot
        (mine, writer, reader, _at(9, 55), 200),  # everybody's use of an own subscription counts
        (theirs, reader, writer, _at(10, 10), 7),  # the writer's own use of another owner's subscription
        (theirs, reader, reader, _at(10, 15), 9),  # not the writer's: another owner, another person
        (other, stranger, stranger, _at(10, 20), 13),  # neither the writer's subscription nor use
        (mine, writer, writer, _at(11, 25), 50),
        (mine, writer, writer, _at(11, 30), 70),
        (mine, writer, writer, _at(12, 0), 4),  # the slot that holds now
    ):
        _use(meter, record, owner=owner, person=person, slot=slot, tokens=tokens)
    return {"writer": writer, "reader": reader, "stranger": stranger}


def test_every_hour_of_the_span_with_the_tokens_the_overview_counts(meter: Meter, scene: dict[str, Any]) -> None:
    writer = scene["writer"]
    since, until = _at(8), _at(12)
    answer = _get(writer, "/v1/me/subscriptions/usage/hours", since=format_time(since), until=format_time(until))
    assert (answer["since"], answer["until"], answer["minute"]) == (format_time(since), format_time(until), 0)
    # the hour without use is listed with 0, the reader's own use of the reader's subscription and the stranger's
    # use are not the writer's
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(8)), 0),
        (format_time(_at(9)), 1300),
        (format_time(_at(10)), 7),
        (format_time(_at(11)), 120),
    ]
    assert sum(item["tokens"] for item in answer["hours"]) == _overview(writer, since, until) == 1427
    assert audit_rows(meter.desk, "read.me.subscriptions.usage.hours")


def test_the_reader_sees_the_own_subscription_and_the_own_use_of_others(meter: Meter, scene: dict[str, Any]) -> None:
    reader = scene["reader"]
    since, until = _at(8), _at(12)
    found = _hours(reader, since=format_time(since), until=format_time(until))
    # the reader's use of the writer's subscription, the writer's and the reader's use of the reader's own
    assert found == [
        (format_time(_at(8)), 0),
        (format_time(_at(9)), 200),
        (format_time(_at(10)), 16),
        (format_time(_at(11)), 0),
    ]
    assert sum(tokens for _start, tokens in found) == _overview(reader, since, until)
    # an hour in which nothing of the stranger's counts (the stranger's own use is later): 0
    assert _hours(scene["stranger"], since=format_time(_at(9)), until=format_time(_at(10))) == [
        (format_time(_at(9)), 0)
    ]


def test_the_span_starts_with_the_hour_that_holds_since_and_ends_before_until(
    meter: Meter, scene: dict[str, Any]
) -> None:
    writer = scene["writer"]
    # `since` within an hour: the whole hour counts (its start is the answer's `since`); `until` within an hour: only
    # the slots before it
    answer = _get(
        writer, "/v1/me/subscriptions/usage/hours", since=format_time(_at(9, 40)), until=format_time(_at(11, 30))
    )
    assert answer["since"] == format_time(_at(9))
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(9)), 1300),
        (format_time(_at(10)), 7),
        (format_time(_at(11)), 50),
    ]
    assert sum(item["tokens"] for item in answer["hours"]) == _overview(writer, _at(9), _at(11, 30))
    # `until` defaults to now: the hour that holds now is listed with the slots before it
    now = meter.hub.clock()
    answer = _get(writer, "/v1/me/subscriptions/usage/hours", since=format_time(_at(11)))
    assert answer["until"] == format_time(now)
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(11)), 120),
        (format_time(_at(12)), 4),
    ]


def test_the_hours_begin_at_the_minute_of_the_viewer(meter: Meter, scene: dict[str, Any]) -> None:
    writer = scene["writer"]
    # a zone at UTC+05:30: its hours begin half past the full UTC hour
    answer = _get(
        writer,
        "/v1/me/subscriptions/usage/hours",
        since=format_time(_at(9, 10)),
        until=format_time(_at(11, 30)),
        minute="30",
    )
    assert (answer["since"], answer["minute"]) == (format_time(_at(8, 30)), 30)
    assert [(item["start"], item["tokens"]) for item in answer["hours"]] == [
        (format_time(_at(8, 30)), 1100),
        (format_time(_at(9, 30)), 207),
        (format_time(_at(10, 30)), 50),
    ]
    assert sum(item["tokens"] for item in answer["hours"]) == _overview(writer, _at(8, 30), _at(11, 30))


def test_the_start_of_an_hour() -> None:
    assert hours.hour_of(datetime(2026, 12, 1, 13, 37, 42, 5, tzinfo=UTC), 0) == datetime(2026, 12, 1, 13, tzinfo=UTC)
    assert hours.hour_of(datetime(2026, 12, 1, 13, 37, tzinfo=UTC), 45) == datetime(2026, 12, 1, 12, 45, tzinfo=UTC)
    assert hours.hour_of(datetime(2026, 12, 1, 13, 45, tzinfo=UTC), 45) == datetime(2026, 12, 1, 13, 45, tzinfo=UTC)


@pytest.mark.parametrize(
    ("since", "until", "minute", "pointer"),
    [
        (None, None, None, "/since"),
        ("2026-11-21T10:00:00.000Z", "2026-11-21T09:00:00.000Z", None, "/since"),
        ("2026-01-01T00:00:00.000Z", "2026-11-01T00:00:00.000Z", None, "/since"),
        ("2026-11-21T10:00:00.000Z", None, "7", "/minute"),
        ("2026-11-21T10:00:00.000Z", None, "05", "/minute"),
        ("2026-11-21T10:00:00.000Z", None, "60", "/minute"),
        ("2026-11-21T10:00:00.000Z", None, "", "/minute"),
    ],
)
def test_a_malformed_span_is_refused(since: str | None, until: str | None, minute: str | None, pointer: str) -> None:
    """The query the contract refuses (the test client checks requests against it) is refused by the hub too."""
    with pytest.raises(HubError) as refused:
        hours.checked(since, until, minute, datetime(2026, 11, 21, 12, tzinfo=UTC))
    assert refused.value.code == "request_invalid"
    assert refused.value.detail == {"pointers": [pointer]}


def test_the_longest_span_stays_within_the_contract() -> None:
    now = datetime(2026, 11, 21, 12, tzinfo=UTC)
    query = hours.checked(format_time(now - timedelta(days=92)), None, "55", now)
    assert query.since == datetime(2026, 8, 21, 11, 55, tzinfo=UTC)
    assert query.minute == 55
    # every hour that begins before the end: 92 days and the part of an hour before `since`
    assert -(-(query.until - query.since) // hours.HOUR) == 92 * 24 + 1 <= 2210
