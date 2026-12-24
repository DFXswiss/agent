"""The previous release's `agent_hub.tasks.kept`, verbatim below this paragraph: the module as `develop` 8ca3a37
ran it before #2239 (part 1 of ADR-108 section 1b, #2196). The tests of a rollout and a rollback
(`test_kept_counts.py`, Review 2 of #2239, finding 1) run its job and reads against the schema of #2239, as a hub of the
previous release does while this one is migrated in or after it is rolled back. Not imported by the hub.

The counts of the task counters the hub keeps as tasks change (ADR-108 section 1b; ADR-1191, inventory V67).

The counters (`agent_hub.tasks.read.count_tasks`) read every task of their workgroups with its attention record on
each request; at 100,000 tasks single requests passed 100 ms. Here the hub keeps the counts outside the request path
(migration `20261223094944_task_counts_kept`):

- **Mark.** Every write of a counted property stamps its own row with its transaction (`count_xid` of `hub.task` and
  `hub.task_attention`, set by the triggers `task_zcount_mark` and `task_attention_count_mark`). No writer reads or
  locks another row for it, so no lock order changes and no counter row is hot.
- **Fold** (`fold_step`). The job `tasks.counts` (`run`), the only writer of the kept counts, reads the tasks marked at
  or above the watermark, derives each one's key as it is now (`KEY_SQL`), compares it with the key it last counted
  for the task (`hub.task_count_key`) and adds the difference to the counts (`hub.task_count`, and
  `hub.task_count_closed` for the closed tasks per quarter hour). A round takes the oldest running transaction of its
  first snapshot (`pg_snapshot_xmin`) and, once every marked task is folded in steps of `FOLD_BATCH`, makes it the
  watermark: a task marked by a transaction the round did not see carries a mark at or above it.
- **Read** (`counted_rows`). One statement - one snapshot - reads whether every counted workgroup is `ready`, its kept
  counts, and the tasks marked at or above the watermark with their key now and the key last counted; the counts are
  corrected by the difference, so the answer is the count of the request's own snapshot. None when the request must
  take the present read: a workgroup not `ready`, more than `READ_PENDING_MAX` marked tasks, or a day that does not
  start on a quarter hour of UTC.
- **Backfill** (`build_step`). A workgroup that is `building` is counted in steps of `BUILD_BATCH` tasks along the
  index `task_wg`; its last step folds, at the same snapshot, every task of it marked since the backfill began
  (`since_xmin`) and sets it `ready`.
- **Drift** (`check`). Once per `CHECK_INTERVAL` the job counts one ready workgroup fully and compares it, in one
  snapshot (`REPEATABLE READ`), with what a request reads; a difference is logged, counted and starts a new backfill
  under the next generation.
- **State** (`status`): `GET /v1/orgs/{org}/tasks/counts/status`.

A step that fails is rolled back whole; the job counts the failed steps in a row (`attempts`, the error's class) and
waits `BACKOFF_SECONDS` before the next pass. Nothing is deleted (rule E-66): a count that falls to zero stays a row.
The job runs whatever a feature switch says (ADR-1191 section 6: a repair is never behind one).
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import CLOSED, DONE
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction

LOG = logging.getLogger("agent_hub.tasks.kept")
Connection = psycopg.Connection[Any]

FOLD_BATCH = 1000
"""The marked tasks one fold step takes at most."""
BUILD_BATCH = 2000
"""The tasks one backfill step counts at most."""
READ_PENDING_MAX = 1000
"""The marked tasks a request corrects the kept counts by at most; with more it takes the present read."""
PASS_STEPS = 50
"""The steps of one pass of the job."""
PAUSE_SECONDS = 0.01
"""The pause after each step: the job runs in the hub's process beside its requests (as `workitems.follow`)."""
INTERVAL_SECONDS = 1.0
"""The time between two passes: a change is folded within about a second."""
CHECK_INTERVAL = timedelta(hours=24)
"""How often each ready workgroup is counted fully against its kept counts."""
BACKOFF_SECONDS = (1, 2, 4, 8, 16, 32, 60)
"""The pause after the first, second, ... failed step in a row."""
SLOT = timedelta(minutes=15)
"""The width of the quarter hours of `hub.task_count_closed`: every time zone of today starts its day on one."""
SLOT_ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)
JOB_LOCK_SQL = "SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('hub.tasks.counts', 0))"
"""The job's advisory lock: one pass at a time over every hub process; the other skips at once."""
BUILDING, READY = "building", "ready"
XMIN_SQL = "SELECT pg_catalog.pg_snapshot_xmin(pg_catalog.pg_current_snapshot())::text::bigint"
"""The oldest transaction still running in the statement's snapshot: every transaction below it has ended."""
CLUSTER_SQL = "(pg_catalog.pg_control_system()).system_identifier"
"""The system identifier of the database cluster: transaction numbers compare only within one cluster."""

