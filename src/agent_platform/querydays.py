"""The reader's day in the agent tool (ADR-906 section 12, invariant 15; work package WM-10): the twin of the hub's
`agent_hub.tasks.days`, which the tool cannot import. Both are tested against the shared vectors
`contracts/vectors/query/days.json`.

The hub computes every day-dependent value for the time zone a request names (`tz`). The one exception is the part of
a query a client evaluates itself: there the client makes every day-dependent comparison - a function of the reader's
day and a time compared with a day alike - for the same time zone it sends to the hub. That is what this module is
for; nothing else in the tool computes a day.

- `machine_zone()`: the name of the time zone of the machine the tool runs on, as the hub takes it (`UTC` or the
  name of a zone of a region of the zone database, `ZONE_RE`) - the tool has no reader's browser,
  so "the reader's zone" is the machine's (ADR-906 section 6). It is read from `TZ`, else from where `/etc/localtime`
  points, else from `/etc/timezone`; a machine that names none of them works in `UTC`, and every answer of a query
  names the zone that was used.
- `zone_of(name)`: the zone of `UTC` or of a region's zone name, None for a name of another form (`localtime`, an
  old name without a region, a path) or one the zone database does not list - the hub's rule for `tz`.
- `parse_instant(text)`: an instant of the calendar in the years of a query's days, as the hub takes it.
- `day_start`, `shifted`, `start_of`, `end_of`: the rule of days, as in the hub's module.
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones

UTC_NAME = "UTC"
REGIONS = ("Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific")
ZONE_RE = re.compile(rf"({'|'.join((*REGIONS, 'Etc'))})(/[A-Za-z0-9_+-]{{1,32}}){{1,2}}")
"""The form of a zone name besides `UTC`, the hub's rule (`agent_hub.tasks.days.ZONE_RE`): a region or `Etc`, then
one or two parts - never `localtime`, `posixrules`, `Factory`, `posix/…`, `right/…`, an old name without a region or
a path."""
DURATION_RE = re.compile(r"([+-]?)([0-9]{1,5})([dwhm])")
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
INSTANT_RE = re.compile(
    r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z"
)
"""An instant in the time form of the API."""
DAY_MIN, DAY_MAX = date(1900, 1, 1), date(2999, 12, 31)
"""The calendar days a query names: every one of them has its instants in every time zone."""
INSTANT_MIN = datetime(1900, 1, 1, tzinfo=UTC)
INSTANT_MAX = datetime(2999, 12, 31, 23, 59, 59, 999000, tzinfo=UTC)
"""The instants a query names, the years of its days (the hub's bounds)."""
DAY, WEEK = "day", "week"
LOCALTIME = Path("/etc/localtime")
TIMEZONE = Path("/etc/timezone")
_STEPS = {"d": timedelta(days=1), "w": timedelta(weeks=1), "h": timedelta(hours=1), "m": timedelta(minutes=1)}
_CALENDAR = frozenset({"d", "w"})


def zone_of(name: str) -> tzinfo | None:
    """The zone of `UTC` or of a region's name, None for a name of another form or one the zone database does not
    list - the names the hub takes as `tz`."""
    if name == UTC_NAME:
        return UTC
    if ZONE_RE.fullmatch(name) is None or name not in zone_names():
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, OSError, ValueError):
        return None  # a listed name whose file cannot be read as a zone


@functools.cache
def zone_names() -> frozenset[str]:
    """The names the zone database lists (`zoneinfo.available_timezones`), read once per process. A name is asked
    against this list, never against the file system alone: a file system that ignores case (macOS, Windows) would
    load `Europe/zurich`, which the hub refuses."""
    return frozenset(available_timezones())


def parse_instant(text: str) -> datetime | None:
    """The instant of a text in the API's time form between `INSTANT_MIN` and `INSTANT_MAX`, None for any other
    text: one out of form, one that names no instant of the calendar (`2026-02-31T…`) and one outside the years of
    a query's days - the hub's rule (`agent_hub.tasks.days.parse_instant`)."""
    if INSTANT_RE.fullmatch(text) is None:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if INSTANT_MIN <= found <= INSTANT_MAX else None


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
    """The name of the machine's time zone as the hub takes it (module docstring), `UTC` when the machine names
    none or names it in another way (an old name without a region)."""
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
