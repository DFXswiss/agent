"""The kept figures of each session (V54, ADR-1191; migrations `20261226123000_session_figures` and
`20261226190500_session_figure_identity`, `20261227042814_session_figure_waiting`,
`20261227073010_session_figure_locked`).

`hub.session_figure` holds one row per session with its usage counters, its charged amount, its runtime once it ended
and its operation counts; `hub.session_figure_delta` the changes the triggers of `hub.session`, `hub.usage_counter`,
`hub.charge` and `hub.operation` inserted since the last fold. A session's figures are its row plus its delta rows, and
while it runs its runtime is counted to now.

- `total` sums the sessions a workgroup started in a period: one read of the index `session_figure_wg` over them.
- `of_sessions` and `of_tasks` give the figures of a page's sessions, or their sums per task of the page.

`total` and `of_tasks` are never prepared (`prepare=False`, as `agent_hub.prflow.view.read`): a plan kept for all
values does not know how much of the workgroup the period holds, and read the whole period for the tasks of a page,
29 instead of 6 ms for 200 tasks of 40,000 sessions.

No read counts an operation or a charge, so its work is the number of sessions, and the figures are those of the tables
themselves in the same snapshot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]
FIGURES = (
    "requests",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cost_micro_usd",
    "charged_micro_usd",
    "runtime_ms",
    "operations",
    "failed_operations",
)
"""The figures of a session, a task and the total in the order every read here answers them."""
FOLD_SECONDS = 10.0
"""The interval of the job `analysis.session_figures` (`run_fold`)."""
FOLD_ROWS = 1_000
"""At most this many delta rows per step of the fold (`hub.session_figure_fold`): each may write another session's row
and its index entries again, and a step of 5,000 took up to 142 ms (ADR-1191)."""
FOLD_STEPS = 1_000
"""At most this many steps per pass of the job, each its own transaction: a million delta rows, so the hub catches up
after a standstill of the job. A restore folds its delta rows itself (`agent_hub.backup.restore`)."""
_KEPT = tuple("ended_ms" if name == "runtime_ms" else name for name in FIGURES)
_PERIOD = "f.wg_id = %(wg)s AND f.started_at >= %(since)s AND f.started_at < %(until)s"
_RUNNING = "(extract(epoch FROM %(now)s - s.created_at) * 1000)::bigint"
"""The runtime of a session without an end."""


def _sums(prefix: str) -> str:
    return ", ".join(f"sum({prefix}{name}) AS {name}" for name in _KEPT)


def total(
    connection: Connection, wg: Any, since: datetime, until: datetime, now: datetime
) -> tuple[int, int, tuple[int, ...]]:
    """The sessions the workgroup started in `[since, until)`: their number, the number of their tasks and the sums of
    their `FIGURES`."""
    names = ", ".join(_KEPT)
    added = ", ".join(f"coalesce(sum({name}), 0)::bigint" for name in _KEPT)
    only_runtime = ", ".join("sum(" + _RUNNING + ")" if name == "ended_ms" else "0" for name in _KEPT)
    nothing = ", ".join("0" for _ in _KEPT)
    # the tasks are counted by themselves: sums per task would keep every figure of every task in memory
    row = connection.execute(
        f"SELECT coalesce(sum(sessions), 0)::bigint, coalesce(sum(tasks), 0)::bigint, {added} FROM ("
        f"SELECT count(*) AS sessions, 0 AS tasks, {_sums('f.')} FROM hub.session_figure f WHERE {_PERIOD}"
        f" UNION ALL SELECT 0, count(*), {nothing} FROM (SELECT FROM hub.session_figure f WHERE {_PERIOD}"
        " GROUP BY f.task_id) AS task"
        f" UNION ALL SELECT 0, 0, {_sums('d.')} FROM hub.session_figure_delta d"
        f" JOIN hub.session_figure f ON f.session_id = d.session_id WHERE {_PERIOD}"
        f" UNION ALL SELECT 0, 0, {only_runtime} FROM hub.session s WHERE s.wg_id = %(wg)s AND s.ended_at IS NULL"
        f" AND s.created_at >= %(since)s AND s.created_at < %(until)s) AS part (sessions, tasks, {names})",
        {"wg": wg, "since": since, "until": until, "now": now},
        prepare=False,
    ).fetchone()
    # an aggregate without a group always answers one row
    assert row is not None
    return int(row[0]), int(row[1]), tuple(int(value) for value in row[2:])


def _each(where: str) -> str:
    """One row per session of `where` with its session, task and `FIGURES`."""
    values = ", ".join(
        f"CASE WHEN s.ended_at IS NULL THEN {_RUNNING} ELSE f.ended_ms + coalesce(late.ended_ms, 0) END AS runtime_ms"
        if name == "runtime_ms"
        else f"f.{name} + coalesce(late.{name}, 0) AS {name}"
        for name in FIGURES
    )
    return (
        f"SELECT f.session_id, f.task_id, {values} FROM hub.session_figure f JOIN hub.session s ON s.id = f.session_id"
        f" LEFT JOIN LATERAL (SELECT {_sums('d.')} FROM hub.session_figure_delta d WHERE d.session_id = f.session_id)"
        f" AS late ON true WHERE {where}"
    )


def of_sessions(connection: Connection, sessions: Sequence[Any], now: datetime) -> Mapping[Any, tuple[int, ...]]:
    """The `FIGURES` of each of the sessions."""
    rows = connection.execute(_each("f.session_id = ANY(%(sessions)s)"), {"sessions": list(sessions), "now": now})
    return {row[0]: tuple(int(value) for value in row[2:]) for row in rows}


def of_tasks(
    connection: Connection, wg: Any, tasks: Sequence[Any], since: datetime, until: datetime, *, now: datetime
) -> Mapping[Any, tuple[int, tuple[int, ...]]]:
    """For each of the tasks the number of its sessions the workgroup started in `[since, until)` and the sums of their
    `FIGURES`."""
    sums = ", ".join(f"sum({name})::bigint" for name in FIGURES)
    rows = connection.execute(
        f"SELECT task_id, count(*), {sums} FROM ({_each(f'f.task_id = ANY(%(tasks)s) AND {_PERIOD}')}) AS each"
        " GROUP BY task_id",
        {"wg": wg, "tasks": list(tasks), "since": since, "until": until, "now": now},
        prepare=False,
    )
    return {row[0]: (int(row[1]), tuple(int(value) for value in row[2:])) for row in rows}


_FOLD = (
    "SELECT hub.session_figure_fold(%s)"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
)
"""One step, and in the same statement `synchronous_commit` off for its transaction only (as `agent_hub.audit.counts`):
the changes and the figures change in that one transaction, so a crash of the database before the next flush of the
write-ahead log forgets the step as a whole, and the job takes the same changes again (ADR-1191)."""


def fold(connection: Connection) -> int:
    """One step of at most `FOLD_ROWS` delta rows into the rows of their sessions (`hub.session_figure_fold`) in its own
    transaction; the number of folded rows, -1 when another fold held the lock. It leaves the changes of a session
    whose row another transaction holds, so it waits for no writer. It looks at the first 20 times `FOLD_ROWS` changes
    of sessions with a row only: changes behind so many of held sessions wait for a later pass. The changes of sessions
    without a row are passed over without being counted, so many of them in front make a step longer."""
    with connection.transaction():
        row = connection.execute(_FOLD, (FOLD_ROWS,)).fetchone()
    # a function call always answers one row
    assert row is not None
    return int(row[0])


def run_fold(context: Any) -> int:
    """One pass of the job `analysis.session_figures`: steps until one finds fewer than `FOLD_ROWS` delta rows of
    sessions whose row is there and free (at most `FOLD_STEPS`); the number of folded rows, 0 when another
    fold held the lock."""
    folded = 0
    with context.pool.connection() as connection:
        for _ in range(FOLD_STEPS):
            step = fold(connection)
            folded += max(step, 0)
            if step < FOLD_ROWS:
                break
    return folded
