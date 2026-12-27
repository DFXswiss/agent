"""The kept counts of a workgroup's audit rows (V54, ADR-1191; migration `20261226113000_audit_counts`).

`hub.audit_count` holds, per workgroup, organization, action and result, the number of audit rows of each ten minutes
(`minutes` 10) and each UTC day (`minutes` 1440) with the smallest and largest `seq` among them. An audit row may name a
workgroup of another organization or none (`agent_hub.audit.placement`), so every read names both, as the lists do.

The job `audit.counts` (`fold`) takes the rows in the order of `seq`, and `hub.audit_count_cursor` names the last
row it took: the chain is written in that order under the audit lock, so no row at or below the cursor appears later.
The rows no list shows (`query.HIDDEN`) and those without a workgroup or an organization are left out.

- `grouped` counts a period: whole days and ten minutes from the counts, the rows behind the cursor and the parts of ten
  minutes at both ends from the audit itself. It reads the cursor first and gives it to the counting statement as a
  bound of its own: the cursor only moves forward, so the bound leaves no row out, and with it the plan reads only
  the rows behind it. For the same reason the statement is never prepared (`prepare=False`, as
  `agent_hub.prflow.view.read`): a plan kept for all values knows neither the bound nor the period and read every
  row of the period, 83 to 110 ms instead of 4 to 5 ms at 500,000 rows.
- `scoped` counts the rows of a task or a session from the index of that scope alone.
- `page` reads one page. The counts name the actions that occur in the period and between which `seq` their rows lie, so
  a rare or absent action, or a period far back, reads no row outside of it. A page of an action or a group finds its
  newest rows over all of its actions in an index first (`audit_wg_action`, or that of the task or session) and then
  reads only those from the table. The counts also tell from which `seq` on the period holds a page of matching rows,
  so a group of many actions looks at no older row in any of them (`_REACH`).

All answer exactly what the audit holds in the same snapshot."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from agent_hub.audit.query import COLUMNS, HIDDEN, SEQ_MAX

Connection = psycopg.Connection[Any]
FOLD_SECONDS = 10.0
"""The interval of the job `audit.counts` (`run_fold`)."""
FOLD_ROWS = 1_000
"""At most this many audit rows go into the counts per statement (`hub.audit_count_fold`): the commit of a step of 5,000
wrote so much at once that it took 151 ms on a busy disk (ADR-1191)."""
FOLD_STEPS = 1_000
"""At most this many statements per pass of the job, each its own transaction: a million rows, so a restored hub, whose
counts start empty, catches up within a few passes."""
_ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)
_END = datetime.max.replace(tzinfo=UTC)
"""The last time there is: no whole ten minutes or day begin after it."""
_SMALL = timedelta(minutes=10)
_DAY = timedelta(days=1)
_ACTION = "(action = %(action)s OR left(action, length(%(action)s) + 1) = %(action)s || '.')"
"""The action or its dotted group, as every audit list filters it (`agent_hub.audit.query.list_audit`)."""
_FOLDED = "(SELECT seq FROM hub.audit_count_cursor WHERE id = 1)"
_PART = "unnest(%(names)s::text[], %(lows)s::bigint[], %(highs)s::bigint[]) AS part (name, low, high)"
_REACH = (
    "(SELECT max(first_seq) FROM (SELECT first_seq, sum(rows) OVER (ORDER BY first_seq DESC) AS total FROM kept"
    " WHERE start >= %(since)s AND start + make_interval(mins => minutes) <= %(until)s"
    " AND last_seq < %(before)s::bigint) AS newest WHERE total >= %(limit)s)"
)
"""The largest `seq` at or after which the counts lying wholly in the period and below `before` hold a page of rows;
NULL when they hold less."""
_PAGE = ", ".join(f"page.{name.strip()}" for name in COLUMNS.split(","))


def _floor(at: datetime, width: timedelta) -> datetime:
    return at - (at - _ORIGIN) % width


def _ceil(at: datetime, width: timedelta) -> datetime:
    step = (_ORIGIN - at) % width
    return at + step if step <= _END - at else _END


def _days(low: datetime, high: datetime) -> dict[str, datetime]:
    """The whole days `[day_from, day_to)` between two ends of ten minutes; without one both are `high`."""
    day_from, day_to = _ceil(low, _DAY), _floor(high, _DAY)
    if day_from >= day_to:
        day_from = day_to = high
    return {"low": low, "high": high, "day_from": day_from, "day_to": day_to}


def _kept(columns: str, only: str) -> str:
    """The counts of `[low, high)`: ten minutes before and after the whole days, and the days."""
    arm = (
        f"SELECT {columns} FROM hub.audit_count WHERE wg_id = %(wg)s AND org_id = %(org)s{only}"
        " AND minutes = {minutes} AND start >= %({low})s AND start < %({high})s"
    )
    return " UNION ALL ".join(
        arm.format(minutes=minutes, low=low, high=high)
        for minutes, low, high in ((10, "low", "day_from"), (1440, "day_from", "day_to"), (10, "day_to", "high"))
    )


def grouped(
    connection: Connection, org: Any, wg: Any, since: datetime, until: datetime, *, action: str | None, limit: int
) -> list[tuple[Any, ...]]:
    """The audit rows of the workgroup in `[since, until)` per action and result with their number, largest first (ties
    by the values), at most `limit` (module docstring)."""
    low, high = _ceil(since, _SMALL), _floor(until, _SMALL)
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
    arms = (
        raw.format(part="at >= %(since)s AND at < %(low)s"),
        raw.format(part="at >= %(high)s AND at < %(until)s"),
        raw.format(part=f"seq > %(behind)s::bigint AND seq > {_FOLDED} AND at >= %(low)s AND at < %(high)s"),
        _kept("action, result, rows", only),
    )
    return connection.execute(
        "SELECT action, result, sum(rows)::bigint FROM ("
        + " UNION ALL ".join(f"({arm})" for arm in arms)
        + ") AS counted GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2 LIMIT %(limit)s",
        {**params, **_days(low, high)},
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
    alone (`20261226174500_audit_scope_indexes`); only `task.rank`, whose spread rows no list shows (`query.HIDDEN`), is
    read from the table."""
    where = "org_id = %(org)s AND wg_id = %(wg)s AND at >= %(since)s AND at < %(until)s"
    where += "" if task is None else " AND task_id = %(task)s"
    where += "" if session is None else " AND session_id = %(session)s"
    where += "" if action is None else f" AND {_ACTION}"
    arms = " UNION ALL ".join(
        f"(SELECT action, result, count(*) AS rows FROM hub.audit WHERE {where} AND {part} GROUP BY 1, 2)"
        for part in ("action <> 'task.rank'", f"action = 'task.rank' AND {HIDDEN}")
    )
    params = {"org": org, "wg": wg, "since": since, "until": until, "task": task, "session": session, "action": action}
    return connection.execute(
        f"SELECT action, result, sum(rows)::bigint FROM ({arms}) AS counted GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2"
        " LIMIT %(limit)s",
        {**params, "limit": limit},
    ).fetchall()


