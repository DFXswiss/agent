"""The projections of the audit rows that the reports read (ADR-906 section 7; work package WM-12).

Every report figure comes from these tables, and they come from the audit rows alone: the job `reports.project`
(`run`) reads the rows of `ACTIONS` in the order of `seq` from where it stopped (`hub.report_cursor`) and applies each
to the tables below. Nothing else writes them, so they can be rebuilt from the audit at any time, also for the time
before this package: the job starts at `seq` 0.

**Rebuilt anew** by `agent-hub reports-reset` (`reset`, `agent_hub.reports.cli`), one run at a time (`RESET_LOCK`, a
second run is refused): a short durable transaction (`_begin`) puts the cursor back to `seq` 0 and sets the marker
`reset_at`, then steps of at most `RESET_ROWS` rows delete the derived rows, each a transaction of its own under
`REPORT_LOCK` that does not wait for the disk's flush, so neither the job nor the disk is held for the whole deletion;
a last short transaction (`_finish`) clears the marker and waits for the flush, so the reset is durable as a whole
once it returns. While the marker is set a step of the job skips, whatever the tables hold - so the job never writes a
row that a later delete step of the same reset could remove - and logs each pass that a reset has begun and not ended;
the answers say `projected_at` null and `current` false meanwhile. A reset stopped half way (its process or the
database ended before `_finish`) leaves the marker, and the next run of the reset deletes the rest and clears it. Then
the job projects the audit again in its steps, beside the running hub; over the dead rows the reset left, until a
vacuum clears them, a step and a read of `_write_series` can take over 100 ms (the figures of the steps after a reset:
inventory entry V-PR1834, now in `docs/platform/hub-call-inventory/M-PR4525.md`, its text in git). The tables are not
part of `agent-hub rebuild-projections` (`agent_hub.backup.rebuild.NOT_PROJECTED`): that command holds `EXCLUSIVE` locks
on every table it rebuilds for its whole transaction, and computing this projection there took 145 s per 2,000,000 audit
rows, so every writer of the hub would wait that long. The tests compute the same tables in one transaction (`rebuild`
of `tests/platform/hub/reports/support.py`) and compare them with what the job kept, byte for byte.

**Why a job and not the writing transaction.** 02-data-model.md section 2 point 3 updates a projection in the
transaction of its source row. The audit row is appended last, under the global audit lock
(`agent_hub.audit.chain.AUDIT_LOCK`, place 4 of `agent_hub.workitems.store.LOCK_ORDER`), which every audited write of
the hub waits for: whatever a writer does after its append holds every other writer of the hub. A projection written
there would add its statements to every status change, sprint act and work log under that lock (an act on 50 tasks
appends 50 rows). The job adds nothing to any request: no write path calls it, it takes no lock of `LOCK_ORDER` - only
its own `REPORT_LOCK`, tried, never waited for - and it reads the audit by its key. The audit row of a transaction is
visible only after its commit and `seq` is given under the audit lock that is held until that commit, so the rows
with a `seq` up to the newest visible one are all committed: a cursor on `seq` misses none. The price is a lag: a
report shows a change once the job applied it, within `CHECK_SECONDS` and the steps of a pass; every answer names
`projected_at`, the time of the job's last step (`stepped_at`), null until the job first stood at the head of the
chain and again after a reset until it stands there again (`reached_at`). ADR-906 section 7 rejects a daily job of
snapshots - a second copy, wrong for every time zone but one and empty for the past -; this job keeps no snapshot, the
whole history at a quarter hour, and fills the past from the audit.

**The tables** (02-data-model.md section 2.4.13; class `projection` of section 2.10; `hub.report_cursor` class
`cursor`):

- `hub.report_task`: per task what the audit said last - its workgroup, topic, status category and own status, sprint,
  points, original and remaining estimate. It is the state the next row of the task changes; no report reads it.
- `hub.report_topic`: per topic, workgroup and quarter hour (`bucket`, UTC) the state after the changes of that
  quarter: `created` (tasks that entered the topic, by their creation in it or a move into it), `resolved` (tasks that
  reached the category `completed` in it, or entered it completed) - both counts since the first row -, and `flow`,
  the number of tasks of the topic per status now (`<category>` for the default status of a category,
  `<category>/<status_id>` for an own status; zero counts are left out).
- `hub.report_sprint_series`: per sprint, workgroup and quarter hour the tasks of the sprint and the done ones among
  them (category `completed`) as `tasks`, `points` and `seconds` (the remaining estimate, else the original one: the
  unit `time` of `agent_hub.workplan.store.UNIT_SQL`), and `logged_seconds`, the work logged on a task while it stood
  in the sprint.
- `hub.report_sprint`: per sprint and workgroup what it held when it was started (`committed_*`) and the done tasks it
  held when it was completed (`completed_*`, null before).
- `hub.report_scope_wg`: the workgroups that have rows of a topic or a sprint.
- `hub.report_worklog`: per work log booked on a sprint, that sprint and the task's workgroup - where a later void or
  edit of the log takes its seconds back. No report reads it.

**Logged work** belongs to the sprint the task stood in when it was logged, at the quarter of the log's audit row. A
void of the log, or an edit that replaces it, takes its seconds back from that same sprint - wherever the task stands
by then - at the quarter of the void's or the edit's row; the edit's new log is booked on the task's sprint of that
moment. So the logged work of a sprint, summed to any instant, is the hub's sum of the logs booked on it that were not
voided by then, and the burnup of a completed sprint shows a later void on the day it happened (its `logged` falls
after the sprint's end). A log of a task in no sprint is booked nowhere, and its void takes nothing back.

Every row of the two series tables exists twice: for its workgroup and for `ALL` (the nil UUID), the sum over every
workgroup. A report sums the rows of the workgroups the reader reads (ADR-906 section 12, invariant 2) and reads the
row of `ALL` instead only when the reader reads every workgroup of the scope - the same figures, read with fewer
probes. A row of a series holds the state at the end of its quarter hour, so the state at an instant is the newest row
before it: one probe of the key, however long the history and however many tasks the topic holds.

**What a row changes** (`apply`): `task.create` starts a task in its topic (`topic_id`, absent in rows older than
ADR-455) in `todo` when it was captured, else `inProgress` (`agent_hub.tasks.service.create_task`); `task.close`
completes it; `task.fields` sets each of `status` (the category), `status_id`, `topic_id`, `sprint_id`, `points`,
`estimate_seconds` and `remaining_seconds` it names; a change of the category or the topic that names no `status_id`
leaves the own status (the trigger `task_workflow_status` clears it). A move to another topic that keeps an own status
- valid in the target topic's workflow (`agent_hub.workflows.status.Place.keeps`) - names it in its row
(`agent_hub.tasks.fields.update`, and `agent_hub.workitems.task_fields` for the sub-tasks that follow), so the audit
alone decides it and a rebuild keeps it; rows written before #1834 named only the topic and leave it. `task.worklog`
and `task.worklog_void` set the remaining estimate (`remaining_after`) and add or take back logged seconds ("Logged
work" above);
`sprint.start` and `sprint.complete` record
what the sprint holds. A task whose first row the job meets is no `task.create` (created before the audit named it)
counts in no status until a row names its category. Only rows with the result `ok` change anything.

**A step** (`step`) is one transaction: at most `APPLY_ROWS` rows of `ACTIONS` among the next `SCAN_ROWS` of the chain,
applied with a few statements over all of them, and the cursor moved past what it read. A row whose quarter hour lies
before the newest stored quarter of its key (an `at` taken before the lock of an earlier `seq`) is added to that
quarter and to every later one, so each stored row stays the state at the end of its quarter. A pass (`project_pass`)
runs steps until none moves or `PASS_SECONDS` are over, with a pause after each, as `agent_hub.audit.verification`
does. While the feature `work_management` is off the job does nothing (invariant 10); switched on, it goes on from its
cursor and so fills the time it was off.

**No wait for the disk.** A step commits with `synchronous_commit` off for its transaction only, set in the statement
that tries the lock, as `agent_hub.http.nonces` records a nonce: its commit does not wait for the flush of the
write-ahead log, which a concurrent writer's flush could hold for over 100 ms. It loses nothing that matters: the
tables and the cursor change in that one transaction, so a crash of the database inside the next flush (at most three
times `wal_writer_delay`) forgets the step as a whole, and the job applies the same audit rows again from the cursor
it finds.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.db import advisory
from agent_hub.features import WORK_MANAGEMENT, Switches

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.reports")
ALL = UUID(int=0)
"""The workgroup of the rows that sum every workgroup of a scope."""
REPORT_LOCK = 906012
"""The advisory lock of a transaction of the job and of `reset` (tried by a step, waited for by `reset`)."""
RESET_LOCK = 906013
"""The advisory lock of a whole run of `reset`, held by its session and tried: a second reset while one runs is refused
(`ResetRunning`), and a reset whose connection or process ended frees it."""
QUARTER = timedelta(minutes=15)
"""The length of a bucket: every offset of a time zone in use since 1979 is a multiple of it, so every day of a reader
starts at the start of a bucket."""
SCAN_ROWS = 5000
"""The most rows of the chain one step looks at (by the key `seq`)."""
APPLY_ROWS = 500
"""The most rows of `ACTIONS` one step applies."""
RESET_ROWS = 5000
"""The most rows one step of `reset` deletes."""
CHECK_SECONDS = 5.0
PASS_SECONDS = 2.0
PAUSE_SECONDS = 0.05
TODO, IN_PROGRESS, COMPLETED = "todo", "inProgress", "completed"
CATEGORIES = (TODO, IN_PROGRESS, COMPLETED)
ACTIONS = (
    "task.create",
    "task.close",
    "task.fields",
    "task.worklog",
    "task.worklog_void",
    "sprint.start",
    "sprint.complete",
)
CREATED, RESOLVED = "+created", "+resolved"
"""The keys of the two counts in the vector of a topic (`flow` keys never start with `+`)."""
SPRINT_COLUMNS = ("tasks", "points", "seconds", "done_tasks", "done_points", "done_seconds", "logged_seconds")
_FIELDS = ("status_id", "topic_id", "sprint_id", "points", "estimate_seconds", "remaining_seconds")

Vector = dict[str, int]


@dataclass(frozen=True)
class TaskState:
    """One row of `hub.report_task`: what the audit said last of a task (module docstring)."""

    wg_id: UUID
    topic_id: UUID | None = None
    category: str | None = None
    status_id: UUID | None = None
    sprint_id: UUID | None = None
    points: int | None = None
    estimate_seconds: int | None = None
    remaining_seconds: int | None = None


@dataclass(frozen=True)
class Row:
    """An audit row as a step reads it."""

    seq: int
    at: datetime
    action: str
    wg_id: UUID | None
    task_id: UUID | None
    target_id: str | None
    detail: Mapping[str, Any]


def bucket_of(moment: datetime) -> datetime:
    """The start of the quarter hour (UTC) that holds `moment`."""
    moment = moment.astimezone(UTC)
    return moment - timedelta(minutes=moment.minute % 15, seconds=moment.second, microseconds=moment.microsecond)


def _uuid(value: Any) -> UUID | None:
    return None if value is None else UUID(str(value))


def _int(value: Any) -> int | None:
    return None if value is None else int(value)


def flow_key(state: TaskState) -> str | None:
    """The key of the task's status in `flow`, None while its category is unknown."""
    if state.category is None:
        return None
    return state.category if state.status_id is None else f"{state.category}/{state.status_id}"


