"""The kept counts of a workgroup's operations (V54, ADR-1191; migrations
`20261226160742_operation_counts` and `20261227042009_count_weeks`).

`hub.operation_count` holds the number of operations per workgroup, type, state and error code (`''`: none) of each
UTC hour (`hours` 1), each UTC day (`hours` 24) and each seven days (`hours` 168) of their creation;
`hub.operation_count_delta` the changes that the triggers of `hub.operation` inserted since the last fold.

`grouped` counts a period from the largest of these parts it holds, so 92 days are at most 13 times seven days, 12 days
and 46 hours (`agent_hub.audit.period.ends`), the delta rows of all of these hours, and only the parts of an hour at
both ends from the operations themselves. So a count reads no more operations than two hours hold, however long the
period is, and its figures are those of `hub.operation` in the same snapshot."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.audit.period import arms, ceil, ends, floor, named

Connection = psycopg.Connection[Any]
FOLD_SECONDS = 10.0
"""The interval of the job `analysis.operation_counts` (`run_fold`)."""
FOLD_ROWS = 1_000
"""At most this many delta rows per step of the fold (`hub.operation_count_fold`), so neither the step nor its commit
writes much at once (ADR-1191)."""
FOLD_STEPS = 1_000
"""At most this many steps per pass of the job, each its own transaction: a million delta rows, so the hub catches up
after a standstill of the job. A restore folds its delta rows itself (`agent_hub.backup.restore`)."""
WIDTHS = (1, 24, 168)
"""The hours of the parts `hub.operation_count` holds."""
_HOUR = timedelta(hours=1)
_LARGER = tuple(timedelta(hours=hours) for hours in WIDTHS[1:])


def grouped_statement(*, op_type: bool, state: bool) -> str:
    """The statement of `grouped`, with the filters given."""
    only = (" AND type = %(type)s" if op_type else "") + (" AND state = %(state)s" if state else "")
    raw = (
        "SELECT type, state, COALESCE(error_code, '') AS error_code, count(*) AS operations FROM hub.operation"
        f" WHERE wg_id = %(wg)s AND created_at >= {{low}} AND created_at < {{high}}{only} GROUP BY 1, 2, 3"
    )
    kept = (
        "SELECT type, state, error_code, operations FROM hub.operation_count"
        f" WHERE wg_id = %(wg)s AND hours = {{part}} AND start >= {{low}} AND start < {{high}}{only}"
    )
    every = (
        raw.format(low="%(since)s", high="%(low0)s"),
        arms(kept, WIDTHS),
        raw.format(low="%(high0)s", high="%(until)s"),
        "SELECT type, state, error_code, operations FROM hub.operation_count_delta"
        f" WHERE wg_id = %(wg)s AND hour >= %(low0)s AND hour < %(high0)s{only}",
    )
    return (
        "SELECT type, state, NULLIF(error_code, ''), sum(operations)::bigint FROM ("
        + " UNION ALL ".join(f"({arm})" for arm in every)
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
    low, high = ceil(since, _HOUR), floor(until, _HOUR)
    if low >= high:  # no whole hour: everything from the operations
        low = high = until
    params: dict[str, Any] = {"wg": wg, "type": op_type, "state": state, "limit": limit, "since": since, "until": until}
    params.update(named(ends(low, high, _LARGER)))
    statement = grouped_statement(op_type=op_type is not None, state=state is not None)
    return connection.execute(statement, params).fetchall()


_FOLD = (
    "SELECT hub.operation_count_fold(%s)"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
)
"""One step, and in the same statement `synchronous_commit` off for its transaction only (as `agent_hub.audit.counts`):
the changes and the counts change in that one transaction, so a crash of the database before the next flush of the
write-ahead log forgets the step as a whole, and the job takes the same changes again (ADR-1191)."""


def fold(connection: Connection) -> int:
    """One step of at most `FOLD_ROWS` delta rows into their hours, days and seven days (`hub.operation_count_fold`) in
    its own transaction; the number of folded rows, -1 when another fold held the lock."""
    with connection.transaction():
        row = connection.execute(_FOLD, (FOLD_ROWS,)).fetchone()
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
