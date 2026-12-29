"""The kept consumption figures of each task (ADR-477 section 4, ADR-1191; migration `20261229023000_task_figures`).

`hub.task_figure` holds one row per task with the figures a task list can be ordered by (`ORDERS`), so a page of such a
list is read from an index of its workgroup and no request adds them up. The trigger of `hub.task` gives a new task its
row: nothing consumed, never measured.

The job `consumption.task_figures` (`TaskFigures`) computes them every `SECONDS`, by the same sums as
`agent_hub.consumption.read.task_consumption`:

- of every task with a session that has not ended or ended within `SETTLED`: the last reports, samples and reservations
  of a session arrive after its end;
- of the next `WALK` tasks of a walk over all of them, which takes in everything else: a fold of old samples, a restored
  hub, a correction. The walk starts anew with the hub process.

So the figures of a list are those of the last pass, at most about `SECONDS` old for a task at work; the tab
"Consumption" of a task computes its own at the request."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption import prices
from agent_hub.consumption.read import SINCE, TOKENS, live_egress
from agent_hub.monitoring.rollup import BUCKET_SECONDS, SAMPLE_SECONDS

Connection = psycopg.Connection[Any]
Live = dict[UUID, list[tuple[str, str]]]
SECONDS = 30.0
"""The interval of the job: a running session changes the runtime of its task in every pass, and each change writes the
row and its index entries."""
SETTLED = timedelta(hours=1)
BATCH = 25
"""The most tasks of one statement."""
ENTITIES = 25
"""The most sessions and work VMs with live rollups of one statement: each has one rollup per five minutes since the
fold cursor, which stands about the raw retention (7 h) behind. With these bounds a batch takes some 10 ms (#4196)."""
SESSIONS = 100
"""The most sessions of the tasks of one statement, counted at the start of the pass; a task with more is read in parts.
Each session brings its usage, its totals and its reservations: 25 tasks of 200 sessions each took over 400 ms in one
statement, and with an empty page cache 250 sessions still took over 100 ms."""
TOTALS = 300
"""The most folded totals of one statement of a task read in parts: one row per session and work VM."""
AT_WORK = 300
"""The most sessions of one statement that looks for the tasks at work: with an empty page cache the disk decides, and
one statement over 35,900 sessions once took 132 ms."""
WALK = 1000
"""The tasks a pass takes of the walk."""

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

_LIVE_ENTITIES = (
    "SELECT s.task_id, l.entity_kind, l.entity_id FROM hub.metric_latest l CROSS JOIN LATERAL"
    " (SELECT s.task_id FROM hub.session s WHERE s.id = CASE l.entity_kind WHEN 'session' THEN l.entity_id::uuid"
    " ELSE l.session_id END OFFSET 0) s"
    f" WHERE l.entity_kind IN ('session', 'workvm') AND l.ts >= {SINCE}"
)
"""The sessions and work VMs sampled since the fold cursor with their task, so every one with a rollup not folded yet:
one row per entity from the newest samples (`hub.metric_latest`), never the raw ones. A work VM belongs to the session
of its newest sample, by the rule of the fold (`agent_hub.monitoring.rollup.owners`)."""
_LIVE = (
    "ents AS MATERIALIZED (SELECT * FROM unnest(%(kinds)s::text[], %(ids)s::text[], %(owners)s::uuid[])"
    " AS e(entity_kind, entity_id, task_id)),"
    " rolled AS MATERIALIZED (SELECT x.entity_kind, x.entity_id, x.task_id, r.* FROM ents x CROSS JOIN LATERAL"
    " (SELECT r.ts, r.samples, r.cpu_ratio_avg, r.mem_used_bytes_max, r.net_tx_bytes FROM hub.metric_rollup r"
    f" WHERE r.entity_kind = x.entity_kind AND r.entity_id = x.entity_id AND r.ts >= {SINCE} OFFSET 0) r),"
    " live AS (SELECT r.task_id,"
    f" sum(r.cpu_ratio_avg::float8 * least(r.samples * {SAMPLE_SECONDS}, {BUCKET_SECONDS})) AS cpu,"
    " max(r.mem_used_bytes_max)::bigint AS mem FROM rolled r GROUP BY r.task_id),"
    f" live_egress AS (SELECT r.task_id, sum({prices.AMOUNT_SQL}) AS amount"
    f" FROM ({live_egress('ents', 'task_id', 'true', rollups='rolled')}) r"
    " JOIN hub.market_price p ON p.id = r.price_id GROUP BY r.task_id)"
)
"""The rollups after the fold cursor of the entities of the batch, each entity's own by its key (`OFFSET 0`, as
`agent_hub.monitoring.rollup.ROLLUP`) and read once (`rolled`); per task their CPU core seconds and memory peak (`live`)
and the micro-USD of their egress (`live_egress`, each row rounded as `task_consumption` rounds it)."""
_USED = (
    f"SELECT coalesce(sum({' + '.join(f'u.{name}' for name in TOKENS)}), 0)::bigint AS tokens,"
    " coalesce(sum(u.cost_micro_usd), 0)::bigint AS value,"
    " coalesce(sum(floor(greatest(extract(epoch FROM coalesce(s.ended_at, %(now)s) - s.created_at), 0) * 1000)), 0)"
    "::bigint AS runtime"
    " FROM hub.session s LEFT JOIN hub.usage_counter u ON u.session_id = s.id WHERE"
)
"""The tokens, the comparison value and the runtime of the sessions `s` of a condition."""
_TOTAL = "SELECT sum(k.cpu_core_seconds) AS cpu, max(k.mem_peak_bytes) AS mem FROM hub.metric_total k WHERE k.task_id ="
_RESERVED = f"SELECT coalesce(sum({prices.AMOUNT_SQL}), 0) AS amount FROM"
_PRICED = "hub.reservation_counter r JOIN hub.market_price p ON p.id = r.price_id"
_KEPT_SUMS = (
    f" CROSS JOIN LATERAL ({_USED} s.task_id = t.id) su"
    f" CROSS JOIN LATERAL ({_TOTAL} t.id) st"
    f" CROSS JOIN LATERAL ({_RESERVED} hub.session s JOIN ({_PRICED}) ON r.session_id = s.id"
    " WHERE s.task_id = t.id) sr"
)
"""The sums of the stored rows of the task `t`: its sessions with their usage (`su`), its folded totals (`st`) and its
reservations (`sr`)."""
_FIGURES = {
    "tokens": "su.tokens",
    "value": "su.value",
    # null when never measured, never 0
    "core_time": (
        "CASE WHEN st.cpu IS NOT NULL OR lv.cpu IS NOT NULL"
        " THEN round(1000 * (coalesce(st.cpu, 0) + coalesce(lv.cpu, 0)))::bigint END"
    ),
    "memory_peak": "greatest(st.mem, lv.mem)",
    "runtime": "su.runtime",
    "equivalent": "(su.value + sr.amount + coalesce(le.amount, 0))::bigint",
}
"""The SQL of each figure over the sums of the task (`_KEPT_SUMS`), its live rollups `lv` and their egress `le`
(`_LIVE`)."""
_NOW = (
    f"SELECT t.id, {', '.join(f'{_FIGURES[name]} AS {KEPT[name]}' for name in ORDERS)}"
    " FROM hub.task t LEFT JOIN live lv ON lv.task_id = t.id LEFT JOIN live_egress le ON le.task_id = t.id"
    f"{_KEPT_SUMS} WHERE t.id = ANY(%(tasks)s)"
)
"""The figures of the tasks from `live`, `live_egress` and the stored rows."""
_KEEP = (
    f" UPDATE hub.task_figure f SET {', '.join(f'{column} = n.{column}' for column in KEPT.values())}"
    f" FROM now_is n WHERE f.task_id = n.id AND ({', '.join(f'f.{column}' for column in KEPT.values())})"
    f" IS DISTINCT FROM ({', '.join(f'n.{column}' for column in KEPT.values())})"
)
_REFRESH = f"WITH {_LIVE}, now_is AS MATERIALIZED ({_NOW}){_KEEP}"
"""The figures of a batch, computed and kept in one statement."""
_PART = (
    f"WITH {_LIVE} SELECT (SELECT l.cpu FROM live l), (SELECT l.mem FROM live l), (SELECT e.amount FROM live_egress e)"
)
"""The live sums of some entities of one task. Every rollup belongs to one entity and the egress is rounded per entity,
so the sums of the parts add up to those of the task, and its memory peak is the largest of theirs."""
_SESSION_IDS = "DECLARE sessions NO SCROLL CURSOR FOR SELECT s.id FROM hub.session s WHERE s.task_id = %s"
_NEXT_SESSIONS = f"FETCH {SESSIONS} FROM sessions"
"""The session IDs of one task, `SESSIONS` of them per statement; the cursor ends with its transaction."""
_STORED = (
    f"SELECT su.tokens, su.value, su.runtime, sr.amount FROM ({_USED} s.id = ANY(%(sessions)s)) su"
    f" CROSS JOIN ({_RESERVED} {_PRICED} WHERE r.session_id = ANY(%(sessions)s)) sr"
)
"""The sums of the stored rows of some sessions: tokens, value, runtime and reservations."""
_TOTALS_OF = (
    "DECLARE totals NO SCROLL CURSOR FOR"
    " SELECT k.cpu_core_seconds, k.mem_peak_bytes FROM hub.metric_total k WHERE k.task_id = %s"
)
_NEXT_TOTALS = f"FETCH {TOTALS} FROM totals"
"""The folded totals of one task, `TOTALS` of them per statement; the cursor ends with its transaction."""
_KEEP_ADDED = (
    "WITH su AS (SELECT %(tokens)s::bigint AS tokens, %(value)s::bigint AS value, %(runtime)s::bigint AS runtime),"
    " sr AS (SELECT %(reserved)s::numeric AS amount), le AS (SELECT %(egress)s::numeric AS amount),"
    " st AS (SELECT %(total_cpu)s::float8 AS cpu, %(total_mem)s::bigint AS mem),"
    " lv AS (SELECT %(live_cpu)s::float8 AS cpu, %(live_mem)s::bigint AS mem),"
    f" now_is AS (SELECT %(task)s::uuid AS id, {', '.join(f'{_FIGURES[name]} AS {KEPT[name]}' for name in ORDERS)}"
    f" FROM su, sr, le, st, lv){_KEEP}"
)
"""Keep the figures of one task from its added parts, by the same `_FIGURES`."""
_SESSIONS_OF = "SELECT s.task_id, count(*) FROM hub.session s WHERE s.task_id = ANY(%s) GROUP BY s.task_id"
_RUNNING = "DECLARE at_work NO SCROLL CURSOR FOR SELECT s.task_id FROM hub.session s WHERE s.ended_at IS NULL"
_ENDED = (
    "DECLARE at_work NO SCROLL CURSOR FOR SELECT s.task_id FROM hub.wg w CROSS JOIN LATERAL"
    " (SELECT s.task_id FROM hub.session s WHERE s.wg_id = w.id AND s.ended_at >= %s OFFSET 0) s"
)
"""The task of each session that runs, and of each that ended since a time, per workgroup on the index
`session_wg_ended`: a task once per session, because sorting them would read all of them for the first portion."""
_IN_ORDER = "SET LOCAL enable_seqscan = off; SET LOCAL enable_bitmapscan = off"
"""The cursors walk their index row by row: a bitmap or a scan of the table reads all matches, or all sessions, for one
portion, and the planner chooses them when many sessions match."""
_NEXT_AT_WORK = f"FETCH {AT_WORK} FROM at_work"
"""The next `AT_WORK` sessions of one of the two cursors, which ends with its transaction."""


def _no_jit(connection: Connection) -> None:
    """No JIT compilation for the rest of the transaction: it takes longer than any statement of the job."""
    connection.execute("SET LOCAL jit = off")


def order_key(order: str) -> str:
    """The SQL a list orders by over the kept row `f` (the expression of the indexes): a figure never measured is -1."""
    column = f"f.{KEPT[order]}"
    return f"coalesce({column}, -1)" if order in MEASURED else column


def picked(row: str = "f") -> str:
    """The columns of `ORDERS` of the kept row `row`."""
    return ", ".join(f"{row}.{KEPT[name]}" for name in ORDERS)


def live_entities(connection: Connection) -> Live:
    """Per task its sessions and work VMs with rollups not folded yet, as (`entity_kind`, `entity_id`)."""
    found: Live = {}
    with connection.transaction():
        _no_jit(connection)
        for task, kind, entity in connection.execute(_LIVE_ENTITIES, prepare=False).fetchall():
            found.setdefault(task, []).append((kind, entity))
    return found


def _sessions(connection: Connection, tasks: Sequence[UUID]) -> dict[UUID, int]:
    """The number of sessions of each of the tasks that has one, on the index `session_task`, `WALK` tasks at a time."""
    found: dict[UUID, int] = {}
    for start in range(0, len(tasks), WALK):
        some = list(tasks[start : start + WALK])
        with connection.transaction():
            _no_jit(connection)
            found.update(connection.execute(_SESSIONS_OF, (some,), prepare=False).fetchall())
    return found


def _batches(tasks: Sequence[UUID], live: Live, sessions: Mapping[UUID, int]) -> Iterator[list[UUID]]:
    """The tasks in batches of at most `BATCH` tasks, `ENTITIES` live entities and `SESSIONS` sessions, a task with more
    of them alone."""
    batch: list[UUID] = []
    entities = rows = 0
    for task in tasks:
        its_entities, its_rows = len(live.get(task, ())), sessions.get(task, 0)
        if batch and (len(batch) == BATCH or entities + its_entities > ENTITIES or rows + its_rows > SESSIONS):
            yield batch
            batch, entities, rows = [], 0, 0
        batch.append(task)
        entities, rows = entities + its_entities, rows + its_rows
    if batch:
        yield batch


def _named(entities: Sequence[tuple[str, str, UUID]]) -> dict[str, list[Any]]:
    """The values of `_LIVE` for (`entity_kind`, `entity_id`, `task_id`) of each entity."""
    return {name: [row[place] for row in entities] for place, name in enumerate(("kinds", "ids", "owners"))}


def _refresh_large(connection: Connection, task: UUID, entities: Sequence[tuple[str, str, UUID]], now: datetime) -> int:
    """Compute and keep the figures of one task with more than `ENTITIES` live entities or `SESSIONS` sessions; the
    number of changed rows. Its live sums are read in parts of `ENTITIES`, its session IDs, usage and reservations in
    parts of `SESSIONS` and its folded totals in parts of `TOTALS`, so no statement adds up the whole task.
    All reads see one snapshot: a fold that commits meanwhile is wholly in the stored rows or wholly in the live ones.
    The write follows in a transaction of its own, because a row changed since the snapshot would refuse it there."""

    def read(statement: str, values: Any) -> list[tuple[Any, ...]]:
        return connection.execute(statement, values, prepare=False).fetchall()

    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _no_jit(connection)
        live = [
            read(_PART, _named(entities[start : start + ENTITIES]))[0] for start in range(0, len(entities), ENTITIES)
        ]
        stored: list[tuple[Any, ...]] = []
        connection.execute(_SESSION_IDS, (task,), prepare=False)
        while some := read(_NEXT_SESSIONS, None):
            stored += read(_STORED, {"sessions": [row[0] for row in some], "now": now})
        folded: list[tuple[Any, ...]] = []
        connection.execute(_TOTALS_OF, (task,), prepare=False)
        while some := read(_NEXT_TOTALS, None):
            folded += some
    # a figure that was measured in no part stays null, never 0
    cpu, mem, egress = ([row[place] for row in live if row[place] is not None] for place in range(3))
    total_cpu, total_mem = ([row[place] for row in folded if row[place] is not None] for place in range(2))
    values = {
        "task": task,
        **{name: sum(row[place] for row in stored) for place, name in enumerate(("tokens", "value", "runtime"))},
        "reserved": sum(row[3] for row in stored),
        "total_cpu": sum(total_cpu) if total_cpu else None,
        "total_mem": max(total_mem, default=None),
        "live_cpu": sum(cpu) if cpu else None,
        "live_mem": max(mem, default=None),
        "egress": sum(egress),
    }
    with connection.transaction():
        return connection.execute(_KEEP_ADDED, values, prepare=False).rowcount


def refresh(connection: Connection, tasks: Sequence[UUID], now: datetime) -> int:
    """Compute the figures of the tasks at `now` and keep those that changed; the number of changed rows. Every batch
    is one statement in a transaction of its own, so it holds its rows no longer than it runs and a failure loses no
    batch before it; a task with more than `ENTITIES` live entities or `SESSIONS` sessions is read in parts
    (`_refresh_large`). The caller has no transaction open. Planned for its own values (`prepare=False`): a kept plan
    does not know how few tasks it is for."""
    live, sessions = live_entities(connection), _sessions(connection, tasks)
    changed = 0
    for batch in _batches(tasks, live, sessions):
        entities = [(kind, entity, task) for task in batch for kind, entity in live.get(task, ())]
        if len(entities) > ENTITIES or sessions.get(batch[0], 0) > SESSIONS:
            changed += _refresh_large(connection, batch[0], entities, now)
            continue
        values = {"tasks": batch, "now": now, **_named(entities)}
        with connection.transaction():
            _no_jit(connection)
            changed += connection.execute(_REFRESH, values, prepare=False).rowcount
    return changed


def at_work(connection: Connection, now: datetime) -> list[UUID]:
    """The tasks with a session that has not ended, or ended within `SETTLED`, in the order of their IDs; read in
    portions of `AT_WORK` sessions. The running ones come first: a session that ends between the two reads is in both,
    never in none."""
    found: set[UUID] = set()
    for declare, values in ((_RUNNING, None), (_ENDED, (now - SETTLED,))):
        with connection.transaction():
            _no_jit(connection)
            connection.execute(_IN_ORDER, prepare=False)
            connection.execute(declare, values, prepare=False)
            while some := connection.execute(_NEXT_AT_WORK, prepare=False).fetchall():
                found.update(row[0] for row in some)
    return sorted(found)


class TaskFigures:
    """The job `consumption.task_figures` (module docstring); it remembers where its walk stopped."""

    def __init__(self) -> None:
        self._after: UUID | None = None

    def __call__(self, context: Any) -> int:
        """One pass; the number of changed rows."""
        now = context.clock()
        with context.pool.connection() as connection:
            tasks = list(dict.fromkeys([*at_work(connection, now), *self._walk(connection)]))
            return refresh(connection, tasks, now)

    def _walk(self, connection: Connection) -> list[UUID]:
        with connection.transaction():
            found = connection.execute(
                "SELECT task_id FROM hub.task_figure WHERE %(after)s::uuid IS NULL OR task_id > %(after)s::uuid"
                " ORDER BY task_id LIMIT %(most)s",
                {"after": self._after, "most": WALK},
                prepare=False,
            ).fetchall()
        tasks = [row[0] for row in found]
        self._after = tasks[-1] if len(tasks) == WALK else None
        return tasks