def unit(state: TaskState) -> tuple[int, int, int]:
    """`(tasks, points, seconds)` of one task (the three units of a board)."""
    seconds = state.remaining_seconds if state.remaining_seconds is not None else state.estimate_seconds
    return 1, state.points or 0, seconds or 0


def sprint_vector(state: TaskState, sign: int = 1) -> Vector:
    """What the task adds to its sprint's row (`SPRINT_COLUMNS` without `logged_seconds`)."""
    tasks, points, seconds = unit(state)
    done = state.category == COMPLETED
    return {
        "tasks": sign * tasks,
        "points": sign * points,
        "seconds": sign * seconds,
        "done_tasks": sign * tasks if done else 0,
        "done_points": sign * points if done else 0,
        "done_seconds": sign * seconds if done else 0,
    }


def changed(old: TaskState | None, row: Row) -> tuple[TaskState, int]:
    """The task's state after `row` and the logged seconds it adds (module docstring, "What a row changes")."""
    detail = row.detail
    if row.action == "task.create":
        if old is not None:
            return old, 0
        return (
            TaskState(
                wg_id=cast(UUID, row.wg_id),
                topic_id=_uuid(detail.get("topic_id")),
                category=TODO if detail.get("captured") is True else IN_PROGRESS,
            ),
            0,
        )
    state = old if old is not None else TaskState(wg_id=cast(UUID, row.wg_id))
    logged = 0
    if row.action == "task.close":
        new = replace(state, category=COMPLETED)
    elif row.action == "task.fields":
        named: dict[str, Any] = {}
        if "status" in detail:
            named["category"] = detail["status"]
        for name in _FIELDS:
            if name in detail:
                value = detail[name]
                named[name] = _uuid(value) if name.endswith("_id") else _int(value)
        new = replace(state, **named)
    else:  # task.worklog, task.worklog_void; what a void or an edit takes back is booked by `apply` (`_taken_back`)
        new = replace(state, remaining_seconds=_int(detail.get("remaining_after")))
        logged = int(detail.get("seconds") or 0) if row.action == "task.worklog" else 0
    moved = new.category != state.category or new.topic_id != state.topic_id
    if moved and not (row.action == "task.fields" and "status_id" in detail):
        new = replace(new, status_id=None)
    return new, logged


