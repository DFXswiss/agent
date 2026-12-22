"""The used device capacity per hour (08-monitoring.md section 6.3a, 03-api.md section 4.11, ADR-1291):
`GET /v1/monitoring/runner-hours?org=&range=`, from which the two hourly bar charts of the start page and the monitoring
page are drawn - per hour who used the runner capacity and in which kind - behind the feature `start_device_capacity`.

**Window.** `range` is one of the ranges of the capacity charts (`agent_hub.monitoring.capacity.RANGES`), its window
that of `GET /v1/monitoring/capacity` (`capacity.parse_window`). The bars are the UTC hours that window touches: from
the start of the hour holding the window's start (`since`) up to its end (`until`), oldest first, every hour also one
without use; the hour holding the hub clock counts what the rollup pass has written of it so far (it runs every 5
minutes), and an hour after it (the window ends with the range's step that holds the clock) has no figure, never 0.

**Figures.** The measured CPU core-seconds of the sessions and work VMs of the organization's workgroups the caller
reads (`wg:read`, `agent_hub.monitoring.read.readable_wgs`), as the rollup pass keeps them per workgroup, UTC hour,
person and kind (`hub.runner_usage_hour`, `agent_hub.monitoring.rollup.HOURS_FILL`, the integral of ADR-477 section 2:
so an hour sums exactly what the runner usage of `GET /v1/monitoring/runner-usage` sums for it). A session counts for
its owner, a work VM for the owner of its session (`rollup.owners`); the kind is `session` (a Claude session), `workvm`
(an ordinary Ubuntu VM), `ci` (a CI VM, named by its `runtime` items, `hub.ci_vm`, or by its runner's purpose,
`hub.test_vm`) or `test_run` (the test VM of one `test.run`, `hub.test_vm`, ADR-1836). The rows are complete from
the bound their
back-fill reached (`metric_rollup_cursor.hours_before`, `complete_from` of the answer, null before its first step):
every figure of an hour before it is null, never 0.

**The answer** (`answer`): `hours[].core_seconds` per hour the sum of everybody, `total` the window's sum (null while no
hour is complete), `kinds` one line per kind of `KINDS`, always all four in that order, and the people: a bar has at
most `SERIES` parts (the four series colours of the web theme), so `people` holds every person with use in the window
while there are at most `SERIES` of them, else the first `SERIES - 1` and `people_rest` the hub's sum of all further
people (`count`, `total`, `core_seconds` per hour: everybody's hour less the lines shown); `people_count` says how many
people used capacity in the window. People are ordered by their total, the most first, then by ID. Each line has its
`total` and per hour its core-seconds; the lines of each split add up to the hours and the hours to `total`: the hub
sums in `numeric`, the client sums nothing.

**Reads.** Two statements, each bounded by the caller's workgroups and the window, none by the number of rows a person
or a kind holds over it: who used how much in the window (`TOTALS`: the whole UTC days from `runner_usage_person_day`,
the hours of the days at its edges from `runner_usage_hour`), then the lines (`LINES`: the kinds and the hours from
`runner_usage_hour_kind`, one row per workgroup, hour and kind, and the hours of the at most `SERIES` people shown from
`runner_usage_person_hour`, one row per workgroup, hour and person, by its index `runner_usage_person_hour_owner`), each
line as one row with its hours as arrays.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import read
from agent_hub.monitoring.capacity import Connection, Window
from agent_hub.monitoring.rollup import HOUR_KINDS, HOUR_SECONDS, hour_start

KINDS = HOUR_KINDS
"""The kinds of the split by kind, in the order of its lines: Claude sessions, Ubuntu VMs, CI, test runs."""
SERIES = 4
"""The parts one bar may have: the series colours of the web theme (`chart-series-1` to `-4`), as the token use per
hour of a workspace (`agent_hub.subscriptions.tokens.SERIES`)."""
HOUR = timedelta(seconds=HOUR_SECONDS)
DAY = timedelta(days=1)
_INDEX = "((date_part('epoch', {line}.ts) - date_part('epoch', %(since)s::timestamptz)) / 3600)::int"
"""The index of an hour of a line (`{line}`, its hours grouped first) from `since`: both are whole UTC hours, so the
difference of their epochs in `float8` is an exact multiple of 3600 - computed on the grouped hours, not in `numeric`
for every row read (`floor(extract(epoch ...))` per row took a sixth of the 90-day read)."""
TOTALS = (
    "SELECT x.owner_id::text, sum(x.core)::float8 FROM ("
    "SELECT r.owner_id, r.core_seconds AS core FROM hub.runner_usage_person_day r"
    " WHERE r.wg_id = ANY(%(wgs)s::uuid[]) AND r.day >= %(days_from)s AND r.day < %(days_to)s"
    " UNION ALL SELECT r.owner_id, r.core_seconds FROM hub.runner_usage_hour r WHERE r.wg_id = ANY(%(wgs)s::uuid[])"
    " AND r.ts >= %(from)s AND r.ts < %(edge_low)s"
    " UNION ALL SELECT r.owner_id, r.core_seconds FROM hub.runner_usage_hour r WHERE r.wg_id = ANY(%(wgs)s::uuid[])"
    " AND r.ts >= %(edge_high)s AND r.ts < %(until)s"
    ") x GROUP BY x.owner_id HAVING sum(x.core) > 0 ORDER BY 2 DESC, 1"
)
"""Who used how much in `[from, until)`, the most first: the whole UTC days `[days_from, days_to)` from
`runner_usage_person_day` (the sums of the hours of `runner_usage_hour` per day and person), the hours before and after
them from `runner_usage_hour`; both add up the same rows, so a person's total is exactly the sum of the person's
line."""
LINES = (
    "WITH k AS (SELECT r.ts, r.kind, sum(r.core_seconds) AS core FROM hub.runner_usage_hour_kind r"
    " WHERE r.wg_id = ANY(%(wgs)s::uuid[]) AND r.ts >= %(from)s AND r.ts < %(until)s GROUP BY 1, 2),"
    " p AS (SELECT r.ts, r.owner_id, sum(r.core_seconds) AS core FROM hub.runner_usage_person_hour r"
    " WHERE r.owner_id = ANY(%(shown)s::uuid[]) AND r.wg_id = ANY(%(wgs)s::uuid[]) AND r.ts >= %(from)s"
    " AND r.ts < %(until)s GROUP BY 1, 2),"
    " h AS (SELECT ts, sum(core) AS core FROM k GROUP BY ts),"
    " o AS (SELECT h.ts, h.core - coalesce(q.core, 0) AS core FROM h"
    " LEFT JOIN (SELECT ts, sum(core) AS core FROM p GROUP BY ts) q ON q.ts = h.ts)"
    f" SELECT 'kind', k.kind, array_agg({_INDEX.format(line='k')} ORDER BY k.ts),"
    " array_agg(k.core::float8 ORDER BY k.ts), sum(k.core)::float8 FROM k GROUP BY k.kind"
    f" UNION ALL SELECT 'person', p.owner_id::text, array_agg({_INDEX.format(line='p')} ORDER BY p.ts),"
    " array_agg(p.core::float8 ORDER BY p.ts), sum(p.core)::float8 FROM p GROUP BY p.owner_id"
    f" UNION ALL SELECT 'hours', NULL, array_agg({_INDEX.format(line='h')} ORDER BY h.ts),"
    " array_agg(h.core::float8 ORDER BY h.ts), sum(h.core)::float8 FROM h HAVING count(*) > 0"
    f" UNION ALL SELECT 'rest', NULL, array_agg({_INDEX.format(line='o')} ORDER BY o.ts),"
    " array_agg(o.core::float8 ORDER BY o.ts), sum(o.core)::float8 FROM o WHERE %(rest)s HAVING count(*) > 0"
)
"""Per kind, per person shown, for everybody and for everybody but the people shown (`rest`, only when asked for) the
hours with a row (their index from `since`) and their core-seconds, summed exactly in `numeric`, and the line's sum."""


