"""The kept counts of a workgroup's audit rows (V54, ADR-1191; migrations `20261226113000_audit_counts`,
`20261227042009_count_weeks` and `20261227073011_audit_count_closed`).

`hub.audit_count` holds, per workgroup, organization, action and result, the number of audit rows of each ten minutes
(`minutes` 10), UTC day (1440) and seven days (10080) with the smallest and largest `seq` among them. An
audit row may name a workgroup of another organization or none (`agent_hub.audit.placement`), so every read names both,
as the lists do.

The job `audit.counts` (`fold`) takes the rows in the order of `seq`, and `hub.audit_count_cursor` names the last
row it took: the chain is written in that order under the audit lock, so no row at or below the cursor appears later.
The rows no list shows (`query.HIDDEN`) and those without a workgroup or an organization are left out.
`hub.audit_count` is a view of two tables: the job counts into `hub.audit_count_open`, and after its folds it moves
each day and seven days that are over into `hub.audit_count_closed` (`close`), written once and sorted, so the index
of a long period is dense. A number is the sum over both, so it never depends on when a part moves.
A step commits without waiting for the disk (`synchronous_commit` off for its transaction only, as a step of
`agent_hub.reports.projection`): the counts and the cursor change in that one transaction, so a crash of the database
before the next flush of the write-ahead log forgets the step as a whole, and the job counts the same rows again.
A pass pauses after each step as long as the step took: steps without a pause filled the buffers of the write-ahead
log faster than the disk took them, and then a step waited for the disk after all (V54, ADR-1191).

- `grouped` counts a period from the largest parts it holds, so 92 days are at most 13 times seven days, 12 days and
  286 times ten minutes; the rows behind the cursor and the rest at both ends come from the audit itself. It
  reads the cursor first and gives it to the counting statement as a bound of its own: the cursor only moves forward,
  so the bound leaves no row out, and with it the plan reads only the rows behind it. For the same reason the
  statement is never prepared (`prepare=False`, as `agent_hub.prflow.view.read`): a plan kept for all values knows
  neither the bound nor the period and read every row of the period, 83 to 110 ms instead of 4 to 5 ms at 500,000 rows.
- `scoped` counts the rows of a task or a session from the index of that scope alone. Its statement is never prepared
  either: the plan kept for all values also collected every row of the organization from an index, up to 137 ms instead
  of 2 ms at 500,000 rows.
- `page` reads one page. `hub.audit_prefix_count` holds the counts of each filter a page can have (`''` every row,
  `read.` the action `read` and its group), so the few rows of one prefix tell between which `seq` the rows of the
  period lie and from which `seq` on it holds a page of them (`_PARTS`), however many actions the workgroup has. A rare
  or absent action, or a period far back, reads no row outside of it. `hub.audit_count` then names the actions in just
  those ten minutes and days (the only two parts it holds), and a page of an action or a group finds its newest rows in
  an index first (`audit_wg_action`, or that of the task or session) and reads only those from the table.

All answer exactly what the audit holds in the same snapshot."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.audit.period import arms, ceil, ends, floor, named
from agent_hub.audit.query import COLUMNS, HIDDEN, SEQ_MAX

Connection = psycopg.Connection[Any]
FOLD_SECONDS = 10.0
"""The interval of the job `audit.counts` (`run_fold`)."""
FOLD_ROWS = 100
"""At most this many audit rows go into the counts per statement (`hub.audit_count_fold`): each row counts in three
parts and in those of its prefixes, and a step of 250 rows took up to 158 ms (ADR-1191)."""
FOLD_STEPS = 10_000
"""At most this many statements per pass of the job, each its own transaction: a million rows, so the counts catch
up within a few passes after a standstill of the job. A restore fills them itself (`agent_hub.backup.restore`)."""
CLOSE_STEPS = 1_000
"""At most this many days or seven days of a workgroup move per pass of the job, each in its own transaction; the next
pass goes on."""
_SMALL = timedelta(minutes=10)
_DAY = timedelta(days=1)
WIDTHS = (10, 1440, 10080)
"""The minutes of the parts `hub.audit_count` holds; `hub.audit_prefix_count` holds the first two."""
_LARGER = tuple(timedelta(minutes=minutes) for minutes in WIDTHS[1:])
_ACTION = "(action = %(action)s OR left(action, length(%(action)s) + 1) = %(action)s || '.')"
"""The action or its dotted group, as every audit list filters it (`agent_hub.audit.query.list_audit`)."""
_FOLDED = "(SELECT seq FROM hub.audit_count_cursor WHERE id = 1)"
_PART = "unnest(%(names)s::text[], %(lows)s::bigint[], %(highs)s::bigint[]) AS part (name, low, high)"
_COUNT = "minutes, start, rows, first_seq, last_seq"
_REACH = (
    "(SELECT max(first_seq) FROM (SELECT first_seq, sum(rows) OVER (ORDER BY first_seq DESC) AS total FROM {counts}"
    " WHERE start >= %(since)s AND start + make_interval(mins => minutes) <= %(until)s"
    " AND last_seq < %(before)s::bigint) AS newest WHERE total >= %(limit)s)"
)
"""The largest `seq` at or after which the counts lying wholly in the period and below `before` hold a page of rows;
NULL when they hold less."""
_PARTS = f"""WITH kept AS MATERIALIZED ({{kept}}),
 days AS MATERIALIZED (SELECT {_COUNT}, minutes = 1440
   AND (last_seq >= %(before)s::bigint OR first_seq = reach) AS split
   FROM kept CROSS JOIN (SELECT {_REACH.format(counts="kept")} AS reach) AS bound
   WHERE first_seq < %(before)s::bigint AND coalesce(last_seq >= reach, true)),
 fine AS MATERIALIZED (SELECT {_COUNT} FROM days WHERE NOT coalesce(split, false)
   UNION ALL SELECT ten.minutes, ten.start, ten.rows, ten.first_seq, ten.last_seq
   FROM days CROSS JOIN LATERAL (SELECT {_COUNT} FROM hub.audit_prefix_count
     WHERE wg_id = %(wg)s AND org_id = %(org)s AND prefix = %(prefix)s AND minutes = 10 AND start >= days.start
     AND start < days.start + interval '1 day' AND first_seq < %(before)s::bigint OFFSET 0) AS ten WHERE days.split),
 parts AS MATERIALIZED (SELECT minutes, start, first_seq, last_seq, reach
   FROM fine CROSS JOIN (SELECT {_REACH.format(counts="fine")} AS reach) AS bound
   WHERE coalesce(last_seq >= reach, true))