class Deltas:
    """The changes of one step, summed per series key and quarter hour, and the scopes they touch."""

    def __init__(self) -> None:
        self.topic: dict[tuple[UUID, UUID], dict[datetime, Vector]] = defaultdict(dict)
        self.sprint: dict[tuple[UUID, UUID], dict[datetime, Vector]] = defaultdict(dict)
        self.scopes: set[tuple[UUID, UUID]] = set()

    def _add(
        self,
        table: dict[tuple[UUID, UUID], dict[datetime, Vector]],
        scope: UUID,
        wg: UUID,
        bucket: datetime,
        vector: Mapping[str, int],
    ) -> None:
        if not any(vector.values()):
            return
        self.scopes.add((scope, wg))
        for key in (wg, ALL):
            found = table[(scope, key)].setdefault(bucket, {})
            for name, value in vector.items():
                found[name] = found.get(name, 0) + value

    def add_topic(self, topic: UUID, wg: UUID, bucket: datetime, vector: Mapping[str, int]) -> None:
        self._add(self.topic, topic, wg, bucket, vector)

    def add_sprint(self, sprint: UUID, wg: UUID, bucket: datetime, vector: Mapping[str, int]) -> None:
        self._add(self.sprint, sprint, wg, bucket, vector)


def record(deltas: Deltas, old: TaskState | None, new: TaskState, logged: int, at: datetime) -> None:
    """The changes of the series that one task's change from `old` to `new` makes (module docstring)."""
    bucket = bucket_of(at)
    wg = new.wg_id
    before_topic = None if old is None else old.topic_id
    before_key = None if old is None else flow_key(old)
    after_key = flow_key(new)
    if before_topic != new.topic_id or before_key != after_key:
        if before_topic is not None and before_key is not None:
            deltas.add_topic(before_topic, wg, bucket, {before_key: -1})
        if new.topic_id is not None and after_key is not None:
            deltas.add_topic(new.topic_id, wg, bucket, {after_key: 1})
    if new.topic_id is not None:
        entered = before_topic != new.topic_id
        counts: Vector = {}
        if entered:
            counts[CREATED] = 1
        if new.category == COMPLETED and (entered or old is None or old.category != COMPLETED):
            counts[RESOLVED] = 1
        deltas.add_topic(new.topic_id, wg, bucket, counts)
    before_sprint = None if old is None else old.sprint_id
    before = {} if old is None or before_sprint is None else sprint_vector(old)
    after = {} if new.sprint_id is None else sprint_vector(new)
    if before_sprint != new.sprint_id or before != after:
        if old is not None and before_sprint is not None:
            deltas.add_sprint(before_sprint, wg, bucket, sprint_vector(old, -1))
        if new.sprint_id is not None:
            deltas.add_sprint(new.sprint_id, wg, bucket, after)
    if logged and new.sprint_id is not None:
        deltas.add_sprint(new.sprint_id, wg, bucket, {"logged_seconds": logged})


