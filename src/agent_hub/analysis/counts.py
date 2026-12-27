"""The kept counts of a workgroup's operations (V54, ADR-1191; migration `20261226160742_operation_counts`).

`hub.operation_count` holds the number of operations per workgroup, type, state and error code (`''`: none) of each
UTC hour (`hours` 1) and each UTC day (`hours` 24) of their creation; `hub.operation_count_delta` the changes that the
triggers of `hub.operation` inserted since the last fold.

`grouped` counts a period from them: the whole days of the period from the days, the whole hours before and after them
from the hours, the delta rows of all of these hours, and only the parts of an hour at both ends from the operations
themselves. So a count reads no more operations than two hours hold, however long the period is, and its figures are
those of `hub.operation` in the same snapshot."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]
FOLD_SECONDS = 10.0
"""The interval of the job `analysis.operation_counts` (`run_fold`)."""
FOLD_ROWS = 1_000
"""At most this many delta rows per step of the fold (`hub.operation_count_fold`), so neither the step nor its commit
writes much at once (ADR-1191)."""
FOLD_STEPS = 1_000
"""At most this many steps per pass of the job, each its own transaction: a million delta rows, so the hub catches up
after a restore or a standstill of the job."""
_ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)
_END = datetime.max.replace(tzinfo=UTC)
"""The last time there is: no whole hour or day begins after it."""
_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)


def _floor(at: datetime, width: timedelta) -> datetime:
    return at - (at - _ORIGIN) % width


def _ceil(at: datetime, width: timedelta) -> datetime:
    step = (_ORIGIN - at) % width
    return at + step if step <= _END - at else _END


@dataclass(frozen=True)
class Parts:
    """A half-open period `[since, until)` cut at the first and last whole hour and the first and last whole day in it:
    operations `[since, hour_from)` and `[hour_to, until)`, hours `[hour_from, day_from)` and `[day_to, hour_to)`, days
    `[day_from, day_to)`. A period without a whole hour (or day) has empty parts for it."""

    since: datetime
    hour_from: datetime
    day_from: datetime
    day_to: datetime
    hour_to: datetime
    until: datetime


def parts(since: datetime, until: datetime) -> Parts:
    hour_from, hour_to = _ceil(since, _HOUR), _floor(until, _HOUR)
    if hour_from >= hour_to:  # no whole hour: everything from the operations
        return Parts(since, until, until, until, until, until)
    day_from, day_to = _ceil(hour_from, _DAY), _floor(hour_to, _DAY)
    if day_from >= day_to:  # no whole day: everything between from the hours
        return Parts(since, hour_from, hour_to, hour_to, hour_to, until)
    return Parts(since, hour_from, day_from, day_to, hour_to, until)


def grouped_statement(*, op_type: bool, state: bool) -> str:
    """The statement of `grouped`, with the filters given."""
    only = (" AND type = %(type)s" if op_type else "") + (" AND state = %(state)s" if state else "")
    raw = (
        "SELECT type, state, COALESCE(error_code, '') AS error_code, count(*) AS operations FROM hub.operation"
        f" WHERE wg_id = %(wg)s AND created_at >= {{low}} AND created_at < {{high}}{only} GROUP BY 1, 2, 3"
    )
    kept = (
        "SELECT type, state, error_code, operations FROM hub.operation_count"
        f" WHERE wg_id = %(wg)s AND hours = {{hours}} AND start >= {{low}} AND start < {{high}}{only}"
    )
    arms = (
        raw.format(low="%(since)s", high="%(hour_from)s"),
        kept.format(hours=1, low="%(hour_from)s", high="%(day_from)s"),
        kept.format(hours=24, low="%(day_from)s", high="%(day_to)s"),
        kept.format(hours=1, low="%(day_to)s", high="%(hour_to)s"),
        raw.format(low="%(hour_to)s", high="%(until)s"),
        "SELECT type, state, error_code, operations FROM hub.operation_count_delta"
        f" WHERE wg_id = %(wg)s AND hour >= %(hour_from)s AND hour < %(hour_to)s{only}",
    )
    return (
        "SELECT type, state, NULLIF(error_code, ''), sum(operations)::bigint FROM ("
        + " UNION ALL ".join(f"({arm})" for arm in arms)
        + ") x GROUP BY 1, 2, 3 HAVING sum(operations) <> 0 ORDER BY 4 DESC, 1, 2, 3 LIMIT %(limit)s"
    )


def grouped(
    connection: Connection,
    wg: Any,
    since: datetime,
    until: datetime,
    *,
    op_type: str | None,
    state: str | None,
    limit: int,
) -> list[tuple[Any, ...]]:
    """The operations of the workgroup created in `[since, until)` per type, state and error code with their number,
    largest first (ties by the values, no error code last), at most `limit` (module docstring)."""
    params: dict[str, Any] = {"wg": wg, "type": op_type, "state": state, "limit": limit, **vars(parts(since, until))}
    statement = grouped_statement(op_type=op_type is not None, state=state is not None)
    return connection.execute(statement, params).fetchall()


def fold(connection: Connection) -> int:
    """One step of at most `FOLD_ROWS` delta rows into their hours and days (`hub.operation_count_fold`) in its own
    transaction; the number of folded rows, -1 when another fold held the lock."""
    with connection.transaction():
        row = connection.execute("SELECT hub.operation_count_fold(%s)", (FOLD_ROWS,)).fetchone()
    # a function call always answers one row
    assert row is not None
    return int(row[0])


def run_fold(connection: Connection) -> int:
    """Steps until no delta row waits (at most `FOLD_STEPS`); the number of folded rows, 0 when another fold held the
    lock."""
    folded = 0
    for _ in range(FOLD_STEPS):
        step = fold(connection)
        folded += max(step, 0)
        if step < FOLD_ROWS:
            break
    return folded