KEY_SQL = (
    "t.state, t.status, t.urgency, COALESCE(a.category, ''), COALESCE(a.reason, ''),"
    f" CASE WHEN a.category = '{DONE}' AND a.reason = '{CLOSED}'"
    " THEN date_bin('15 minutes', a.since, TIMESTAMPTZ '2000-01-01 00:00:00+00') END"
)
"""The key of a task `t` with its attention record `a` (none: `''`) and, for a closed task, the quarter hour of UTC in
which its record entered `done/closed` - the six values `hub.task_count_key` keeps."""
XMAX_SQL = "pg_catalog.pg_snapshot_xmax(pg_catalog.pg_current_snapshot())::text::bigint"
"""The first transaction the statement's snapshot does not know yet: every mark this database wrote lies below it."""
MARKED_SQL = (
    "SELECT t.id FROM hub.task t WHERE t.count_xid >= {w} AND t.count_xid < " + XMAX_SQL + " UNION SELECT a.task_id"
    " FROM hub.task_attention a WHERE a.count_xid >= {w} AND a.count_xid < " + XMAX_SQL
)
"""The tasks marked at or above a watermark `{w}`: two ranges of the indexes `task_count_xid` and
`task_attention_count_xid` (migration `20261223094946_task_counts_kept_index`). A restore keeps the marks as exported
(the triggers write nothing while `agent_hub.restoring` is on, so a restored row is the exported row): a mark of the
source database may lie above every transaction of the restored one, and it counts as a mark only once this database's
transactions pass it - the backfill of every restored workgroup counts its tasks anyway."""

Key = tuple[str, str, str, str, str]
"""`(state, status, urgency, category, reason)`; `''` for a task without an attention record."""
ClosedKey = tuple[datetime, str, str, str]
"""`(slot, state, status, urgency)` of a closed task."""


@dataclass(frozen=True)
class Counted:
    """The key a task is counted under and its quarter hour (closed tasks only)."""

    key: Key
    slot: datetime | None

    @staticmethod
    def of(row: Sequence[Any]) -> Counted:
        return Counted(cast(Key, tuple(row[:5])), cast(datetime | None, row[5]))


@dataclass
class Counts:
    """Kept counts with their changes: per key, and per closed quarter hour."""

    main: Counter[Key]
    closed: Counter[ClosedKey]

    def add(self, counted: Counted | None, sign: int) -> None:
        if counted is None:
            return
        self.main[counted.key] += sign
        if counted.slot is not None:
            state, status, urgency = counted.key[:3]
            self.closed[(counted.slot, state, status, urgency)] += sign

    def change(self, old: Counted | None, new: Counted | None) -> None:
        if old != new:
            self.add(old, -1)
            self.add(new, 1)


def on_slot(today: datetime) -> bool:
    """Whether an instant is the start of a quarter hour of UTC (the start of a day in every time zone of today)."""
    return (today - SLOT_ORIGIN) % SLOT == timedelta(0)


# --- the read ---


_READ_TEMPLATE = (
    "WITH p AS (" + MARKED_SQL.format(w="%(w)s") + ")"
    " SELECT 0 AS part, NULL::text, NULL::text, NULL::text, NULL::text, NULL::text, NULL::timestamptz,"
    " count(*) FILTER (WHERE g.state = 'ready'), NULL::boolean, NULL::text, NULL::text, NULL::text, NULL::text,"
    " NULL::text, NULL::timestamptz FROM hub.task_count_wg g WHERE g.wg_id = ANY(%(wgs)s)"
    " UNION ALL SELECT 1, c.state, c.status, c.urgency, c.category, c.reason, NULL, sum(c.tasks), NULL, NULL, NULL,"
    " NULL, NULL, NULL, NULL FROM hub.task_count c WHERE c.wg_id = ANY(%(wgs)s) AND c.tasks > 0"
    " GROUP BY c.state, c.status, c.urgency, c.category, c.reason"
    " UNION ALL SELECT 2, c.state, c.status, c.urgency, NULL, NULL, {slot}, sum(c.tasks), NULL, NULL, NULL, NULL, NULL,"
    " NULL, NULL FROM hub.task_count_closed c WHERE c.wg_id = ANY(%(wgs)s) AND c.slot >= %(since)s AND c.tasks > 0"
    " GROUP BY c.state, c.status, c.urgency{slots}"
    " UNION ALL (SELECT 3, " + KEY_SQL + ", 1, k.generation IS NOT DISTINCT FROM g.generation,"
    " k.state, k.status, k.urgency, k.category, k.reason, k.slot"
    " FROM p JOIN hub.task t ON t.id = p.id AND t.wg_id = ANY(%(wgs)s)"
    " LEFT JOIN hub.task_attention a ON a.task_id = t.id LEFT JOIN hub.task_count_key k ON k.task_id = t.id"
    " LEFT JOIN hub.task_count_wg g ON g.wg_id = t.wg_id LIMIT %(pending)s)"
)
"""The read of the kept counts in one statement, so in one snapshot (module docstring): part 0 the counted workgroups
that are `ready`, part 1 the kept counts per key, part 2 the closed tasks per quarter hour at or after `since`, part 3
the tasks marked at or above the watermark `w` with their key now, whether the key last counted belongs to their
workgroup's generation, and that key. The watermark is a value of the statement, read just before it (`read_kept`):
as a sub-select its value is unknown to the planner when it plans the ranges of the marks, which it then estimates
with the default share of a range instead of the column's statistics."""