_TASK = "task_id, wg_id, topic_id, category, status_id, sprint_id, points, estimate_seconds, remaining_seconds"


def _load(connection: Connection, tasks: Iterable[UUID]) -> dict[UUID, TaskState]:
    found = connection.execute(
        f"SELECT {_TASK} FROM hub.report_task WHERE task_id = ANY(%s::uuid[])", (list(tasks),)
    ).fetchall()
    return {row[0]: TaskState(*row[1:]) for row in found}


def _store_tasks(connection: Connection, states: Mapping[UUID, tuple[TaskState, int]]) -> None:
    if not states:
        return
    columns: list[list[Any]] = [[] for _ in range(10)]
    for task, (state, seq) in sorted(states.items()):
        values = (
            task,
            state.wg_id,
            state.topic_id,
            state.category,
            state.status_id,
            state.sprint_id,
            state.points,
            state.estimate_seconds,
            state.remaining_seconds,
            seq,
        )
        for index, value in enumerate(values):
            columns[index].append(value)
    connection.execute(
        f"INSERT INTO hub.report_task ({_TASK}, seq) SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[],"
        " %s::text[], %s::uuid[], %s::uuid[], %s::int[], %s::bigint[], %s::bigint[], %s::bigint[])"
        " ON CONFLICT (task_id) DO UPDATE SET (wg_id, topic_id, category, status_id, sprint_id, points,"
        " estimate_seconds, remaining_seconds, seq) = (EXCLUDED.wg_id, EXCLUDED.topic_id, EXCLUDED.category,"
        " EXCLUDED.status_id, EXCLUDED.sprint_id, EXCLUDED.points, EXCLUDED.estimate_seconds,"
        " EXCLUDED.remaining_seconds, EXCLUDED.seq)",
        tuple(columns),
    )


@dataclass(frozen=True)
class _Series:
    """A table of cumulative rows per scope, workgroup and bucket."""

    table: str
    scope: str
    columns: tuple[str, ...]
    types: tuple[str, ...]
    decode: Callable[[Sequence[Any]], Vector]
    encode: Callable[[Mapping[str, int]], tuple[Any, ...]]


def _topic_decode(values: Sequence[Any]) -> Vector:
    found: Vector = {CREATED: int(values[0]), RESOLVED: int(values[1])}
    found.update({str(key): int(count) for key, count in dict(values[2]).items()})
    return found


def _topic_encode(vector: Mapping[str, int]) -> tuple[Any, ...]:
    flow = {key: count for key, count in sorted(vector.items()) if not key.startswith("+") and count}
    return vector.get(CREATED, 0), vector.get(RESOLVED, 0), Jsonb(flow)


