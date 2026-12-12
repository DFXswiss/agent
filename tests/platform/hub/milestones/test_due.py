"""The due time of a milestone's target (ADR-1049 section 3, `agent_hub.milestones.state.due_at`)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from agent_hub.errors import HubError
from agent_hub.milestones.state import due_at
from agent_hub.tasks.days import zone_of


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("day", "at", "zone", "expected"),
    [
        # without a time: the end of the target day, the first instant of the next one
        (date(2026, 12, 31), None, "UTC", "2027-01-01T00:00:00"),
        (date(2026, 12, 12), None, "Europe/Zurich", "2026-12-12T23:00:00"),
        (date(2026, 12, 12), None, "Asia/Tokyo", "2026-12-12T15:00:00"),
        (date(2026, 12, 12), None, "America/Los_Angeles", "2026-12-13T08:00:00"),
        # with a time: that local time on the day, east and west of UTC
        (date(2026, 12, 12), time(17, 0), "UTC", "2026-12-12T17:00:00"),
        (date(2026, 12, 12), time(17, 0), "Europe/Zurich", "2026-12-12T16:00:00"),
        (date(2026, 12, 12), time(9, 30), "Asia/Tokyo", "2026-12-12T00:30:00"),
        (date(2026, 12, 12), time(23, 59), "America/Los_Angeles", "2026-12-13T07:59:00"),
        # the day a clock is set back: the hour that occurs twice takes its first occurrence (summer time, +02:00)
        (date(2026, 10, 25), time(2, 30), "Europe/Zurich", "2026-10-25T00:30:00"),
        # the day a clock is set forward, without a time: the next midnight exists
        (date(2026, 3, 29), None, "Europe/Zurich", "2026-03-29T22:00:00"),
        # a zone whose clock jumps over midnight (the first Sunday of September in Chile): the end of the day before is
        # the instant of the jump, the first instant of the next day
        (date(2026, 9, 5), None, "America/Santiago", "2026-09-06T04:00:00"),
        # the bounds of the years a target takes
        (date(1900, 1, 1), None, "UTC", "1900-01-02T00:00:00"),
        (date(2999, 12, 31), None, "UTC", "3000-01-01T00:00:00"),
        (date(2999, 12, 31), time(23, 59, 59), "UTC", "2999-12-31T23:59:59"),
    ],
)
def test_the_due_time(day: date, at: time | None, zone: str, expected: str) -> None:
    assert due_at(day, at, zone_of(zone, "/target/zone")) == _utc(expected)


@pytest.mark.parametrize(
    ("day", "at", "zone"),
    [
        (date(2026, 3, 29), time(2, 30), "Europe/Zurich"),  # the hour a clock is set forward does not exist
        (date(2026, 3, 8), time(2, 0), "America/New_York"),
    ],
)
def test_a_local_time_that_does_not_exist_is_refused(day: date, at: time, zone: str) -> None:
    with pytest.raises(HubError) as refused:
        due_at(day, at, ZoneInfo(zone))
    assert refused.value.code == "request_invalid"
    assert refused.value.detail == {"pointers": ["/target/time"]}


@pytest.mark.parametrize("name", ["Mars/Olympus", "Europe/zurich", "localtime", "EST"])
def test_an_unknown_zone_name_is_refused_at_its_pointer(name: str) -> None:
    with pytest.raises(HubError) as refused:
        zone_of(name, "/target/zone")
    assert refused.value.detail == {"pointers": ["/target/zone"]}