_READ_SQL = _READ_TEMPLATE.format(slot="%(since)s::timestamptz", slots="")
"""The read of a request: the closed tasks at or after `since` summed per state, status and urgency - the request
needs no quarter hour, and a sum per quarter hour gave one row per quarter hour with a close (thousands in the
seeded scene of inventory M-PR2196, 33 ms of a 40 ms statement at 100,000 tasks)."""
_READ_SLOTS_SQL = _READ_TEMPLATE.format(slot="c.slot", slots=", c.slot")
"""The read of the drift check: the closed tasks per quarter hour, as `full_counts` counts them."""

_WATERMARK_SQL = (
    f"SELECT watermark, cluster IS NOT DISTINCT FROM {CLUSTER_SQL} AND watermark <= {XMAX_SQL}"
    " FROM hub.task_count_job WHERE id = 1"
)
"""The watermark and whether it is this cluster's: a watermark copied from another cluster - another
system identifier, or a number above every transaction of this one - says nothing about the marks written here."""


@dataclass(frozen=True)
class Kept:
    """The kept counts of some workgroups at one snapshot, corrected by the marked tasks (`read_kept`)."""

    main: Counter[Key]
    closed: Counter[ClosedKey]


def read_kept(connection: Connection, wgs: Sequence[UUID], since: datetime, *, slots: bool = False) -> Kept | None:
    """The counts of the tasks of `wgs` at the statement's snapshot (`_READ_SQL`), with the closed ones per quarter
    hour at or after `since`; None when a workgroup is not `ready` or more than `READ_PENDING_MAX` tasks are marked.

    The watermark is read first, in its own snapshot: the job only raises it, so the statement after it reads the tasks
    marked since this watermark or a lower one - every task whose key changed since the job last counted it, and
    perhaps some it counted already, whose difference is zero. Without the job's row no workgroup is `ready`.
    `slots`: the closed tasks per quarter hour (the drift check); without, summed (`_READ_SQL`), and the closed counts
    are meaningful only summed over their quarter hours, as `counted_rows` sums them."""
    wanted = sorted(set(wgs))
    held = connection.execute(_WATERMARK_SQL).fetchone()
    if held is None:
        return None if wanted else Kept(Counter(), Counter())
    if not held[1]:
        # kept counts of another cluster: the job starts them again (`_job`); until then every task is read
        LOG.info("tasks.counts_foreign read")
        return None
    params = {"w": int(held[0]), "wgs": wanted, "since": since, "pending": READ_PENDING_MAX + 1}
    found = connection.execute(_READ_SLOTS_SQL if slots else _READ_SQL, params).fetchall()
    counts = Counts(Counter(), Counter())
    pending = 0
    for row in found:
        part = row[0]
        if part == 0:
            if int(row[7]) != len(wanted):
                return None
        elif part == 1:
            counts.main[cast(Key, tuple(row[1:6]))] += int(row[7])
        elif part == 2:
            counts.closed[(row[6], row[1], row[2], row[3])] += int(row[7])
        else:
            pending += 1
            old = Counted.of(row[9:15]) if row[8] and row[9] is not None else None
            counts.change(_since(old, since), _since(Counted.of(row[1:7]), since))
    if pending > READ_PENDING_MAX:
        LOG.info("tasks.counts_pending marked=%d over=%d", pending, READ_PENDING_MAX)
        return None
    return Kept(counts.main, counts.closed)


def _since(counted: Counted | None, since: datetime) -> Counted | None:
    """A key as the read counts it: the quarter hour only when it lies at or after `since` (part 2 reads only those)."""
    if counted is None or counted.slot is None or counted.slot >= since:
        return counted
    return Counted(counted.key, None)


def counted_rows(
    connection: Connection, wgs: Sequence[UUID], *, state: str | None, today: datetime
) -> list[tuple[Any, ...]] | None:
    """The rows `agent_hub.tasks.read.count_tasks` aggregates - `(status, urgency, category, reason, fresh, count)` of
    the tasks of `wgs` (with `state`: of that task state), `fresh` whether a closed task's record entered
    `done/closed` at or after `today` - from the kept counts, the same rows the present read groups (`read._counted`);
    None when the request must take the present read (module docstring)."""
    if not on_slot(today):
        return None
    kept = read_kept(connection, wgs, today)
    if kept is None:
        return None
    fresh: Counter[tuple[str, str]] = Counter()
    for (_slot, closed_state, status, urgency), count in kept.closed.items():
        if state is None or closed_state == state:
            fresh[(status, urgency)] += count
    grouped: Counter[tuple[str, str, str, str]] = Counter()
    for (key_state, status, urgency, category, reason), count in kept.main.items():
        if state is None or key_state == state:
            grouped[(status, urgency, category, reason)] += count
    rows: list[tuple[Any, ...]] = []
    for (status, urgency, category, reason), count in sorted(grouped.items()):
        if count <= 0:
            continue
        if category == "":
            rows.append((status, urgency, None, None, False, count))
            continue
        part = fresh[(status, urgency)] if (category, reason) == (DONE, CLOSED) else 0
        if part:
            rows.append((status, urgency, category, reason, True, part))
        if count - part:
            rows.append((status, urgency, category, reason, False, count - part))
    return rows