def _sprint_decode(values: Sequence[Any]) -> Vector:
    return {name: int(value) for name, value in zip(SPRINT_COLUMNS, values, strict=True)}


def _sprint_encode(vector: Mapping[str, int]) -> tuple[Any, ...]:
    return tuple(vector.get(name, 0) for name in SPRINT_COLUMNS)


TOPIC_SERIES = _Series(
    "report_topic",
    "topic_id",
    ("created", "resolved", "flow"),
    ("bigint", "bigint", "jsonb"),
    _topic_decode,
    _topic_encode,
)
SPRINT_SERIES = _Series(
    "report_sprint_series",
    "sprint_id",
    SPRINT_COLUMNS,
    ("bigint",) * len(SPRINT_COLUMNS),
    _sprint_decode,
    _sprint_encode,
)


def _plus(base: Mapping[str, int], more: Mapping[str, int]) -> Vector:
    found = dict(base)
    for name, value in more.items():
        found[name] = found.get(name, 0) + value
    return found


def _write_series(
    connection: Connection, series: _Series, changes: Mapping[tuple[UUID, UUID], dict[datetime, Vector]]
) -> None:
    """Add the changes of a step to the stored rows of `series` (module docstring, "A step")."""
    keys = sorted(changes)
    if not keys:
        return
    firsts = [min(changes[key]) for key in keys]
    cols = ", ".join(series.columns)
    stored = connection.execute(
        f"SELECT k.i, r.bucket, {', '.join('r.' + c for c in series.columns)} FROM unnest(%s::uuid[], %s::uuid[],"
        f" %s::timestamptz[]) WITH ORDINALITY k(s, w, b, i) CROSS JOIN LATERAL ("
        f"(SELECT bucket, {cols} FROM hub.{series.table} t WHERE t.{series.scope} = k.s AND t.wg_id = k.w"
        " AND t.bucket < k.b ORDER BY t.bucket DESC LIMIT 1) UNION ALL"
        f" (SELECT bucket, {cols} FROM hub.{series.table} t WHERE t.{series.scope} = k.s AND t.wg_id = k.w"
        " AND t.bucket >= k.b)) r",
        ([key[0] for key in keys], [key[1] for key in keys], firsts),
    ).fetchall()
    held: dict[int, list[tuple[datetime, Vector]]] = defaultdict(list)
    for found in stored:
        # in UTC: the session's zone answers the instants of the hour a clock goes back with `fold`, and Python then
        # takes such an instant and the same instant in UTC for two different keys
        held[int(found[0]) - 1].append((found[1].astimezone(UTC), series.decode(found[2:])))
    out: list[tuple[Any, ...]] = []
    for index, key in enumerate(keys):
        rows = sorted(held[index], key=lambda item: item[0])
        added = {bucket.astimezone(UTC): vector for bucket, vector in changes[key].items()}
        buckets = sorted(set(added) | {bucket for bucket, _ in rows if bucket >= firsts[index]})
        running: Vector = {}
        base: Vector = {}
        position = 0
        for bucket in buckets:
            if bucket in added:
                running = _plus(running, added[bucket])
            while position < len(rows) and rows[position][0] <= bucket:
                base = rows[position][1]
                position += 1
            out.append((key[0], key[1], bucket, *series.encode(_plus(base, running))))
    columns = list(zip(*out, strict=True))
    types = ("uuid", "uuid", "timestamptz", *series.types)
    connection.execute(
        f"INSERT INTO hub.{series.table} ({series.scope}, wg_id, bucket, {cols}) SELECT * FROM unnest("
        + ", ".join(f"%s::{kind}[]" for kind in types)
        + f") ON CONFLICT ({series.scope}, wg_id, bucket) DO UPDATE SET ({cols}) = ROW("
        + ", ".join(f"EXCLUDED.{c}" for c in series.columns)
        + ")",
        tuple(list(column) for column in columns),
    )


def _write_scopes(connection: Connection, scopes: set[tuple[UUID, UUID]]) -> None:
    if scopes:
        ordered = sorted(scopes)
        connection.execute(
            "INSERT INTO hub.report_scope_wg (scope_id, wg_id) SELECT * FROM unnest(%s::uuid[], %s::uuid[])"
            " ON CONFLICT DO NOTHING",
            ([s for s, _ in ordered], [w for _, w in ordered]),
        )


def _sprint_members(
    connection: Connection, sprint: UUID, states: Mapping[UUID, tuple[TaskState, int]]
) -> list[TaskState]:
    """The tasks of a sprint as the step stands: the stored ones the step has not changed, and the changed ones."""
    stored = connection.execute(f"SELECT {_TASK} FROM hub.report_task WHERE sprint_id = %s", (sprint,)).fetchall()
    found = [TaskState(*row[1:]) for row in stored if row[0] not in states]
    return found + [state for state, _ in states.values() if state.sprint_id == sprint]


