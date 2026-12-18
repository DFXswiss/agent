"""Storing and reading the daily UI health counters (`hub.ui_health_daily`, migration 0030; ADR-086 section 5).

`record` adds one report: each view's counters are clamped to `LIMITS` and added to the row of `(day, version,
view)`; a view type the hub does not know is counted as `FALLBACK` (a newer web client may know more types), and a
version other than the ones the hub serves (`SERVED`: the hub's own version, which its web client reports as
`config.version`) is counted as `OTHER_VERSION` - a tab of an older build or an invented version - so anonymous
reports cannot grow the table beyond (days x 2 versions x views). A report adds all its views with one
`INSERT ... ON CONFLICT DO UPDATE` (`UPSERT`): PostgreSQL makes the add of each row atomic, so concurrent reports never
lose a count, and the statement takes its rows in the order of the views (sorted), so two reports that name the same
views never deadlock. A report waits only for the row locks of another report's single statement until that one's
commit - no lock of the whole day (the advisory lock of a day held every report of that day behind the slowest one: a
held lock of the day made `POST /v1/telemetry/ui` wait 502.8 ms in #1656, ADR-1191). The days are kept
(rule E-66: the hub does not delete; the trigger `ui_health_daily_kept` of migration `20261210092540_row_history` turns
a delete into nothing). `rows` reads the rows of the last `days` days (today included), newest day first, at most
`ROWS_MAX` (`truncated` when cut). Nothing about the sender is stored.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import psycopg

from agent_hub import __version__
from agent_hub.telemetry.views import FALLBACK, LIMITS, OTHER_VERSION, VIEWS

Connection = psycopg.Connection[Any]
ROWS_MAX = 10000
KNOWN = frozenset(VIEWS)
SERVED = frozenset({__version__})
"""The versions the hub serves a web client of (module docstring)."""
UPSERT = (
    "INSERT INTO hub.ui_health_daily AS d (day, version, view, reports, blocks, blocked_ms, max_bucket)"
    " SELECT %s, %s, v.view, 1, v.blocks, v.blocked_ms, v.max_bucket"
    " FROM unnest(%s::text[], %s::bigint[], %s::bigint[], %s::smallint[]) WITH ORDINALITY"
    " AS v(view, blocks, blocked_ms, max_bucket, ord) ORDER BY v.ord"
    " ON CONFLICT (day, version, view) DO UPDATE SET"
    " reports = d.reports + 1, blocks = d.blocks + EXCLUDED.blocks,"
    " blocked_ms = d.blocked_ms + EXCLUDED.blocked_ms,"
    " max_bucket = GREATEST(d.max_bucket, EXCLUDED.max_bucket)"
)
"""The add of every view of one report in one statement, in the order of the views (module docstring)."""


@dataclass(frozen=True)
class Counts:
    """The counters of one view in one report (not yet clamped)."""

    count: int
    blocked_ms: int
    max_bucket: int


def clamp(counts: Counts) -> Counts:
    """The counters within `LIMITS`."""
    return Counts(
        min(counts.count, LIMITS["count"]),
        min(counts.blocked_ms, LIMITS["blocked_ms"]),
        min(counts.max_bucket, LIMITS["max_bucket"]),
    )


def merged(views: Mapping[str, Counts]) -> dict[str, Counts]:
    """The views of a report by known type (unknown types summed into `FALLBACK`), each clamped."""
    found: dict[str, Counts] = {}
    for name, counts in views.items():
        key = name if name in KNOWN else FALLBACK
        before = found.get(key, Counts(0, 0, 0))
        found[key] = clamp(
            Counts(
                before.count + counts.count,
                before.blocked_ms + counts.blocked_ms,
                max(before.max_bucket, counts.max_bucket),
            )
        )
    return found


def stored_version(version: str) -> str:
    """The version a report is counted under (module docstring)."""
    return version if version in SERVED else OTHER_VERSION


def record(connection: Connection, day: date, version: str, views: Mapping[str, Counts]) -> None:
    """Add one report to the counters of `day` (module docstring)."""
    found = sorted(merged(views).items())
    if not found:
        return
    connection.execute(
        UPSERT,
        (
            day,
            stored_version(version),
            [name for name, _counts in found],
            [counts.count for _name, counts in found],
            [counts.blocked_ms for _name, counts in found],
            [counts.max_bucket for _name, counts in found],
        ),
    )


def rows(connection: Connection, today: date, days: int) -> dict[str, Any]:
    """The counters of the last `days` days, newest day first, then by version and view (module docstring)."""
    found = connection.execute(
        "SELECT day, version, view, reports, blocks, blocked_ms, max_bucket FROM hub.ui_health_daily"
        " WHERE day > %s ORDER BY day DESC, version, view LIMIT %s",
        (today - timedelta(days=days), ROWS_MAX + 1),
    ).fetchall()
    answer: dict[str, Any] = {
        "from": (today - timedelta(days=days - 1)).isoformat(),
        "rows": [
            {
                "day": day.isoformat(),
                "version": version,
                "view": view,
                "reports": int(reports),
                "count": int(blocks),
                "blocked_ms": int(blocked_ms),
                "max_bucket": int(max_bucket),
            }
            for day, version, view, reports, blocks, blocked_ms, max_bucket in found[:ROWS_MAX]
        ],
    }
    if len(found) > ROWS_MAX:
        answer["truncated"] = True
    return answer
