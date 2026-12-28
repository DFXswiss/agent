"""U-HUB-costs-periods (03-api.md section 4.11b): the span and the buckets of a cost monitoring read - the periods,
the widening to the hour, the limits (92 days, hour buckets up to 7 days), the days of a time zone (a half-hour offset,
a clock change) - and that a cost lands in the bucket of its hour."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from agent_hub.costs import periods, record
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.costs.support import Costs

NOW = datetime(2026, 11, 21, 12, 0, 0, 123000, tzinfo=UTC)


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def span(**params: str | None) -> periods.Span:
    values: dict[str, str | None] = {"period": None, "start": None, "end": None, "bucket": None, "tz": None}
    values.update(params)
    return periods.span(now=NOW, **values)


def test_today_by_default_in_hours_of_utc() -> None:
    found = span()
    assert (found.period, found.start, found.end, found.bucket, found.zone_name) == (
        "today",
        _at("2026-11-21T00:00:00Z"),
        NOW,
        "hour",
        "UTC",
    )
    assert found.edges == tuple(_at("2026-11-21T00:00:00Z") + timedelta(hours=hour) for hour in range(13))


def test_today_of_a_zone_with_a_half_hour_offset_is_exactly_its_day() -> None:
    """17:30 in Kolkata: the day began at 18:30 UTC of the day before. The hour from 18:00 UTC starts on the 20th
    there and belongs to it, so today starts with the hour from 19:00 UTC (review 2): one day bucket, today's."""
    found = span(tz="Asia/Kolkata")
    assert (found.start, found.end) == (_at("2026-11-20T19:00:00Z"), NOW)
    assert (found.edges[0], found.edges[-1], len(found.edges)) == (
        _at("2026-11-20T19:00:00Z"),
        _at("2026-11-21T12:00:00Z"),
        18,
    )
    assert found.zone == ZoneInfo("Asia/Kolkata")
    by_day = span(tz="Asia/Kolkata", bucket="day")
    assert (by_day.start, by_day.edges) == (_at("2026-11-20T19:00:00Z"), (_at("2026-11-20T18:30:00Z"),))
    # in the first half hour of the day there is no hour of today yet: an empty span with today's one bucket
    early = periods.span(
        now=_at("2026-11-20T18:45:00Z"), period=None, start=None, end=None, bucket="day", tz="Asia/Kolkata"
    )
    assert (early.start, early.end, early.edges) == (
        _at("2026-11-20T19:00:00Z"),
        _at("2026-11-20T19:00:00Z"),
        (_at("2026-11-20T18:30:00Z"),),
    )
    # a zone whose midnight is a whole UTC hour starts at its midnight
    assert span(tz="Europe/Zurich").start == _at("2026-11-20T23:00:00Z")


def test_the_rolling_periods_count_in_days() -> None:
    week = span(period="7d")
    assert (week.start, week.end, week.bucket) == (_at("2026-11-14T12:00:00Z"), NOW, "day")
    assert week.edges == tuple(_at("2026-11-14T00:00:00Z") + timedelta(days=day) for day in range(8))
    assert len(span(period="7d", bucket="hour").edges) == 7 * 24 + 1  # exactly 7 days may go by the hour
    month = span(period="30d")
    assert (month.start, len(month.edges)) == (_at("2026-10-22T12:00:00Z"), 31)


def test_a_range_its_default_end_and_its_limits() -> None:
    found = span(period="range", start="2026-11-20T10:30:00.000Z")
    assert (found.start, found.end, found.bucket) == (_at("2026-11-20T10:00:00Z"), NOW, "day")
    longest = span(period="range", start="2026-08-21T00:00:00.000Z", end="2026-11-21T00:00:00.000Z")
    assert len(longest.edges) == 92  # its last hour starts on 20 November
    empty = span(period="range", start="2026-11-20T10:30:00.000Z", end="2026-11-20T10:30:00.000Z", bucket="hour")
    assert empty.edges == (_at("2026-11-20T10:00:00Z"),)  # the bucket that holds `from`
    with pytest.raises(HubError) as refused:
        span(period="range", start="2026-08-20T23:59:59.999Z", end="2026-11-21T00:00:00.000Z")
    assert refused.value.detail == {"pointers": ["/to"]}


@pytest.mark.parametrize(
    ("limit", "bucket", "pointer"),
    [(periods.SPAN_MAX, "day", "/to"), (periods.HOUR_SPAN_MAX, "hour", "/bucket")],
)
def test_the_named_span_of_every_accepted_one_is_accepted_and_the_same(
    limit: timedelta, bucket: str, pointer: str
) -> None:
    """The next page of a list asks for the span the answer named, which may be up to an hour longer than the limit: it
    is the same span, so no hour is summed that the first one did not sum. A longer one is refused as before."""

    def ask(start: datetime, end: datetime) -> periods.Span:
        return span(period="range", start=format_time(start), end=format_time(end), bucket=bucket)

    hour = _at("2026-08-01T10:00:00Z")
    millisecond = timedelta(milliseconds=1)
    for late in (0 * millisecond, millisecond, timedelta(minutes=30), periods.HOUR - millisecond):
        first = ask(hour + late, hour + late + limit)
        assert (first.start, first.end) == (hour, hour + late + limit)
        assert ask(first.start, first.end) == first
    for start, end in (
        (hour, hour + limit + periods.HOUR),
        (hour + millisecond, hour + limit + 2 * millisecond),
        (hour + timedelta(minutes=30), hour + limit + timedelta(minutes=45)),
        (hour - periods.HOUR, hour + limit + timedelta(minutes=30)),
    ):
        with pytest.raises(HubError) as refused:
            ask(start, end)
        assert refused.value.detail == {"pointers": [pointer]}