def _snapshot(connection: Connection, row: Row, states: Mapping[UUID, tuple[TaskState, int]]) -> None:
    """What a sprint holds at its start (`committed_*`) or its completion (`completed_*`), per workgroup."""
    sprint = UUID(cast(str, row.target_id))
    per_wg: dict[UUID, Vector] = defaultdict(dict)
    for state in _sprint_members(connection, sprint, states):
        per_wg[state.wg_id] = _plus(per_wg[state.wg_id], sprint_vector(state))
    start = row.action == "sprint.start"
    prefix, source = ("committed", "") if start else ("completed", "done_")
    wgs = sorted(per_wg)
    values = [[per_wg[wg].get(f"{source}{name}", 0) for wg in wgs] for name in ("tasks", "points", "seconds")]
    columns = f"{prefix}_tasks, {prefix}_points, {prefix}_seconds"
    if start:
        # a sprint is started once (it never goes back to planned), so its committed figures are written once
        connection.execute(
            f"INSERT INTO hub.report_sprint (sprint_id, wg_id, {columns}) SELECT %s, * FROM unnest(%s::uuid[],"
            " %s::bigint[], %s::bigint[], %s::bigint[]) ON CONFLICT (sprint_id, wg_id) DO UPDATE SET"
            f" ({columns}) = (EXCLUDED.committed_tasks, EXCLUDED.committed_points, EXCLUDED.committed_seconds)",
            (sprint, wgs, *values),
        )
        return
    connection.execute(
        "UPDATE hub.report_sprint SET (completed_tasks, completed_points, completed_seconds) = (0, 0, 0)"
        " WHERE sprint_id = %s",
        (sprint,),
    )
    connection.execute(
        f"INSERT INTO hub.report_sprint (sprint_id, wg_id, committed_tasks, committed_points, committed_seconds,"
        f" {columns}) SELECT %s, w, 0, 0, 0, t, p, s FROM unnest(%s::uuid[], %s::bigint[], %s::bigint[],"
        " %s::bigint[]) k(w, t, p, s) ON CONFLICT (sprint_id, wg_id) DO UPDATE SET"
        f" ({columns}) = (EXCLUDED.completed_tasks, EXCLUDED.completed_points, EXCLUDED.completed_seconds)",
        (sprint, wgs, *values),
    )


def _taken_back(row: Row) -> tuple[UUID | None, int]:
    """`(log, seconds)` a row takes back: a void its log, an edit the log it replaces (`replaces_id`)."""
    if row.action == "task.worklog_void":
        return _uuid(row.detail.get("worklog_id")), int(row.detail.get("seconds") or 0)
    if row.action == "task.worklog":
        return _uuid(row.detail.get("replaces_id")), int(row.detail.get("replaced_seconds") or 0)
    return None, 0


def _booked(connection: Connection, rows: Sequence[Row]) -> dict[UUID, tuple[UUID, UUID]]:
    """Log -> `(sprint, workgroup)` it was booked on, of the logs the rows take back."""
    logs = [log for log in (_taken_back(row)[0] for row in rows) if log is not None]
    if not logs:
        return {}
    found = connection.execute(
        "SELECT worklog_id, sprint_id, wg_id FROM hub.report_worklog WHERE worklog_id = ANY(%s::uuid[])", (logs,)
    ).fetchall()
    return {row[0]: (row[1], row[2]) for row in found}


def _store_booked(connection: Connection, booked: Mapping[UUID, tuple[UUID, UUID]]) -> None:
    if booked:
        ordered = sorted(booked.items())
        connection.execute(
            "INSERT INTO hub.report_worklog (worklog_id, sprint_id, wg_id) SELECT * FROM unnest(%s::uuid[],"
            " %s::uuid[], %s::uuid[]) ON CONFLICT (worklog_id) DO NOTHING",
            ([log for log, _ in ordered], [held[0] for _, held in ordered], [held[1] for _, held in ordered]),
        )


