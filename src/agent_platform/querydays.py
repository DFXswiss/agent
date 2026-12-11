"""The reader's day in the agent tool (ADR-906 section 12, invariant 15; work package WM-10): the twin of the hub's
`agent_hub.tasks.days`, which the tool cannot import. Both are tested against the shared vectors
`contracts/vectors/query/days.json`.

The hub computes every day-dependent value for the time zone a request names (`tz`). The one exception is the part of
a query a client evaluates itself: there the client makes every day-dependent comparison - a function of the reader's
day and a time compared with a day alike - for the same time zone it sends to the hub. That is what this module is
for; nothing else in the tool computes a day.

- `machine_zone()`: the IANA name of the time zone of the machine the tool runs on - the tool has no reader's browser,
  so "the reader's zone" is the machine's (ADR-906 section 6). It is read from `TZ`, else from where `/etc/localtime`
  points, else from `/etc/timezone`; a machine that names none of them works in `UTC`, and every answer of a query
  names the zone that was used.
- `zone_of(name)`: the zone of an IANA name, None for a name out of form or one the zone database does not hold.
- `day_start`, `shifted`, `start_of`, `end_of`: the rule of days, as in the hub's module.
"""

from __future__ import annotations

import contextlib
import os
import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

ZONE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+-]{0,31}(/[A-Za-z0-9_+-]{1,32}){0,3}")
DURATION_RE = re.compile(r"([+-]?)([0-9]{1,5})([dwhm])")
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
DAY_MIN, DAY_MAX = date(1900, 1, 1), date(2999, 12, 31)
"""The calendar days a query names: every one of them has its instants in every time zone."""
DAY, WEEK = "day", "week"
UTC_NAME = "UTC"
LOCALTIME = Path("/etc/localtime")
TIMEZONE = Path("/etc/timezone")
_STEPS = {"d": timedelta(days=1), "w": timedelta(weeks=1), "h": timedelta(hours=1), "m": timedelta(minutes=1)}
_CALENDAR = frozenset({"d", "w"})


def zone_of(name: str) -> tzinfo | None:
    """The zone of an IANA name, None for a name out of form or one the zone database does not hold."""
    if ZONE_RE.fullmatch(name) is None:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, OSError, ValueError):
        return None


def _named() -> list[str]:
    """The names the machine gives its time zone, the most specific first."""
    found = [os.environ.get("TZ", "").lstrip(":")]
    try:
        target = os.readlink(LOCALTIME)
    except OSError:
        target = ""
    if "zoneinfo/" in target:
        found.append(target.split("zoneinfo/", 1)[1])
    with contextlib.suppress(OSError, UnicodeDecodeError):
        found.append(TIMEZONE.read_text(encoding="utf-8").strip())
    return found


def machine_zone() -> str:
    """The IANA name of the machine's time zone (module docstring), `UTC` when the machine names none."""
    return next((name for name in _named() if name and zone_of(name) is not None), UTC_NAME)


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
    """The first instant of the calendar day in the zone, as a UTC time: a day whose midnight does not exist there
    (a clock change at midnight) starts at the first instant after the gap."""
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)


def parse_duration(text: str) -> tuple[int, str] | None:
    """`(amount, unit)` of a duration (`-7d` is `(-7, "d")`), None for a text out of form."""
    found = DURATION_RE.fullmatch(text)
    if found is None:
        return None
    sign, digits, unit = found.groups()
    return (-int(digits) if sign == "-" else int(digits)), unit


def shifted(now: datetime, zone: tzinfo, duration: tuple[int, str]) -> datetime:
    """`now` moved by the duration, as a UTC time: days and weeks move the wall clock of the zone (the same local
    time on another day), hours and minutes the instant."""
    amount, unit = duration
    step = _STEPS[unit] * amount
    if unit in _CALENDAR:
        return (now.astimezone(zone).replace(tzinfo=None) + step).replace(tzinfo=zone).astimezone(UTC)
    return now.astimezone(UTC) + step


def _first_day(unit: str, now: datetime, zone: tzinfo) -> date:
    today = now.astimezone(zone).date()
    return today if unit == DAY else today - timedelta(days=today.weekday())


def start_of(unit: str, now: datetime, zone: tzinfo) -> datetime:
    """The first instant of the reader's day or week (Monday to Sunday) that holds `now`."""
    return day_start(_first_day(unit, now, zone), zone)


def end_of(unit: str, now: datetime, zone: tzinfo) -> datetime:
    """The first instant after the reader's day or week that holds `now` (exclusive)."""
    return day_start(_first_day(unit, now, zone) + timedelta(days=1 if unit == DAY else 7), zone)