def test_the_named_span_of_a_rolling_week_by_the_hour_is_accepted() -> None:
    week = span(period="7d", bucket="hour")
    again = span(period="range", start=format_time(week.start), end=format_time(week.end), bucket="hour")
    assert again == replace(week, period="range")


def test_the_days_of_a_half_hour_zone_and_of_a_clock_change() -> None:
    kolkata = span(period="range", start="2026-11-20T00:00:00.000Z", end="2026-11-22T00:00:00.000Z", tz="Asia/Kolkata")
    assert kolkata.edges == (
        _at("2026-11-19T18:30:00Z"),
        _at("2026-11-20T18:30:00Z"),
        _at("2026-11-21T18:30:00Z"),
    )
    zurich = span(period="range", start="2026-10-24T00:00:00.000Z", end="2026-10-27T00:00:00.000Z", tz="Europe/Zurich")
    assert zurich.edges == (
        _at("2026-10-23T22:00:00Z"),
        _at("2026-10-24T22:00:00Z"),  # the 25th has 25 hours
        _at("2026-10-25T23:00:00Z"),
        _at("2026-10-26T23:00:00Z"),
    )
    # a span that starts on the evening before in the caller's zone: its first day is that day, not the UTC one
    new_york = span(
        period="range", start="2026-11-20T02:00:00.000Z", end="2026-11-21T02:00:00.000Z", tz="America/New_York"
    )
    assert new_york.edges == (_at("2026-11-19T05:00:00Z"), _at("2026-11-20T05:00:00Z"))


def test_the_start_of_an_hour() -> None:
    assert periods.hour_of(_at("2026-11-21T10:59:59.999Z")) == _at("2026-11-21T10:00:00Z")
    assert periods.hour_of(_at("2026-11-21T11:00:00Z")) == _at("2026-11-21T11:00:00Z")
    assert periods.hour_of(datetime(1969, 12, 31, 23, 30, tzinfo=UTC)) == datetime(1969, 12, 31, 23, tzinfo=UTC)


def test_a_cost_lands_in_the_bucket_of_its_hour(bill: Bill) -> None:
    """Rows and a charge at the edges of the span and of the days of a half-hour zone (ADR-1010: a day holds the hours
    whose start lies in it; a charge belongs to the hour it was booked in)."""
    costs = Costs(bill)
    _task, session = costs.session()
    with costs.hub.pool.connection() as connection, connection.transaction():
        for hour, value in (
            ("2026-11-14T11:00:00Z", 1),  # before the span of 7d (it starts at 12:00)
            ("2026-11-14T12:00:00Z", 2),  # the first hour of the span
            ("2026-11-20T18:00:00Z", 4),  # 23:30 in Kolkata: still the 20th
            ("2026-11-20T19:00:00Z", 8),  # 00:30 in Kolkata: the 21st
            ("2026-11-21T12:00:00Z", 16),  # the hour of now: in the span
        ):
            record.add(connection, session, _at(hour), "tokens", 1, value=value)
    # 00:15 in Kolkata, but its UTC hour starts at 23:30 there: a charge counts by the start of its UTC hour
    costs.charge_tokens(session, 32, at=_at("2026-11-20T18:45:00Z"))
    kolkata = costs.overview(period="7d", tz="Asia/Kolkata", bucket="day")
    assert kolkata["totals"]["computed"]["tokens_micro_usd"] == 30
    days = dict(zip(kolkata["series"]["buckets"], kolkata["series"]["computed"]["tokens"], strict=True))
    assert days["2026-11-13T18:30:00.000Z"] == 2  # 14 Nov 17:30 local
    assert days["2026-11-19T18:30:00.000Z"] == 4
    assert days["2026-11-20T18:30:00.000Z"] == 8 + 16
    real = dict(zip(kolkata["series"]["buckets"], kolkata["series"]["real"]["tokens"], strict=True))
    assert real["2026-11-19T18:30:00.000Z"] == 32  # the day of its 18:00 hour row, not the one from 18:30 UTC on
    assert real["2026-11-20T18:30:00.000Z"] == 0
    assert kolkata["time_zone"] == "Asia/Kolkata"
    hours = costs.overview(period="range", **{"from": "2026-11-20T18:30:00.000Z", "to": "2026-11-20T20:00:00.000Z"})
    assert hours["from"] == "2026-11-20T18:00:00.000Z"
    assert (hours["bucket"], hours["series"]["computed"]["tokens"]) == ("day", [12])
    by_hour = costs.overview(period="range", bucket="hour", **{"from": "2026-11-20T18:00:00.000Z"})
    assert by_hour["series"]["computed"]["tokens"][:2] == [4, 8]
    assert by_hour["series"]["computed"]["tokens"][-1] == 16