def apply(connection: Connection, rows: Sequence[Row]) -> None:
    """Apply audit rows, in the order of their `seq`, to the projection (module docstring)."""
    states: dict[UUID, tuple[TaskState, int]] = {}
    loaded = _load(connection, {row.task_id for row in rows if row.task_id is not None})
    booked = _booked(connection, rows)
    new_logs: dict[UUID, tuple[UUID, UUID]] = {}
    deltas = Deltas()
    for row in rows:
        if row.action in ("sprint.start", "sprint.complete"):
            if row.target_id is not None:
                _snapshot(connection, row, states)
            continue
        if row.task_id is None or row.wg_id is None:
            continue
        held = states.get(row.task_id)
        old = held[0] if held is not None else loaded.get(row.task_id)
        new, logged = changed(old, row)
        record(deltas, old, new, logged, row.at)
        states[row.task_id] = (new, row.seq)
        taken, seconds = _taken_back(row)
        origin = None if taken is None else booked.get(taken) or new_logs.get(taken)
        if origin is not None and seconds:
            # on the sprint the log was booked on, at the time of the void or the edit (module docstring)
            deltas.add_sprint(origin[0], origin[1], bucket_of(row.at), {"logged_seconds": -seconds})
        log = _uuid(row.detail.get("worklog_id")) if row.action == "task.worklog" else None
        if log is not None and logged and new.sprint_id is not None:
            new_logs[log] = (new.sprint_id, new.wg_id)
    _store_tasks(connection, states)
    _store_booked(connection, new_logs)
    _write_series(connection, TOPIC_SERIES, deltas.topic)
    _write_series(connection, SPRINT_SERIES, deltas.sprint)
    _write_scopes(connection, deltas.scopes)


_READ = (
    "SELECT seq, at, action, wg_id, task_id, target_id, detail FROM hub.audit WHERE seq > %s AND seq <= %s"
    " AND action = ANY(%s::text[]) AND result = 'ok' ORDER BY seq LIMIT %s"
)


def read_rows(connection: Connection, after: int, through: int) -> list[Row]:
    """The rows of `ACTIONS` with `after < seq <= through`, at most `APPLY_ROWS`."""
    return [Row(*found) for found in connection.execute(_READ, (after, through, list(ACTIONS), APPLY_ROWS)).fetchall()]


def cursor(connection: Connection) -> tuple[int, datetime | None]:
    """`(seq, reached_at)` of the cursor; `(0, None)` before the job's first step."""
    found = connection.execute("SELECT seq, reached_at FROM hub.report_cursor WHERE id = 1").fetchone()
    return (0, None) if found is None else (int(found[0]), found[1])


def _head(connection: Connection) -> int:
    found = connection.execute("SELECT seq FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    return 0 if found is None else int(found[0])


def _store_cursor(connection: Connection, seq: int, now: datetime, reached: datetime | None) -> None:
    connection.execute(
        "INSERT INTO hub.report_cursor (id, seq, stepped_at, reached_at) VALUES (1, %s, %s, %s)"
        " ON CONFLICT (id) DO UPDATE SET (seq, stepped_at, reached_at) = (EXCLUDED.seq, EXCLUDED.stepped_at,"
        " EXCLUDED.reached_at)",
        (seq, now, reached),
    )


_TRY_LOCK = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
)
"""Tries `REPORT_LOCK` and sets `synchronous_commit` off for the step's transaction only, in one statement (module
docstring, "No wait for the disk")."""


def step(connection: Connection, now: datetime) -> bool:
    """One step of the job (module docstring) in a transaction of its own; whether it moved the cursor. False when
    another process holds `REPORT_LOCK`, a reset has begun and not ended (`reset_at`; then it logs that), or the
    cursor stands at the head (then it records that it stood there)."""
    with connection.transaction():
        locked = connection.execute(_TRY_LOCK, (REPORT_LOCK,)).fetchone()
        if locked != (True,):
            return False
        found = connection.execute("SELECT seq, reached_at, reset_at FROM hub.report_cursor WHERE id = 1").fetchone()
        after, reached = (0, None) if found is None else (int(found[0]), found[1])
        if found is not None and found[2] is not None:
            LOG.warning(
                "reports.project skips: a reports-reset began at %s and has not ended; when none runs any more,"
                " run agent-hub reports-reset again",
                found[2].astimezone(UTC).isoformat(),
            )
            return False
        head = _head(connection)
        if after >= head:
            _store_cursor(connection, after, now, now)
            return False
        through = min(head, after + SCAN_ROWS)
        rows = read_rows(connection, after, through)
        if len(rows) == APPLY_ROWS:
            through = rows[-1].seq
        apply(connection, rows)
        _store_cursor(connection, through, now, now if through >= head else reached)
        return True