# --- the job ---


@dataclass(frozen=True)
class Job:
    """The job's one row, read under its lock."""

    watermark: int
    round_xmin: int | None
    round_cursor: UUID | None
    attempts: int
    failed_at: datetime | None


_FOREIGN_SQL = (
    f"cluster IS DISTINCT FROM {CLUSTER_SQL} OR watermark > {XMAX_SQL} OR round_xmin > {XMAX_SQL}"
    f" OR EXISTS (SELECT 1 FROM hub.task_count_wg g WHERE g.since_xmin > {XMAX_SQL})"
)
"""Whether the job's state is another cluster's: another system identifier, or a transaction number - the watermark,
the round's `xmin`, a backfill's `since_xmin` - above every transaction of this cluster. A number this cluster wrote is
the oldest running transaction of an earlier snapshot, so it never lies above the `xmax` of a later one. Every way data
arrives here keeps or breaks this in one of those two ways: a data-only copy of the tables into another cluster (the
volume cache) and a `pg_upgrade` bring another system identifier; a point-in-time recovery and a promoted replica keep
the cluster and its transaction numbers, and their kept counts belong to the data they recovered; the hub's own
export carries no kept count at all (`agent_hub.backup.tables.EXCLUDED`)."""


def _job(connection: Connection, now: datetime | None = None) -> Job:
    """The job's row under its lock, entered at the first pass with the watermark at that snapshot and this cluster's
    identifier: no workgroup is `ready` before it, and a backfill folds every task marked since it began
    (`build_step`). A row of another cluster (`_FOREIGN_SQL`) starts the kept counts again (`restart`)."""
    connection.execute(
        f"INSERT INTO hub.task_count_job (id, watermark, cluster) VALUES (1, ({XMIN_SQL}), {CLUSTER_SQL})"
        " ON CONFLICT (id) DO NOTHING"
    )
    found = connection.execute(
        f"SELECT watermark, round_xmin, round_cursor, attempts, failed_at, {_FOREIGN_SQL} FROM hub.task_count_job"
        " WHERE id = 1 FOR UPDATE"
    ).fetchone()
    row = cast(tuple[Any, ...], found)
    if row[5]:
        restart(connection, now)
        return _job(connection, now)
    return Job(*row[:5])


def restart(connection: Connection, now: datetime | None) -> int:
    """Start the kept counts again in the caller's transaction, which holds the job's row: the watermark at this
    snapshot's `xmin` and this cluster's identifier, no round, and every workgroup `building` under its next generation
    (its counts set to zero by the first step of its backfill). Logged as `tasks.counts_foreign`; the workgroups started
    again."""
    connection.execute(
        f"UPDATE hub.task_count_job SET watermark = ({XMIN_SQL}), cluster = {CLUSTER_SQL}, round_xmin = NULL,"
        " round_cursor = NULL WHERE id = 1"
    )
    found = connection.execute(
        "UPDATE hub.task_count_wg SET state = %s, generation = generation + 1, cursor_at = NULL, cursor_id = NULL,"
        " since_xmin = NULL, built = 0, started_at = %s",
        (BUILDING, now),
    )
    LOG.warning("tasks.counts_foreign restarted=%d", found.rowcount)
    return found.rowcount


def register(connection: Connection, now: datetime) -> int:
    """Enter every workgroup without a row as `building` (one made after the migration); how many."""
    found = connection.execute(
        "INSERT INTO hub.task_count_wg (wg_id, state, generation, started_at) SELECT w.id, %s, 1, %s FROM hub.wg w"
        " WHERE NOT EXISTS (SELECT 1 FROM hub.task_count_wg g WHERE g.wg_id = w.id) ON CONFLICT (wg_id) DO NOTHING",
        (BUILDING, now),
    )
    return found.rowcount


_CURRENT_SQL = (
    f"SELECT t.id, t.wg_id, g.generation, {KEY_SQL} FROM hub.task t JOIN hub.task_count_wg g ON g.wg_id = t.wg_id"
    " AND (g.state = 'ready' OR g.wg_id = %s) LEFT JOIN hub.task_attention a ON a.task_id = t.id"
    " WHERE t.id = ANY(%s) ORDER BY t.id"
)
"""The key now of the given tasks of `ready` workgroups (and of the one workgroup a backfill ends), with the
generation of their workgroup's counts."""


