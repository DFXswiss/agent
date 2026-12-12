"""The time zone of a request and the reader's day (ADR-906 section 12, invariant 15; work package WM-10).

A figure or state that depends on a day is computed for the time zone the reader's request names: the query parameter
`tz` - `UTC` or the name of a zone of a region of the zone database (`Europe/Zurich`, `Etc/GMT+2`; `ZONE_RE`, and
the zone database must list it) -, and UTC when the request names none. `zone_of` reads the parameter; the
functions below are the one rule of days that every day-dependent value of the hub uses:

- `day_start(day, zone)`: the first instant of the calendar day `day` in `zone`. A day whose midnight does not exist
  there (a clock change at midnight) starts at the first instant after the gap.
- `shifted(now, zone, duration)`: `now` moved by a duration of the query language (`-7d`, `+2w`, `3h`, `30m`): days
  and weeks move the wall clock of `zone` (the same local time on another day), hours and minutes the instant.
- `start_of(unit, now, zone)` and `end_of(unit, now, zone)`: the first instant of the reader's day or week (Monday to
  Sunday) that holds `now`, and the first instant after it - an end is exclusive, so "until the end of today" is
  `< endOfDay()`.

The agent tool has the twin of this module (`agent_platform.querydays`); both are tested against the shared vectors
`contracts/vectors/query/days.json`, which the web client's implementation (WM-11) reads as well.
"""

from __future__ import annotations

import functools
import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, available_timezones

from agent_hub.errors import HubError

UTC_NAME = "UTC"
REGIONS = ("Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific")
"""The regions of the zone database whose zones are the places of the world, and `Etc` below, its fixed offsets."""
ZONE_RE = re.compile(rf"({'|'.join((*REGIONS, 'Etc'))})(/[A-Za-z0-9_+-]{{1,32}}){{1,2}}")
"""The form of a zone name a request may give besides `UTC`: a region of `REGIONS` or `Etc`, then one or two parts.
Everything else the zone database holds is no name of a reader's zone: `localtime` and `posixrules` (the zone of the
machine the hub runs on), `Factory`, the directories `posix` and `right`, old names without a region, and paths."""
INSTANT_RE = re.compile(
    r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z"
)
"""An instant in the time form of the API (`contracts/common.json#/$defs/time`)."""
DURATION_RE = re.compile(r"([+-]?)([0-9]{1,5})([dwhm])")
"""A duration of the query language (`duration` of the grammar), at most five digits: now moved by it stays a
time the hub can hold."""
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
DAY_MIN, DAY_MAX = date(1900, 1, 1), date(2999, 12, 31)
"""The calendar days a query names: every one of them has its instants in every time zone."""
INSTANT_MIN = datetime(1900, 1, 1, tzinfo=UTC)
INSTANT_MAX = datetime(2999, 12, 31, 23, 59, 59, 999000, tzinfo=UTC)
"""The instants a query names, the years of its days: each has the end of its millisecond, and its day in every
time zone is a day a time can hold."""
DAY, WEEK = "day", "week"
UNITS = (DAY, WEEK)
_STEPS = {"d": timedelta(days=1), "w": timedelta(weeks=1), "h": timedelta(hours=1), "m": timedelta(minutes=1)}
_CALENDAR = frozenset({"d", "w"})


def zone_of(name: str | None, pointer: str = "/tz") -> tzinfo:
    """The time zone of a request: UTC without a name and for `UTC`, else the zone of a region's name (`ZONE_RE`;
    `400 request_invalid` with the pointer for a name of another form or one the zone database does not list)."""
    if name is None or name == UTC_NAME:
        return UTC
    if ZONE_RE.fullmatch(name) is None or name not in zone_names():
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    try:
        return ZoneInfo(name)
    except (KeyError, OSError, ValueError):
        # a listed name whose file cannot be read as a zone
        raise HubError("request_invalid", detail={"pointers": [pointer]}) from None


@functools.cache
def zone_names() -> frozenset[str]:
    """The names the zone database lists (`zoneinfo.available_timezones`), read once per process - at the build
    of the app (`agent_hub.app.create_app`), because the first reading walks the directory of the zone database.
    A name is asked against this list, never against the file system alone: a file system that ignores case would
    load `Europe/zurich`, and one hub or client would take a name another refuses."""
    return frozenset(available_timezones())


def parse_instant(text: str) -> datetime | None:
    """The instant of a text in the API's time form between `INSTANT_MIN` and `INSTANT_MAX`, None for any other
    text: one out of form, one that names no instant of the calendar (`2026-02-31T…`) and one outside the years of
    a query's days. Whatever is computed from an accepted instant exists - the end of its millisecond, its day in
    every zone."""
    if INSTANT_RE.fullmatch(text) is None:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if INSTANT_MIN <= found <= INSTANT_MAX else None


def parse_day(text: str) -> date | None:
    """The calendar day of `YYYY-MM-DD` between `DAY_MIN` and `DAY_MAX`, None for any other text: a day outside
    them has no first instant in every zone."""
    if DAY_RE.fullmatch(text) is None:
        return None
    try:
        found = date.fromisoformat(text)
    except ValueError:
        return None
    return found if DAY_MIN <= found <= DAY_MAX else None


def day_start(day: date, zone: tzinfo) -> datetime:
    """The first instant of the calendar day in the zone, as a UTC time (module docstring)."""
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)


def parse_duration(text: str) -> tuple[int, str] | None:
    """`(amount, unit)` of a duration (`-7d` is `(-7, "d")`), None for a text out of form."""
    found = DURATION_RE.fullmatch(text)
    if found is None:
        return None
    sign, digits, unit = found.groups()
    return (-int(digits) if sign == "-" else int(digits)), unit


def shifted(now: datetime, zone: tzinfo, duration: tuple[int, str]) -> datetime:
    """`now` moved by the duration (module docstring), as a UTC time."""
    amount, unit = duration
    step = _STEPS[unit] * amount
    if unit in _CALENDAR:
        # the wall clock of the zone moves: the same local time on another day
        return (now.astimezone(zone).replace(tzinfo=None) + step).replace(tzinfo=zone).astimezone(UTC)
    return now.astimezone(UTC) + step


def _first_day(unit: str, now: datetime, zone: tzinfo) -> date:
    today = now.astimezone(zone).date()
    return today if unit == DAY else today - timedelta(days=today.weekday())


def start_of(unit: str, now: datetime, zone: tzinfo) -> datetime:
    """The first instant of the reader's day or week that holds `now`."""
    return day_start(_first_day(unit, now, zone), zone)


def end_of(unit: str, now: datetime, zone: tzinfo) -> datetime:
    """The first instant after the reader's day or week that holds `now` (exclusive)."""
    return day_start(_first_day(unit, now, zone) + timedelta(days=1 if unit == DAY else 7), zone)
