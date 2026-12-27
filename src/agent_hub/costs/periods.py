"""The span and the buckets of a cost monitoring read (ADR-1010 section 5, 03-api.md section 4.11b).

`span(...)` reads the period parameters of a request and answers the `Span` the hub sums:

- `period`: `today` (default) - from the start of the caller's day in `tz` (`agent_hub.tasks.days.start_of`) to now;
  `7d` / `30d` - now minus 7 / 30 days to now; `range` - `from` to `to` (`to` default now). `from` and `to` belong to
  `range` alone: with another period either is `400 request_invalid` with its pointer.
- A range at most `SPAN_MAX` (92 days) long, `to` not before `from` (`/to` otherwise).
- `bucket`: `hour` (the default for `today`) or `day` (the default else); `hour` only for a span of at most
  `HOUR_SPAN_MAX` (7 days, `/bucket` otherwise). Both limits measure the span as asked, before the widening below. A
  widened span, which the answer names in `from` and `to`, is accepted when it is asked again (`_longer`): the next page
  of a list asks for it.
- `tz`: `UTC` (default) or a zone name (`agent_hub.tasks.days.zone_of`, `/tz`).

The hub widens `from` down to the start of its UTC hour, the unit of `hub.cost_hour`, and sums the hours that start in
`[from, to)` and the charges booked in it. `today` is exactly the caller's day: in a zone whose midnight lies inside a
UTC hour (a half-hour offset) that hour starts on the day before, so today starts with the next whole hour instead
(and is empty until then) - one day bucket, today's. The buckets (`Span.edges`) are the starts of the hours of the
span, or the starts of the calendar days of `tz` that hold them (a day holds the hours whose start lies in it; a zone
with a half-hour offset shifts its days by that half hour). The span always has at least one bucket, also when it is
empty (`from` = `to`): the bucket that holds `from`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo

from agent_hub.errors import HubError
from agent_hub.tasks import days

PERIODS = ("today", "7d", "30d", "range")
BUCKETS = ("hour", "day")
HOUR = timedelta(hours=1)
SPAN_MAX = timedelta(days=92)
"""The longest span a read sums (03-api.md section 4.11b)."""
HOUR_SPAN_MAX = timedelta(days=7)
"""The longest span with hour buckets."""
_ROLLING = {"7d": timedelta(days=7), "30d": timedelta(days=30)}


@dataclass(frozen=True)
class Span:
    """What a read sums: `[start, end)` with `start` on a whole UTC hour, the buckets' starts (`edges`, ascending, the
    first at or before `start`), and the request's period, bucket and zone as the answer names them."""

    period: str
    start: datetime
    end: datetime
    bucket: str
    zone: tzinfo
    zone_name: str
    edges: tuple[datetime, ...]


def invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def hour_of(moment: datetime) -> datetime:
    """The start of the UTC hour that holds `moment`."""
    return datetime.fromtimestamp(math.floor(moment.timestamp() / 3600) * 3600, UTC)


def _instant(text: str, pointer: str) -> datetime:
    found = days.parse_instant(text)
    if found is None:
        raise invalid(pointer)
    return found


def _longer(first: datetime, last: datetime, most: timedelta) -> bool:
    """Whether `[first, last)` is longer than `most` and is not what the hub made of a span of exactly `most`: that one
    starts at the start of the hour that holds `last - most`. So nothing is summed that a span within the limit does not
    sum as well."""
    return last - first > most and first != hour_of(last - most)


def _bounds(period: str, start: str | None, end: str | None, now: datetime, zone: tzinfo) -> tuple[datetime, datetime]:
    if period != "range":
        for pointer, value in (("/from", start), ("/to", end)):
            if value is not None:
                raise invalid(pointer)
        if period == "today":
            return days.start_of(days.DAY, now, zone), now
        return now - _ROLLING[period], now
    if start is None:
        raise invalid("/from")
    first = _instant(start, "/from")
    last = now if end is None else _instant(end, "/to")
    if last < first or _longer(first, last, SPAN_MAX):
        raise invalid("/to")
    return first, last


def edges(start: datetime, end: datetime, bucket: str, zone: tzinfo) -> tuple[datetime, ...]:
    """The starts of the buckets of `[start, end)` (module docstring); `start` is a whole UTC hour."""
    hours = max(1, math.ceil((end - start) / HOUR))
    if bucket == "hour":
        return tuple(start + index * HOUR for index in range(hours))
    first = start.astimezone(zone).date()
    last = (start + (hours - 1) * HOUR).astimezone(zone).date()
    return tuple(days.day_start(date.fromordinal(day), zone) for day in range(first.toordinal(), last.toordinal() + 1))


def span(
    *,
    period: str | None,
    start: str | None,
    end: str | None,
    bucket: str | None,
    tz: str | None,
    now: datetime,
) -> Span:
    """The span of the request's period parameters (module docstring); `400 request_invalid` with the pointer of the
    first parameter out of form or in contradiction."""
    chosen = period or "today"
    if chosen not in PERIODS:
        raise invalid("/period")
    if bucket is not None and bucket not in BUCKETS:
        raise invalid("/bucket")
    zone = days.zone_of(tz)
    first, last = _bounds(chosen, start, end, now, zone)
    kind = bucket or ("hour" if chosen == "today" else "day")
    if kind == "hour" and _longer(first, last, HOUR_SPAN_MAX):
        raise invalid("/bucket")
    widened = hour_of(first)
    if chosen == "today" and widened < first:
        # the caller's day starts inside a UTC hour (a half-hour zone): that hour starts on the day before and belongs
        # to it, so today starts with the next hour - before it, today has no hour yet (an empty span)
        widened += HOUR
        last = max(last, widened)
    return Span(
        period=chosen,
        start=widened,
        end=last,
        bucket=kind,
        zone=zone,
        zone_name=tz or days.UTC_NAME,
        edges=edges(widened, last, kind, zone),
    )