def _apply(connection: Connection, tasks: Sequence[UUID], building: UUID | None = None) -> int:
    """Fold `tasks` (module docstring): their key now against the key last counted for them in the same generation;
    the difference added to the counts and the new keys kept. Only `ready` workgroups and `building` (the workgroup
    whose backfill this ends); a task of another workgroup is counted by its backfill. How many keys changed."""
    if not tasks:
        return 0
    current = connection.execute(_CURRENT_SQL, (building, list(tasks))).fetchall()
    if not current:
        return 0
    ids = [row[0] for row in current]
    stored = {
        row[0]: (int(row[1]), Counted.of(row[2:8]))
        for row in connection.execute(
            "SELECT task_id, generation, state, status, urgency, category, reason, slot FROM hub.task_count_key"
            " WHERE task_id = ANY(%s)",
            (ids,),
        ).fetchall()
    }
    per_wg: dict[UUID, Counts] = {}
    changed: list[tuple[Any, ...]] = []
    for row in current:
        task, wg, generation = row[0], row[1], int(row[2])
        new = Counted.of(row[3:9])
        before = stored.get(task)
        counted = before is not None and before[0] == generation
        old = before[1] if before is not None and counted else None
        if counted and old == new:
            continue
        per_wg.setdefault(wg, Counts(Counter(), Counter())).change(old, new)
        changed.append((task, wg, generation, *new.key, new.slot))
    _write_counts(connection, per_wg)
    _keep_keys(connection, changed)
    return len(changed)


def _write_counts(connection: Connection, per_wg: dict[UUID, Counts]) -> None:
    """Add the differences to the kept counts: a positive one inserts or raises a row, a negative one lowers the row
    its key was counted in (it exists: the key was counted). Rows are never deleted (rule E-66)."""
    main_up: list[tuple[Any, ...]] = []
    main_down: list[tuple[Any, ...]] = []
    closed_up: list[tuple[Any, ...]] = []
    closed_down: list[tuple[Any, ...]] = []
    for wg, counts in sorted(per_wg.items()):
        for key, delta in sorted(counts.main.items()):
            if delta:
                (main_up if delta > 0 else main_down).append((wg, *key, delta))
        for closed, delta in sorted(counts.closed.items()):
            if delta:
                (closed_up if delta > 0 else closed_down).append((wg, *closed, delta))
    if main_up:
        connection.execute(
            "INSERT INTO hub.task_count (wg_id, state, status, urgency, category, reason, tasks)"
            " SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[],"
            " %s::bigint[]) ON CONFLICT (wg_id, state, status, urgency, category, reason)"
            " DO UPDATE SET tasks = hub.task_count.tasks + EXCLUDED.tasks",
            _columns(main_up, 7),
        )
    if main_down:
        connection.execute(
            "UPDATE hub.task_count c SET tasks = c.tasks + d.delta FROM unnest(%s::uuid[], %s::text[], %s::text[],"
            " %s::text[], %s::text[], %s::text[], %s::bigint[]) AS d(wg_id, state, status, urgency, category, reason,"
            " delta) WHERE c.wg_id = d.wg_id AND c.state = d.state AND c.status = d.status AND c.urgency = d.urgency"
            " AND c.category = d.category AND c.reason = d.reason",
            _columns(main_down, 7),
        )
    if closed_up:
        connection.execute(
            "INSERT INTO hub.task_count_closed (wg_id, slot, state, status, urgency, tasks)"
            " SELECT * FROM unnest(%s::uuid[], %s::timestamptz[], %s::text[], %s::text[], %s::text[], %s::bigint[])"
            " ON CONFLICT (wg_id, slot, state, status, urgency)"
            " DO UPDATE SET tasks = hub.task_count_closed.tasks + EXCLUDED.tasks",
            _columns(closed_up, 6),
        )
    if closed_down:
        connection.execute(
            "UPDATE hub.task_count_closed c SET tasks = c.tasks + d.delta FROM unnest(%s::uuid[], %s::timestamptz[],"
            " %s::text[], %s::text[], %s::text[], %s::bigint[]) AS d(wg_id, slot, state, status, urgency, delta)"
            " WHERE c.wg_id = d.wg_id AND c.slot = d.slot AND c.state = d.state AND c.status = d.status"
            " AND c.urgency = d.urgency",
            _columns(closed_down, 6),
        )


def _columns(rows: Sequence[tuple[Any, ...]], width: int) -> list[list[Any]]:
    """The rows as one list per column, for `unnest`."""
    return [[row[index] for row in rows] for index in range(width)]


