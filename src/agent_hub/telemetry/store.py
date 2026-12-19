"""Storing and reading the daily UI health counters (`hub.ui_health_daily`, migration 0030; ADR-086 section 5).

`record` adds one report: each view's counters are clamped to `LIMITS` and added to the counters of `(day, version,
view)`; a view type the hub does not know is counted as `FALLBACK` (a newer web client may know more types), and a
version other than the ones the hub serves (`SERVED`: the hub's own version, which its web client reports as
`config.version`) is counted as `OTHER_VERSION` - a tab of an older build or an invented version - so anonymous
reports cannot grow the table beyond (days x 2 versions x views x `SLOTS`). A report adds all its views with one
`INSERT ... ON CONFLICT DO UPDATE` (`UPSERT`) into `hub.ui_health_slot`: PostgreSQL makes the add of each row atomic,
so concurrent reports never lose a count, and the statement takes its rows in the order of the views (sorted), so two
reports that name the same views never deadlock.

The counters of `(day, version, view)` are `SLOTS` rows, one per `slot` (migration `20261219013056_ui_health_slot`): a
report adds to the rows of the first slot whose transaction-scoped advisory lock (`SLOT_LOCK`, the slot) it gets
without waiting, so up to `SLOTS` reports at once never touch the same row and none of them waits for another's
commit. When one row of the day held them all, each report waited for the row locks of every report before it until
that one's commit had flushed: eight clients at once took up to 215 ms per report on CI (run 50420114762, ADR-1191,
M50). With every slot taken - more than `SLOTS` reports at once - a report adds to the slot of its backend's process
ID and waits for the reports that hold that slot's rows until their commits, as every report did before. No report
waits for a lock of the whole day either (the advisory lock of a day held every report behind the slowest one: 502.8
ms in #1656).

The days are kept (rule E-66: the hub does not delete; the triggers `ui_health_daily_kept` and `ui_health_slot_kept`
turn a delete into nothing). `rows` reads the counters of the last `days` days (today included) - the slots summed with
the rows the hub kept in `hub.ui_health_daily` before the slots - newest day first, at most `ROWS_MAX` (`truncated`
when cut). Nothing about the sender is stored.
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
SLOTS = 8
"""The counter rows of one day, version and view (the check of `hub.ui_health_slot.slot`)."""
SLOT_LOCK = 0x75695F73
"""The first key of the advisory lock of a slot (`ui_s`), the slot its second (module docstring)."""
UPSERT = (
    "INSERT INTO hub.ui_health_slot AS d (day, version, view, slot, reports, blocks, blocked_ms, max_bucket)"
    " SELECT %(day)s, %(version)s, v.view, s.slot, 1, v.blocks, v.blocked_ms, v.max_bucket"
    " FROM unnest(%(views)s::text[], %(blocks)s::bigint[], %(blocked_ms)s::bigint[], %(max_bucket)s::smallint[])"
    " WITH ORDINALITY AS v(view, blocks, blocked_ms, max_bucket, ord),"
    " (SELECT COALESCE((SELECT f.slot::smallint FROM generate_series(0, %(slots)s - 1) AS f(slot)"
    " WHERE pg_try_advisory_xact_lock(%(lock)s, f.slot) LIMIT 1),"
    " (pg_backend_pid() %% %(slots)s)::smallint) AS slot) AS s"
    " ORDER BY v.ord"
    " ON CONFLICT (day, version, view, slot) DO UPDATE SET"
    " reports = d.reports + 1, blocks = d.blocks + EXCLUDED.blocks,"
    " blocked_ms = d.blocked_ms + EXCLUDED.blocked_ms,"
    " max_bucket = GREATEST(d.max_bucket, EXCLUDED.max_bucket)"
)
"""The add of every view of one report in one statement, to the rows of one slot, in the order of the views (module
docstring): the slot is the first one whose lock the statement gets without waiting, read once for the statement."""
COUNTERS = (
    "SELECT day, version, view, sum(reports) AS reports, sum(blocks) AS blocks, sum(blocked_ms) AS blocked_ms,"
    " max(max_bucket) AS max_bucket"
    " FROM (SELECT day, version, view, reports, blocks, blocked_ms, max_bucket FROM hub.ui_health_slot WHERE {where}"
    " UNION ALL"
    " SELECT day, version, view, reports, blocks, blocked_ms, max_bucket FROM hub.ui_health_daily WHERE {where}) AS c"
    " GROUP BY day, version, view"
)
"""The counters of each day, version and view of the days `where` selects: the slots summed with the rows of
`hub.ui_health_daily` (module docstring)."""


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
        {
            "day": day,
            "version": stored_version(version),
            "views": [name for name, _counts in found],
            "blocks": [counts.count for _name, counts in found],
            "blocked_ms": [counts.blocked_ms for _name, counts in found],
            "max_bucket": [counts.max_bucket for _name, counts in found],
            "slots": SLOTS,
            "lock": SLOT_LOCK,
        },
    )


def rows(connection: Connection, today: date, days: int) -> dict[str, Any]:
    """The counters of the last `days` days, newest day first, then by version and view (module docstring)."""
    found = connection.execute(
        COUNTERS.format(where="day > %(since)s") + " ORDER BY day DESC, version, view LIMIT %(limit)s",
        {"since": today - timedelta(days=days), "limit": ROWS_MAX + 1},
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