"""
"""The ten minutes and days that hold the page: the newest ones of the period below `before` with `limit` rows together.
The day in which the page ends and the one `before` lies in are read as their ten minutes, so what is left holds hardly
more rows than the page."""
_NAMED = f"""SELECT one.action AS name, greatest(min(one.first_seq), max(parts.reach)) AS low, max(one.last_seq) AS high
 FROM parts CROSS JOIN LATERAL (SELECT action, first_seq, last_seq FROM hub.audit_count
   WHERE wg_id = %(wg)s AND org_id = %(org)s AND minutes = parts.minutes AND start = parts.start
   AND action >= %(action)s AND action < %(action)s || '/' AND {_ACTION} OFFSET 0) AS one GROUP BY 1"""
"""The actions of the filter in these parts: `/` follows `.` in the order of the column (collation "C")."""
_PAGE = ", ".join(f"page.{name.strip()}" for name in COLUMNS.split(","))
_OF_WORKGROUP = {
    "before": "seq < %(before)s::bigint",
    "folded": "seq <= %(folded)s::bigint",
    "behind": "seq > %(folded)s::bigint",
    "part": "seq >= part.low AND seq <= part.high",
    "newest": "ORDER BY seq DESC",
}
_OF_SCOPE = {
    "before": "(- seq) > - %(before)s::bigint",
    "folded": "(- seq) >= - %(folded)s::bigint",
    "behind": "(- seq) < - %(folded)s::bigint",
    "part": "(- seq) >= - part.high AND (- seq) <= - part.low",
    "newest": "ORDER BY (- seq)",
}
"""The bounds and the order of a page, newest first, as the indexes of a workgroup hold them (`audit_wg`,
`audit_wg_action`) and as those of a task and a session do (`audit_org_task_ranges`, `audit_org_session_ranges`): the
same rows, but an index gives its order and takes a bound only in its own words."""


def _kept(columns: str, only: str, table: str = "hub.audit_count", parts: Sequence[int] = WIDTHS) -> str:
    """The counts of the period cut at `parts` (`agent_hub.audit.period.ends`)."""
    return arms(
        f"SELECT {columns} FROM {table} WHERE wg_id = %(wg)s AND org_id = %(org)s{only}"
        " AND minutes = {part} AND start >= {low} AND start < {high}",
        parts,
    )


def grouped(
    connection: Connection, org: Any, wg: Any, since: datetime, until: datetime, *, action: str | None, limit: int
) -> list[tuple[Any, ...]]:
    """The audit rows of the workgroup in `[since, until)` per action and result with their number, largest first (ties
    by the values), at most `limit` (module docstring)."""
    low, high = ceil(since, _SMALL), floor(until, _SMALL)
    if low >= high:  # no whole ten minutes: everything from the audit
        low = high = until
    behind = connection.execute(_FOLDED).fetchone()
    params = {"org": org, "wg": wg, "since": since, "until": until, "action": action, "limit": limit}
    params["behind"] = 0 if behind is None else int(behind[0])
    only = "" if action is None else f" AND {_ACTION}"
    raw = (
        "SELECT action, result, count(*) AS rows FROM hub.audit WHERE org_id = %(org)s AND wg_id = %(wg)s"
        f" AND {HIDDEN}{only} AND {{part}} GROUP BY 1, 2"
    )
    every = (
        raw.format(part="at >= %(since)s AND at < %(low0)s"),
        raw.format(part="at >= %(high0)s AND at < %(until)s"),
        raw.format(part=f"seq > %(behind)s::bigint AND seq > {_FOLDED} AND at >= %(low0)s AND at < %(high0)s"),
        _kept('action COLLATE "default", result, rows', only),
    )
    return connection.execute(
        "SELECT action, result, sum(rows)::bigint FROM ("
        + " UNION ALL ".join(f"({arm})" for arm in every)
        + ") AS counted GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2 LIMIT %(limit)s",
        {**params, **named(ends(low, high, _LARGER))},
        prepare=False,
    ).fetchall()


def scoped(
    connection: Connection,
    org: Any,
    wg: Any,
    since: datetime,
    until: datetime,
    *,
    action: str | None,
    task: Any,
    session: Any,
    limit: int,
) -> list[tuple[Any, ...]]:
    """The audit rows of a task, a session or both in the workgroup and `[since, until)` per action and result with
    their number, largest first (ties by the values), at most `limit`.

    The index of the task or of the session carries every column of the count, so its rows are counted from the index
    alone (`20270101220502_audit_scope_ranges`); only `task.rank`, whose spread rows no list shows (`query.HIDDEN`), is
    read from the table."""
    where = "org_id = %(org)s AND wg_id = %(wg)s AND at >= %(since)s AND at < %(until)s"
    where += "" if task is None else " AND task_id = %(task)s"
    where += "" if session is None else " AND session_id = %(session)s"
    where += "" if action is None else f" AND {_ACTION}"
    every = " UNION ALL ".join(
        f"(SELECT action, result, count(*) AS rows FROM hub.audit WHERE {where} AND {part} GROUP BY 1, 2)"
        for part in ("action <> 'task.rank'", f"action = 'task.rank' AND {HIDDEN}")
    )
    params = {"org": org, "wg": wg, "since": since, "until": until, "task": task, "session": session, "action": action}
    return connection.execute(
        f"SELECT action, result, sum(rows)::bigint FROM ({every}) AS counted GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2"
        " LIMIT %(limit)s",
        {**params, "limit": limit},
        prepare=False,
    ).fetchall()


def _newest(window: str, scope: str) -> str:
    """The `seq` of the newest counted rows of the occurring actions, at most a page per action or, in a task or
    session, in all. Only an index is read: just `task.rank`, whose spread rows no list shows, is looked up in
    the table."""
    of = _OF_SCOPE if scope else _OF_WORKGROUP
    where = f"org_id = %(org)s AND wg_id = %(wg)s{window}{scope} AND {of['folded']}"
    ranges = f"AND {of['part']} {of['newest']}"
    every = []
    for which, only in (("<> 'task.rank'", ""), ("= 'task.rank'", f" AND {HIDDEN}")):
        if scope:
            inner = f"SELECT seq FROM hub.audit WHERE {where} AND {_ACTION} AND action {which}{only} {ranges} OFFSET 0"
            every.append(f"SELECT one.seq FROM {_PART} CROSS JOIN LATERAL ({inner}) AS one LIMIT %(limit)s")
        else:
            inner = f"SELECT seq FROM hub.audit WHERE {where} AND action = part.name{only} {ranges} LIMIT %(limit)s"
            every.append(f"SELECT one.seq FROM {_PART} CROSS JOIN LATERAL ({inner}) AS one WHERE part.name {which}")
    return " UNION ALL ".join(f"({arm})" for arm in every)


def page(
    connection: Connection,
    org: Any,
    wg: Any,
    since: datetime,
    until: datetime,
    *,
    action: str | None,
    task: Any = None,
    session: Any = None,
    before: int | None = None,
    limit: int,
) -> list[tuple[Any, ...]]:
    """The newest `limit` audit rows of the workgroup in `[since, until)` below `before` (`query.COLUMNS`), of the
    action or its group, the task and the session when given.

    The first statement reads the cursor and where the rows lie (one range, or one per action of the filter), the second
    the rows: up to that cursor inside the ranges, behind it directly. A fold between both changes nothing. The first
    one is never prepared, as in `grouped`."""
    params: dict[str, Any] = {"org": org, "wg": wg, "action": action, "limit": limit, "since": since, "until": until}
    params["before"] = SEQ_MAX + 1 if before is None else before
    params["prefix"] = "" if action is None else f"{action}."
    only = "" if action is None else f" AND {_ACTION}"
    kept = _kept(_COUNT, " AND prefix = %(prefix)s", "hub.audit_prefix_count", (10, 1440))
    whole = "SELECT NULL::text AS name, {low} AS low, max(last_seq) AS high FROM {counts}"
    if task is not None or session is not None:
        # the counts know no task or session, so they tell only where the period lies, not how far the page reaches
        parts, ranged = f"WITH kept AS ({kept})", whole.format(low="min(first_seq)", counts="kept")
    else:
        parts = _PARTS.format(kept=kept)
        ranged = _NAMED if action else whole.format(low="greatest(min(first_seq), max(reach))", counts="parts")
    ranges = connection.execute(
        f"{parts} SELECT folded.seq, found.name, found.low, found.high FROM hub.audit_count_cursor AS folded"
        f" LEFT JOIN ({ranged}) AS found ON found.low <= found.high WHERE folded.id = 1",
        {**params, **named(ends(floor(since, _SMALL), ceil(until, _SMALL), (_DAY,)))},
        prepare=False,
    ).fetchall()
    occurring = [item for item in ranges if item[2] is not None]
    params.update(
        task=task,
        session=session,
        folded=int(ranges[0][0]) if ranges else 0,
        names=[item[1] for item in occurring],
        lows=[item[2] for item in occurring],
        highs=[item[3] for item in occurring],
    )
    scope = "" if task is None else " AND task_id = %(task)s"
    scope += "" if session is None else " AND session_id = %(session)s"
    of = _OF_SCOPE if scope else _OF_WORKGROUP
    window = f" AND at >= %(since)s AND at < %(until)s AND {of['before']}"
    rows = f"SELECT {COLUMNS} FROM hub.audit WHERE org_id = %(org)s AND wg_id = %(wg)s AND {HIDDEN}{window}{scope}"
    newest = f"{of['newest']} LIMIT %(limit)s"
    if action is None:
        found = (
            f"SELECT {_PAGE} FROM {_PART} CROSS JOIN LATERAL"
            f" ({rows} AND {of['part']} AND {of['folded']} {newest}) AS page"
        )
    else:
        found = (
            f"SELECT {_PAGE} FROM (SELECT seq FROM ({_newest(window, scope)}) AS known ORDER BY seq DESC LIMIT %(limit)s)"
            " AS named"
            f" CROSS JOIN LATERAL (SELECT {COLUMNS} FROM hub.audit WHERE seq = named.seq) AS page"
        )
    return connection.execute(
        f"SELECT {_PAGE} FROM ({found}"
        f" UNION ALL ({rows}{only} AND {of['behind']} {newest})) AS page ORDER BY page.seq DESC"
        " LIMIT %(limit)s",
        params,
    ).fetchall()


_STEP = "SELECT hub.{step}(%s) FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
"""One step, and in the same statement `synchronous_commit` off for its transaction only (module docstring)."""
_FOLD = _STEP.format(step="audit_count_fold")
_CLOSE = _STEP.format(step="audit_count_close")


def fold(connection: Connection, rows: int = FOLD_ROWS) -> int:
    """One step of at most `rows` audit rows into the counts (`hub.audit_count_fold`) in its own transaction; the number
    of rows it took, -1 when another fold held the lock."""
    with connection.transaction():
        row = connection.execute(_FOLD, (rows,)).fetchone()
    # a function call always answers one row
    assert row is not None
    return int(row[0])


def close(connection: Connection) -> int:
    """Move the oldest day or seven days of a workgroup that is over (`hub.audit_count_close(false)`) in its own
    transaction; 1, 0 when none is left, -1 when a fold held the lock."""
    with connection.transaction():
        row = connection.execute(_CLOSE, (False,)).fetchone()
    # a function call always answers one row
    assert row is not None
    return int(row[0])


def run_fold(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """One pass of the job `audit.counts`: steps until the counts have reached the newest row (at most `FOLD_STEPS`),
    then until no part that is over is left to move (at most `CLOSE_STEPS`), each with a connection of its own and
    followed by `sleep` of the seconds it took (module docstring); the number of rows taken."""
    taken = 0
    for _ in range(FOLD_STEPS):
        started = time.monotonic()
        with context.pool.connection() as connection:
            step = fold(connection)
        taken += max(step, 0)
        if step < FOLD_ROWS:
            break
        sleep(time.monotonic() - started)
    for _ in range(CLOSE_STEPS):
        started = time.monotonic()
        with context.pool.connection() as connection:
            step = close(connection)
        if step < 1:
            break
        sleep(time.monotonic() - started)
    return taken