def _keep_keys(connection: Connection, rows: Sequence[tuple[Any, ...]]) -> None:
    """Keep the key each task is counted under now (`hub.task_count_key`)."""
    if not rows:
        return
    connection.execute(
        "INSERT INTO hub.task_count_key (task_id, wg_id, generation, state, status, urgency, category, reason, slot)"
        " SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::bigint[], %s::text[], %s::text[], %s::text[], %s::text[],"
        " %s::text[], %s::timestamptz[]) ON CONFLICT (task_id) DO UPDATE SET generation = EXCLUDED.generation,"
        " state = EXCLUDED.state, status = EXCLUDED.status, urgency = EXCLUDED.urgency,"
        " category = EXCLUDED.category, reason = EXCLUDED.reason, slot = EXCLUDED.slot",
        _columns(rows, 9),
    )


def fold_step(connection: Connection, now: datetime) -> bool:
    """One step of the fold (module docstring) in the caller's transaction, which holds the job's lock: at most
    `FOLD_BATCH` marked tasks after the round's cursor; the round ends, and the watermark moves to its `xmin`, with the
    step that finds fewer. Whether more marked tasks wait for the next step."""
    job = _job(connection, now)
    xmin = job.round_xmin
    if xmin is None:
        xmin = int(cast(tuple[int], connection.execute(XMIN_SQL).fetchone())[0])
    after = "" if job.round_cursor is None else " WHERE p.id > %s"
    params: list[Any] = [job.watermark, job.watermark] + ([] if job.round_cursor is None else [job.round_cursor])
    tasks = [
        row[0]
        for row in connection.execute(
            f"SELECT p.id FROM ({MARKED_SQL.format(w='%s')}) p{after} ORDER BY p.id LIMIT %s",
            (*params, FOLD_BATCH),
        ).fetchall()
    ]
    if not tasks and job.round_cursor is None:
        # nothing marked since the watermark: the round would change nothing, so it is not written
        return False
    _apply(connection, tasks)
    more = len(tasks) == FOLD_BATCH
    if more:
        connection.execute(
            "UPDATE hub.task_count_job SET round_xmin = %s, round_cursor = %s, step_at = %s, attempts = 0 WHERE id = 1",
            (xmin, tasks[-1], now),
        )
    else:
        connection.execute(
            "UPDATE hub.task_count_job SET watermark = GREATEST(watermark, %s), round_xmin = NULL,"
            " round_cursor = NULL, rounds = rounds + 1, step_at = %s, attempts = 0 WHERE id = 1",
            (xmin, now),
        )
    return more


@dataclass(frozen=True)
class Building:
    """A workgroup whose counts are being built, read under the lock of its row."""

    wg_id: UUID
    generation: int
    cursor_at: datetime | None
    cursor_id: UUID | None
    since_xmin: int | None


def build_step(connection: Connection, now: datetime) -> bool:
    """One step of the backfill of one `building` workgroup (module docstring) in the caller's transaction, which
    holds the job's lock. Its first step takes the backfill's `since_xmin` and sets the workgroup's counts to zero (a
    new generation counts again); every step counts at most `BUILD_BATCH` tasks along `task_wg` (the newest first)
    after the cursor; the step that finds fewer folds every task of the workgroup marked since `since_xmin` and sets
    it `ready`. Whether a backfill step was made."""
    found = connection.execute(
        "SELECT wg_id, generation, cursor_at, cursor_id, since_xmin FROM hub.task_count_wg WHERE state = %s"
        " ORDER BY wg_id LIMIT 1 FOR UPDATE",
        (BUILDING,),
    ).fetchone()
    if found is None:
        return False
    wg = Building(*found)
    since = wg.since_xmin
    if since is None:
        since = int(cast(tuple[int], connection.execute(XMIN_SQL).fetchone())[0])
        connection.execute("UPDATE hub.task_count SET tasks = 0 WHERE wg_id = %s AND tasks <> 0", (wg.wg_id,))
        connection.execute("UPDATE hub.task_count_closed SET tasks = 0 WHERE wg_id = %s AND tasks <> 0", (wg.wg_id,))
        connection.execute(
            "UPDATE hub.task_count_wg SET since_xmin = %s, started_at = %s, built = 0 WHERE wg_id = %s",
            (since, now, wg.wg_id),
        )
    after = "" if wg.cursor_at is None else " AND (t.created_at, t.id) < (%s, %s)"
    params: list[Any] = [wg.wg_id] + ([] if wg.cursor_at is None else [wg.cursor_at, wg.cursor_id])
    batch = connection.execute(
        f"SELECT t.id, t.created_at, {KEY_SQL} FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id"
        f" WHERE t.wg_id = %s{after} ORDER BY t.created_at DESC, t.id DESC LIMIT %s",
        (*params, BUILD_BATCH),
    ).fetchall()
    counts = Counts(Counter(), Counter())
    keys = []
    for row in batch:
        counted = Counted.of(row[2:8])
        counts.add(counted, 1)
        keys.append((row[0], wg.wg_id, wg.generation, *counted.key, counted.slot))
    _write_counts(connection, {wg.wg_id: counts})
    _keep_keys(connection, keys)
    if len(batch) == BUILD_BATCH:
        last = batch[-1]
        connection.execute(
            "UPDATE hub.task_count_wg SET cursor_at = %s, cursor_id = %s, built = built + %s WHERE wg_id = %s",
            (last[1], last[0], len(batch), wg.wg_id),
        )
        return True
    marked = [
        row[0]
        for row in connection.execute(
            f"SELECT t.id FROM hub.task t WHERE t.wg_id = %s AND t.count_xid >= %s AND t.count_xid < {XMAX_SQL}"
            " UNION SELECT a.task_id FROM hub.task_attention a WHERE a.wg_id = %s AND a.count_xid >= %s"
            f" AND a.count_xid < {XMAX_SQL}",
            (wg.wg_id, since, wg.wg_id, since),
        ).fetchall()
    ]
    _apply(connection, marked, building=wg.wg_id)
    connection.execute(
        "UPDATE hub.task_count_wg SET state = %s, cursor_at = NULL, cursor_id = NULL, since_xmin = NULL,"
        " built = built + %s, ready_at = %s WHERE wg_id = %s",
        (READY, len(batch), now, wg.wg_id),
    )
    LOG.info("tasks.counts ready generation=%d tasks=%d", wg.generation, len(batch))
    return True