def hours_progress(connection: Connection) -> datetime | None:
    """From where `runner_usage_hour` is complete (None before its back-fill's first step, the epoch once it is
    done)."""
    found = connection.execute("SELECT hours_before FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    return None if found is None else cast(datetime | None, found[0])


def _dense(indexes: list[int], values: list[float], count: int, known: range) -> list[float | None]:
    """The values of a line per hour: its rows at their indexes, 0 for a known hour without a row, None for an hour
    outside `known` - before the back-fill's bound, or not begun by the hub clock."""
    line: list[float | None] = [0.0 if index in known else None for index in range(count)]
    for index, value in zip(indexes, values, strict=True):
        line[index] = value
    return line


def _day_bounds(start: datetime, until: datetime) -> tuple[datetime, datetime]:
    """The whole UTC days within `[start, until)`: from the first day that starts at or after `start` to the start of
    the day holding `until` (equal when there is none)."""
    low = datetime(start.year, start.month, start.day, tzinfo=UTC)
    low = low if low == start else low + DAY
    high = datetime(until.year, until.month, until.day, tzinfo=UTC)
    return (low, high) if low < high else (start, start)


def _reads(
    connection: Connection, wgs: list[str], since: datetime, start: datetime, until: datetime
) -> tuple[list[tuple[str, float]], list[tuple[Any, ...]]]:
    """The people with their totals in `[start, until)` and the lines (module docstring)."""
    low, high = _day_bounds(start, until)
    bounds = {"wgs": wgs, "since": since, "from": start, "until": until}
    people = connection.execute(
        TOTALS,
        {**bounds, "days_from": low.date(), "days_to": high.date(), "edge_low": low, "edge_high": high},
    ).fetchall()
    shown = people if len(people) <= SERIES else people[: SERIES - 1]
    lines = connection.execute(
        LINES, {**bounds, "shown": [row[0] for row in shown], "rest": len(people) > SERIES}
    ).fetchall()
    return [(str(row[0]), float(row[1])) for row in people], lines


def answer(connection: Connection, org: UUID, user: UUID, window: Window, now: datetime) -> dict[str, Any]:
    """`GET /v1/monitoring/runner-hours` (module docstring); `404 not_found` for a caller who is no member of `org`.
    `now` is the hub clock: an hour of the window that has not begun by it (the window ends with the range's step that
    holds the clock, up to 6 hours after it) has no figure, never 0."""
    since = hour_start(window.start)
    count = math.ceil((window.end - since) / HOUR)
    # the hours begun by the hub clock: up to and including the one that holds it
    begun = min(count, math.floor((now - since) / HOUR) + 1)
    people: list[tuple[str, float]] = []
    lines: list[tuple[Any, ...]] = []
    with connection.transaction():
        # no JIT: compiling costs more than these short reads take (`agent_hub.monitoring.capacity._no_jit`)
        connection.execute("SET LOCAL jit = off")
        wgs = read.readable_wgs(connection, org, user)
        complete = hours_progress(connection)
        if complete is not None and complete < window.end:
            people, lines = _reads(connection, wgs, since, max(since, complete), window.end)
    first = count if complete is None else max(0, math.ceil((complete - since) / HOUR))
    figures = range(first, begun)
    known = len(figures) > 0
    totals = dict(people)
    found: dict[tuple[str, str | None], tuple[float, list[float | None]]] = {
        (part, key): (total, _dense(indexes, values, count, figures)) for part, key, indexes, values, total in lines
    }
    empty = _dense([], [], count, figures)
    everybody, hours = found.get(("hours", None), (0.0, empty))
    shown = [person for person, _ in (people if len(people) <= SERIES else people[: SERIES - 1])]
    rest = found.get(("rest", None))
    return {
        "since": format_time(since),
        "until": format_time(window.end),
        "complete_from": None if complete is None else format_time(max(complete, since)),
        # summed in numeric by the database, as every line's total
        "total": everybody if known else None,
        "hours": [{"start": format_time(since + index * HOUR), "core_seconds": hours[index]} for index in range(count)],
        "people": [
            {"user_id": person, "total": totals[person], "core_seconds": found.get(("person", person), (0.0, empty))[1]}
            for person in shown
        ],
        "people_count": len(people),
        "people_rest": None
        if rest is None
        else {"count": len(people) - len(shown), "total": rest[0], "core_seconds": rest[1]},
        "kinds": [
            {
                "kind": kind,
                "total": found[("kind", kind)][0] if ("kind", kind) in found else (0.0 if known else None),
                "core_seconds": found.get(("kind", kind), (0.0, empty))[1],
            }
            for kind in KINDS
        ],
    }
