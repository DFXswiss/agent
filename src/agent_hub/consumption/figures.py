"""The kept consumption figures of each task (ADR-477 section 4, ADR-1191; migration `20261229023000_task_figures`).

`hub.task_figure` holds one row per task with the figures a task list can be ordered by (`ORDERS`), so a page of such a
list is read from an index of its workgroup and no request adds them up. The trigger of `hub.task` gives a new task its
row: nothing consumed, never measured.

The job `consumption.task_figures` (`TaskFigures`) computes them every `SECONDS`, by the same sums as
`agent_hub.consumption.read.task_consumption`:

- of every task with a session that has not ended or ended within `SETTLED`: the last reports, samples and reservations
  of a session arrive after its end;
- of the next tasks of a walk over all of them, `WALK_BATCHES` batches a pass, which takes in everything else: a fold of
  old samples, a restored hub, a correction. The walk starts anew with the hub process.

So the figures of a list are those of the last pass, at most about `SECONDS` old for a task at work; the tab
"Consumption" of a task computes its own at the request."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption import prices
from agent_hub.consumption.read import OF_TASK, SINCE, TOKENS, live_egress
from agent_hub.monitoring.rollup import BUCKET_SECONDS, SAMPLE_SECONDS

Connection = psycopg.Connection[Any]
SECONDS = 30.0
"""The interval of the job: a running session changes the runtime of its task in every pass, and each change writes the
row and its index entries."""
SETTLED = timedelta(hours=1)
BATCH = 100
"""The tasks of one statement."""
WALK_BATCHES = 10

ORDERS = ("tokens", "value", "core_time", "memory_peak", "runtime", "equivalent")
"""The figures a task list can be ordered by (ADR-477 sections 4 and 7; `agent_hub.tasks.read.list_tasks`), each an
integer: tokens, the comparison value in micro-USD, the CPU core time in core milliseconds, the memory peak in bytes,
the runtime of the sessions in milliseconds and the USD equivalent in micro-USD; the CPU and the memory are null when
never measured (never 0, ordered last)."""
KEPT = {
    "tokens": "tokens",
    "value": "value_micro_usd",
    "core_time": "core_ms",
    "memory_peak": "memory_peak_bytes",
    "runtime": "runtime_ms",
    "equivalent": "equivalent_micro_usd",
}
"""The column of `hub.task_figure` of each figure of `ORDERS`."""
MEASURED = ("core_time", "memory_peak")

_ENTITIES = (
    "ents AS (SELECT 'session'::text AS entity_kind, s.id::text AS entity_id, s.task_id FROM hub.session s"
    " WHERE s.task_id = ANY(%(tasks)s)"
    " UNION SELECT 'workvm', m.entity_id, s.task_id FROM hub.metric_sample m"
    " JOIN hub.session s ON s.id = m.session_id WHERE m.entity_kind = 'workvm' AND s.task_id = ANY(%(tasks)s))"
)
"""The sessions and work VMs of the tasks (a work VM through the sessions its raw samples name)."""
_LIVE = (
    "live AS (SELECT x.task_id,"
    f" sum(r.cpu_ratio_avg::float8 * least(r.samples * {SAMPLE_SECONDS}, {BUCKET_SECONDS})) AS cpu,"
    " max(r.mem_used_bytes_max)::bigint AS mem FROM hub.metric_rollup r JOIN ents x"
    " ON x.entity_kind = r.entity_kind AND x.entity_id = r.entity_id"
    f" WHERE r.ts >= {SINCE} GROUP BY x.task_id),"
    f" live_egress AS (SELECT r.task_id, sum({prices.AMOUNT_SQL}) AS amount"
    f" FROM ({live_egress('ents', 'task_id', OF_TASK)}) r"
    " JOIN hub.market_price p ON p.id = r.price_id GROUP BY r.task_id)"
)
"""Per task the CPU core seconds and the memory peak of the rollups after the fold cursor (`live`) and the micro-USD of
their egress (`live_egress`, each row rounded as `task_consumption` rounds it)."""
_USAGE = "FROM hub.session s JOIN hub.usage_counter u ON u.session_id = s.id WHERE s.task_id = t.id"
_STORED = "FROM hub.metric_total k WHERE k.task_id = t.id"
_FIGURES = {
    "tokens": f"(SELECT coalesce(sum({' + '.join(f'u.{name}' for name in TOKENS)}), 0) {_USAGE})::bigint",
    "value": f"(SELECT coalesce(sum(u.cost_micro_usd), 0) {_USAGE})::bigint",
    # null when never measured (the sum and the maximum of nothing), never 0
    "core_time": (
        f"round(1000 * (SELECT sum(part) FROM (SELECT k.cpu_core_seconds AS part {_STORED}"
        " UNION ALL SELECT lv.cpu) parts))::bigint"
    ),
    "memory_peak": f"(SELECT max(part) FROM (SELECT k.mem_peak_bytes AS part {_STORED} UNION ALL SELECT lv.mem) parts)",
    "runtime": (
        "(SELECT coalesce(sum(floor(greatest(extract(epoch FROM coalesce(s.ended_at, %(now)s) - s.created_at), 0)"
        " * 1000)), 0) FROM hub.session s WHERE s.task_id = t.id)::bigint"
    ),
    "equivalent": (
        f"((SELECT coalesce(sum(u.cost_micro_usd), 0) {_USAGE})"
        f" + (SELECT coalesce(sum({prices.AMOUNT_SQL}), 0) FROM hub.reservation_counter r"
        " JOIN hub.session s ON s.id = r.session_id JOIN hub.market_price p ON p.id = r.price_id"
        " WHERE s.task_id = t.id) + coalesce(le.amount, 0))::bigint"
    ),
}
"""The SQL of each figure over the task row `t`, its live rollups `lv` and their egress `le` (`_LIVE`)."""
_REFRESH = (
    f"WITH {_ENTITIES}, {_LIVE},"
    f" now_is AS MATERIALIZED (SELECT t.id, {', '.join(f'{_FIGURES[name]} AS {KEPT[name]}' for name in ORDERS)}"
    " FROM hub.task t LEFT JOIN live lv ON lv.task_id = t.id LEFT JOIN live_egress le ON le.task_id = t.id"
    " WHERE t.id = ANY(%(tasks)s))"
    f" UPDATE hub.task_figure f SET {', '.join(f'{column} = n.{column}' for column in KEPT.values())}"
    f" FROM now_is n WHERE f.task_id = n.id AND ({', '.join(f'f.{column}' for column in KEPT.values())})"
    f" IS DISTINCT FROM ({', '.join(f'n.{column}' for column in KEPT.values())})"
)
_AT_WORK = (
    "SELECT s.task_id FROM hub.session s WHERE s.ended_at IS NULL"
    " UNION SELECT s.task_id FROM hub.wg w JOIN hub.session s ON s.wg_id = w.id AND s.ended_at >= %s"
    " ORDER BY 1"
)
"""The tasks whose figures still change, the ended sessions per workgroup on the index `session_wg_ended`."""


def order_key(order: str) -> str:
    """The SQL a list orders by over the kept row `f` (the expression of the indexes): a figure never measured is -1."""
    column = f"f.{KEPT[order]}"
    return f"coalesce({column}, -1)" if order in MEASURED else column


def picked(row: str = "f") -> str:
    """The columns of `ORDERS` of the kept row `row`."""
    return ", ".join(f"{row}.{KEPT[name]}" for name in ORDERS)


def refresh(connection: Connection, tasks: Sequence[UUID], now: datetime) -> int:
    """Compute the figures of the tasks at `now` and keep those that changed, `BATCH` tasks a statement; the number of
    changed rows. Planned for its own values (`prepare=False`): a kept plan does not know how few tasks it is for."""
    changed = 0
    for start in range(0, len(tasks), BATCH):
        with connection.transaction():
            found = connection.execute(
                _REFRESH, {"tasks": list(tasks[start : start + BATCH]), "now": now}, prepare=False
            )
            changed += found.rowcount
    return changed


def at_work(connection: Connection, now: datetime) -> list[UUID]:
    """The tasks with a session that has not ended, or ended within `SETTLED`."""
    return [row[0] for row in connection.execute(_AT_WORK, (now - SETTLED,)).fetchall()]


class TaskFigures:
    """The job `consumption.task_figures` (module docstring); it remembers where its walk stopped."""

    def __init__(self) -> None:
        self._after: UUID | None = None

    def __call__(self, context: Any) -> int:
        """One pass; the number of changed rows."""
        now = context.clock()
        with context.pool.connection() as connection:
            changed = refresh(connection, at_work(connection, now), now)
            return changed + refresh(connection, self._walk(connection), now)

    def _walk(self, connection: Connection) -> list[UUID]:
        most = BATCH * WALK_BATCHES
        found = connection.execute(
            "SELECT task_id FROM hub.task_figure WHERE %(after)s::uuid IS NULL OR task_id > %(after)s::uuid"
            " ORDER BY task_id LIMIT %(most)s",
            {"after": self._after, "most": most},
            prepare=False,
        ).fetchall()
        tasks = [row[0] for row in found]
        self._after = tasks[-1] if len(tasks) == most else None
        return tasks