def step(connection: Connection, now: datetime) -> bool:
    """One step of the job: a fold step, or, when nothing is left to fold, a backfill step. Whether more work waits."""
    more = fold_step(connection, now) or build_step(connection, now)
    # a step that did not fail: the failed steps in a row are 0 again
    connection.execute("UPDATE hub.task_count_job SET attempts = 0 WHERE id = 1 AND attempts <> 0")
    return more


def backoff(attempts: int) -> timedelta:
    """The pause before the next pass after `attempts` failed steps in a row."""
    return timedelta(seconds=BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1])


def _failed(connection: Connection, now: datetime, error: Exception) -> None:
    connection.execute(
        "UPDATE hub.task_count_job SET attempts = attempts + 1, failed_at = %s, error = %s WHERE id = 1",
        (now, type(error).__name__[:64]),
    )


def _waiting(connection: Connection, now: datetime) -> bool:
    """Whether the job waits after failed steps (`backoff`)."""
    found = connection.execute("SELECT attempts, failed_at FROM hub.task_count_job WHERE id = 1").fetchone()
    if found is None or not found[0] or found[1] is None:
        return False
    return bool(now < found[1] + backoff(int(found[0])))


def run(context: Any) -> int:
    """One pass of the job `tasks.counts` (module docstring): register new workgroups, then steps until nothing is
    left or `PASS_STEPS`, then at most one drift check. The number of steps made."""
    made = 0
    with transaction(context.pool) as connection:
        if _waiting(connection, context.clock()):
            return 0
    for index in range(PASS_STEPS):
        try:
            with transaction(context.pool) as connection:
                locked = connection.execute(JOB_LOCK_SQL).fetchone()
                if not (locked and locked[0]):
                    return made
                if index == 0:
                    register(connection, context.clock())
                more = step(connection, context.clock())
        except Exception as error:
            LOG.error("tasks.counts: a step failed with %s", type(error).__name__)
            with transaction(context.pool) as connection:
                _failed(connection, context.clock(), error)
            return made
        made += 1
        if not more:
            break
        time.sleep(PAUSE_SECONDS)
    check(context)
    return made


# --- the drift check ---


def full_counts(connection: Connection, wg: UUID) -> Kept:
    """The counts of every task of `wg`, in the form of `read_kept` with every quarter hour: read as the backfill reads
    them, `BUILD_BATCH` tasks per statement along `task_wg` (one statement over 100,000 tasks took 127 to 186 ms on a
    work VM of one core, inventory M-PR2196). The caller's `REPEATABLE READ` transaction makes them one snapshot."""
    counts = Counts(Counter(), Counter())
    cursor: tuple[datetime, UUID] | None = None
    while True:
        after = "" if cursor is None else " AND (t.created_at, t.id) < (%s, %s)"
        batch = connection.execute(
            f"SELECT t.id, t.created_at, {KEY_SQL} FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id"
            f" WHERE t.wg_id = %s{after} ORDER BY t.created_at DESC, t.id DESC LIMIT %s",
            (wg, BUILD_BATCH) if cursor is None else (wg, cursor[0], cursor[1], BUILD_BATCH),
        ).fetchall()
        for row in batch:
            counts.add(Counted.of(row[2:8]), 1)
        if len(batch) < BUILD_BATCH:
            return Kept(counts.main, counts.closed)
        cursor = (batch[-1][1], batch[-1][0])


def _nonzero(counter: Counter[Any]) -> dict[Any, int]:
    return {key: value for key, value in counter.items() if value}


def differences(kept: Kept, full: Kept) -> int:
    """How many keys and quarter hours differ between two counts."""
    keys = 0
    for mine, theirs in ((kept.main, full.main), (kept.closed, full.closed)):
        a, b = _nonzero(mine), _nonzero(theirs)
        keys += sum(1 for key in set(a) | set(b) if a.get(key, 0) != b.get(key, 0))
    return keys