def _newest(window: str, scope: str) -> str:
    """The `seq` of the newest counted rows of the occurring actions, at most a page per action or, in a task or
    session, in all. Only an index is read: just `task.rank`, whose spread rows no list shows, is looked up in
    the table."""
    where = f"org_id = %(org)s AND wg_id = %(wg)s{window}{scope} AND seq <= %(folded)s::bigint"
    ranges = "AND seq >= part.low AND seq <= part.high ORDER BY seq DESC LIMIT %(limit)s"
    arms = []
    for named, only in (("<> 'task.rank'", ""), ("= 'task.rank'", f" AND {HIDDEN}")):
        if scope:
            inner = f"SELECT seq FROM hub.audit WHERE {where} AND action = ANY(%(names)s::text[])"
            inner += f" AND action {named}{only}"
            arms.append(f"SELECT seq FROM ({inner} ORDER BY seq DESC OFFSET 0) AS one LIMIT %(limit)s")
        else:
            inner = f"SELECT seq FROM hub.audit WHERE {where} AND action = part.name{only} {ranges}"
            arms.append(f"SELECT one.seq FROM {_PART} CROSS JOIN LATERAL ({inner}) AS one WHERE part.name {named}")
    return " UNION ALL ".join(f"({arm})" for arm in arms)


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
    the rows: up to that cursor inside the ranges, behind it directly. A fold between both changes nothing."""
    params: dict[str, Any] = {"org": org, "wg": wg, "action": action, "limit": limit, "since": since, "until": until}
    params["before"] = SEQ_MAX if before is None else before
    only = "" if action is None else f" AND {_ACTION}"
    key = "NULL::text" if action is None else "action"
    kept = _kept("action, minutes, start, rows, first_seq, last_seq", only)
    # the counts know no task or session, so only the page of a whole workgroup knows how far it reaches
    reach = _REACH if action is not None and task is None and session is None else "NULL"
    ranges = connection.execute(
        f"WITH kept AS MATERIALIZED ({kept}) SELECT folded.seq, found.name, found.low, found.high"
        " FROM hub.audit_count_cursor AS folded LEFT JOIN"
        f" (SELECT {key} AS name, greatest(min(first_seq), {reach}) AS low, max(last_seq) AS high FROM kept GROUP BY 1)"
        " AS found ON found.low <= found.high WHERE folded.id = 1",
        {**params, **_days(_floor(since, _SMALL), _ceil(until, _SMALL))},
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
    window = " AND at >= %(since)s AND at < %(until)s AND seq < %(before)s::bigint"
    rows = f"SELECT {COLUMNS} FROM hub.audit WHERE org_id = %(org)s AND wg_id = %(wg)s AND {HIDDEN}{window}{scope}"
    newest = "ORDER BY seq DESC LIMIT %(limit)s"
    if action is None:
        found = (
            f"SELECT {_PAGE} FROM {_PART} CROSS JOIN LATERAL"
            f" ({rows} AND seq >= part.low AND seq <= part.high AND seq <= %(folded)s::bigint {newest}) AS page"
        )
    else:
        found = (
            f"SELECT {_PAGE} FROM (SELECT seq FROM ({_newest(window, scope)}) AS known {newest}) AS named"
            f" CROSS JOIN LATERAL (SELECT {COLUMNS} FROM hub.audit WHERE seq = named.seq) AS page"
        )
    return connection.execute(
        f"SELECT {_PAGE} FROM ({found}"
        f" UNION ALL ({rows}{only} AND seq > %(folded)s::bigint {newest})) AS page ORDER BY page.seq DESC"
        " LIMIT %(limit)s",
        params,
    ).fetchall()


def fold(connection: Connection, rows: int = FOLD_ROWS) -> int:
    """One step of at most `rows` audit rows into the counts (`hub.audit_count_fold`) in its own transaction; the number
    of rows it took, -1 when another fold held the lock."""
    with connection.transaction():
        row = connection.execute("SELECT hub.audit_count_fold(%s)", (rows,)).fetchone()
    # a function call always answers one row
    assert row is not None
    return int(row[0])


def run_fold(context: Any) -> int:
    """One pass of the job `audit.counts`: steps until the counts have reached the newest row (at most `FOLD_STEPS`);
    the number of rows taken."""
    taken = 0
    with context.pool.connection() as connection:
        for _ in range(FOLD_STEPS):
            step = fold(connection)
            taken += max(step, 0)
            if step < FOLD_ROWS:
                break
    return taken