def project_pass(
    connect: Callable[[], AbstractContextManager[Connection]],
    clock: Callable[[], datetime],
    *,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Steps until none moves or `PASS_SECONDS` are over, each with a connection of its own and a pause after it; the
    number of steps that moved."""
    ends = monotonic() + PASS_SECONDS
    moved = 0
    while True:
        with connect() as connection:
            if not step(connection, clock()):
                return moved
        moved += 1
        if monotonic() >= ends:
            return moved
        sleep(PAUSE_SECONDS)


def run(context: Any) -> int:
    """One pass of the job `reports.project` on the hub clock; nothing while the feature is off."""
    switches: Switches = context.config.features
    if not switches.enabled(WORK_MANAGEMENT):
        return 0
    return project_pass(context.pool.connection, context.clock)


_TABLE_KEYS = (
    ("report_task", "task_id"),
    ("report_topic", "topic_id, wg_id, bucket"),
    ("report_sprint_series", "sprint_id, wg_id, bucket"),
    ("report_sprint", "sprint_id, wg_id"),
    ("report_scope_wg", "scope_id, wg_id"),
    ("report_worklog", "worklog_id"),
)
"""The derived tables with their primary keys, in the order `reset` empties them."""

_WAIT_LOCK = (
    "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
)
"""Waits for `REPORT_LOCK` and sets `synchronous_commit` off for the reset step's transaction only: a step lost in a
crash leaves its rows and the marker `reset_at`, and the next run of the reset deletes them (module docstring,
"Rebuilt anew")."""


def _delete_step(connection: Connection, table: str, key: str, after: tuple[Any, ...] | None) -> list[tuple[Any, ...]]:
    """One step of `reset`: at most `RESET_ROWS` rows of `table` after the key `after`, in the order of its key, in a
    transaction of its own under `REPORT_LOCK`; the keys deleted."""
    since = "" if after is None else f" WHERE ({key}) > ({', '.join(['%s'] * len(after))})"
    with connection.transaction():
        connection.execute(_WAIT_LOCK, (REPORT_LOCK,))
        return list(
            connection.execute(
                f"DELETE FROM hub.{table} WHERE ctid = ANY(ARRAY(SELECT ctid FROM hub.{table}{since} ORDER BY {key}"
                f" LIMIT %s)) RETURNING {key}",
                (*(after or ()), RESET_ROWS),
            ).fetchall()
        )


_RESET_UNLOCK = "SELECT pg_catalog.pg_advisory_unlock(%s)"
"""Gives `RESET_LOCK` back through `agent_hub.db.advisory.unlock`: a failed unlock closes the connection."""


def reset(connection: Connection, now: datetime) -> int:
    """`agent-hub reports-reset` (module docstring, "Rebuilt anew"): under `RESET_LOCK` for the whole run, the cursor
    back at `seq` 0 without a time it reached the head and with the marker `reset_at` (`_begin`), then the derived rows
    deleted in steps of at most `RESET_ROWS`, each its own transaction under `REPORT_LOCK`, and a last transaction that
    clears the marker and commits durably (`_finish`). The job does not step while the marker is set (`step`). The
    number of rows deleted; `ResetRunning` when another reset holds `RESET_LOCK`, which changes nothing."""
    with connection.transaction():
        held = connection.execute("SELECT pg_catalog.pg_try_advisory_lock(%s)", (RESET_LOCK,)).fetchone()
    if held != (True,):
        raise ResetRunning
    try:
        _begin(connection, now)
        deleted = 0
        for table, key in _TABLE_KEYS:
            after: tuple[Any, ...] | None = None
            while True:
                keys = _delete_step(connection, table, key, after)
                deleted += len(keys)
                if len(keys) < RESET_ROWS:
                    break
                after = max(keys)
        _finish(connection)
    finally:  # a failed unlock closes the connection, so the lock never stays on a pooled one
        advisory.unlock(connection, _RESET_UNLOCK, (RESET_LOCK,), key=RESET_LOCK, owner="reports.reset")
    return deleted


class ResetRunning(Exception):
    """Another run of `reset` holds `RESET_LOCK`; this one changed nothing."""


_DURABLE_LOCK = (
    "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'on', true) OFFSET 0) s"
)
"""Waits for `REPORT_LOCK` and sets `synchronous_commit` on for the first and the last transaction of `reset` only,
whatever the server's or the role's default."""


def _begin(connection: Connection, now: datetime) -> None:
    """The first transaction of `reset`: the cursor at `seq` 0, no time it reached the head, the marker `reset_at` set,
    committed durably - from its commit on the job does not step, whatever the tables hold."""
    with connection.transaction():
        connection.execute(_DURABLE_LOCK, (REPORT_LOCK,))
        connection.execute(
            "INSERT INTO hub.report_cursor (id, seq, stepped_at, reached_at, reset_at) VALUES (1, 0, %s, NULL, %s)"
            " ON CONFLICT (id) DO UPDATE SET (seq, stepped_at, reached_at, reset_at) = (0, EXCLUDED.stepped_at, NULL,"
            " EXCLUDED.reset_at)",
            (now, now),
        )


def _finish(connection: Connection) -> None:
    """The last transaction of `reset`, after every delete step: it clears the marker `reset_at` and commits durably,
    waiting for the flush of the write-ahead log up to its commit - which holds every earlier step of the reset, since
    the log is flushed in its order. So the job steps again only once every derived row is gone, and once `reset`
    returns a crash of the database can bring back neither a deleted row nor the marker."""
    with connection.transaction():
        connection.execute(_DURABLE_LOCK, (REPORT_LOCK,))
        connection.execute("UPDATE hub.report_cursor SET reset_at = NULL WHERE id = 1")