def check_one(connection: Connection, wg: UUID) -> int | None:
    """Compare the kept counts of `wg` with a full count in the caller's `REPEATABLE READ` transaction (one snapshot):
    how many keys differ, None when the workgroup is not `ready` or too many tasks are marked to compare now."""
    kept = read_kept(connection, [wg], SLOT_ORIGIN, slots=True)
    if kept is None:
        return None
    return differences(kept, full_counts(connection, wg))


def check(context: Any) -> UUID | None:
    """The drift check of at most one ready workgroup due (module docstring): the workgroup checked, None without.
    A difference is logged (`tasks.counts_drift`), counted, and starts a new backfill under the next generation;
    the result is written only while the workgroup is still in the generation that was compared."""
    now = context.clock()
    with context.pool.connection() as connection:
        due = connection.execute(
            "SELECT wg_id, generation FROM hub.task_count_wg WHERE state = %s"
            " AND (checked_at IS NULL OR checked_at < %s) ORDER BY checked_at NULLS FIRST, wg_id LIMIT 1",
            (READY, now - CHECK_INTERVAL),
        ).fetchone()
    if due is None:
        return None
    wg, generation = due
    with transaction(context.pool) as connection:
        # the first statement of the transaction: every read of the check sees one snapshot
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        differing = check_one(connection, wg)
    if differing is None:
        return None
    with transaction(context.pool) as connection:
        if differing:
            LOG.warning("tasks.counts_drift keys=%d generation=%d", differing, generation)
            connection.execute(
                "UPDATE hub.task_count_wg SET checked_at = %s, drifts = drifts + 1, drift_at = %s, state = %s,"
                " generation = generation + 1, cursor_at = NULL, cursor_id = NULL, since_xmin = NULL, built = 0"
                " WHERE wg_id = %s AND generation = %s AND state = %s",
                (now, now, BUILDING, wg, generation, READY),
            )
        else:
            connection.execute(
                "UPDATE hub.task_count_wg SET checked_at = %s WHERE wg_id = %s AND generation = %s AND state = %s",
                (now, wg, generation, READY),
            )
    return cast(UUID, wg)


# --- the state ---


WORKGROUPS_MAX = 1000
"""The workgroups `status` answers at most (the readable workgroups of one organization)."""


def status(connection: Connection, wgs: Iterable[UUID]) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/tasks/counts/status`: the job's state and that of the counts of `wgs` (the workgroups of
    the organization the reader reads), each with its `generation`, the tasks its backfill counted so far, when it
    started and became ready, its last check and how often a check found a difference. `marked`: the tasks of `wgs`
    marked since the watermark, at most `READ_PENDING_MAX + 1` counted (a request with more takes the present read).

    The job's part names its health only - its failed steps in a row, the time and the class of the last failure, a
    fact of the hub's code that names no tenant -, never a figure every tenant's writes move (a count of rounds, the
    time of the last change, the marks of other workgroups): the route needs only `org:member` (Review 2 of #2196)."""
    wanted = sorted(set(wgs))[:WORKGROUPS_MAX]
    job = connection.execute(
        "SELECT attempts, failed_at, error, (SELECT count(*) FROM (SELECT t.id FROM hub.task t"
        f" WHERE t.count_xid >= j.watermark AND t.count_xid < {XMAX_SQL} AND t.wg_id = ANY(%s)"
        " UNION SELECT a.task_id FROM hub.task_attention a"
        f" WHERE a.count_xid >= j.watermark AND a.count_xid < {XMAX_SQL} AND a.wg_id = ANY(%s) LIMIT %s) m)"
        " FROM hub.task_count_job j WHERE j.id = 1",
        (wanted, wanted, READ_PENDING_MAX + 1),
    ).fetchone()
    # before the job's first pass it has no row: nothing failed, nothing marked since
    attempts, failed_at, error, marked = job or (0, None, None, 0)
    found = {
        row[0]: row
        for row in connection.execute(
            "SELECT wg_id, state, generation, built, started_at, ready_at, checked_at, drifts, drift_at"
            " FROM hub.task_count_wg WHERE wg_id = ANY(%s)",
            (wanted,),
        ).fetchall()
    }
    # a workgroup the job has not entered yet (made since its last pass) is building: its counters read every task
    rows = [found.get(wg, (wg, BUILDING, 1, 0, None, None, None, 0, None)) for wg in wanted]
    return {
        "job": {
            "attempts": int(attempts),
            "failed_at": _time(failed_at),
            "error": error,
            "marked": int(marked),
        },
        "workgroups": [
            {
                "wg_id": str(row[0]),
                "state": row[1],
                "generation": int(row[2]),
                "built": int(row[3]),
                "started_at": _time(row[4]),
                "ready_at": _time(row[5]),
                "checked_at": _time(row[6]),
                "drifts": int(row[7]),
                "drift_at": _time(row[8]),
            }
            for row in rows
        ],
    }


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)
