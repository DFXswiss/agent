"""The counts of the task counters the hub keeps as tasks change (ADR-108 section 1b; ADR-1191, inventory V67).

Before #2196 the counters (`agent_hub.tasks.read.count_tasks`) read every task of their workgroups with its attention
record on each request; at 100,000 tasks single requests passed 100 ms. Here the hub keeps the counts outside the
request path (migration `20261223094944_task_counts_kept`):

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
  corrected by the difference, so the answer is the count of the request's own snapshot. None when the kept counts
  cannot answer exactly: a workgroup not `ready`, more than `READ_PENDING_MAX` marked tasks, or a day that does not
  start on a quarter hour of UTC. The request then reads every task of its workgroups while they hold at most
  `PRESENT_MAX` tasks, and above that answers `counting` instead of figures (`counting`; a day off a quarter hour
  always reads every task).
- **Backfill** (`build_step`). A workgroup that is `building` under a new generation first has its kept rows set to
  zero in steps of at most `ZERO_PAGE` rows (`_zero`), then is counted in steps of `BUILD_STEP` tasks along the
  index `task_wg`; then its catch-up (`_catch_up`) folds the tasks of it marked since the backfill began (`since_xmin`)
  in steps of at most `FOLD_BATCH`, in rounds like the fold's, and sets it `ready` with a step that folded every mark
  of its round at once. A step of the job is a fold step or a backfill step, never both (`step`); the backfill takes
  the building workgroup with the fewest catch-up rounds that ended without it becoming ready (`catch_rounds`).
- **Drift** (`check`). Once per `CHECK_INTERVAL` the job counts one ready workgroup fully and compares it, in one
  snapshot (`REPEATABLE READ`), with what a request reads; a difference is logged, counted and starts a new backfill
  under the next generation.
- **State** (`status`): `GET /v1/orgs/{org}/tasks/counts/status`.

**Per person and per topic** (part 2, #2239, migration `20261223162335_task_counts_by`): each task also counts under
one value of each dimension of `DIMENSIONS` (`dimensions`) in `hub.task_count_by`, and a closed one per quarter hour in
`hub.task_count_by_closed` (every dimension but `subject`). `hub.task_count_key` keeps the task's owner, person and
topic beside its key, so the fold and the read's correction derive the old value of every dimension. A counter request
with one of `assignee`, `topic` and `mine=1` reads the rows of that selection (`By`; `mine=1` the owner and the person
in the caller's set minus the pairs with both in it, the set read in the same statement), and `people=1` reads the rows
of `subject` summed per person in SQL (`counted_people`). IDs are kept as stored; an agent is read as its user by the
request (it gets its user when it is confirmed, which marks no task). The drift check reads these rows in pages of
`CHECK_PAGE`.

**The writer** (Review 2 of #2239, finding 1). The previous release's job keeps the counts of part 1 only. Every
transaction of this job that writes its state names it (`WRITER_SQL`); a write of the fold's or a backfill's state by
any other code sets `hub.task_count_job.by_stale` (the trigger `task_count_writer`). While it is set, the reads of the
counts per person and topic and the drift check answer None in the same statement that reads them (`_BY_TRUSTED`), and
the next step of this job starts every workgroup again (`restart`), which clears it. And per generation: a workgroup
becomes `ready` here with `by_generation` its generation, so a generation another release's job set `ready` is never
read per person and topic, also when the mark of that write were lost (`_BY_READY`), and this job counts it again.
The previous release's job may take over a backfill at any commit of this one: it ends a zeroing with its own, goes on
counting from the cursor, and reads a catch-up as a backfill with nothing left to count (`COUNTED`), which it ends by
folding the marks since `since_xmin`; so its counts of part 1 stay exact, and its write sets `by_stale`.

A step that fails is rolled back whole; the job counts the failed steps in a row (`attempts`, the error's class) and
waits `BACKOFF_SECONDS` before the next pass. Nothing is deleted (rule E-66): a count that falls to zero stays a row.
The job runs whatever a feature switch says (ADR-1191 section 6: a repair is never behind one).
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import CLOSED, DONE, OVERVIEW, WORK_STATES, overview_of, situation_of, work_state_of
from agent_hub.attention.read import situation_clause, work_state_clause
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.tasks.people import ACTIVE_STATES, OPEN_STATUSES

LOG = logging.getLogger("agent_hub.tasks.kept")
Connection = psycopg.Connection[Any]

FOLD_BATCH = 250
"""The marked tasks one fold step takes at most. Each writes up to two rows of each dimension per task (part 2): a
step of 1,000 took 140 ms at 5,000 tasks of 1,000 people (inventory V67), one of 250 stays within 100 ms."""
BUILD_BATCH = 2000
"""The tasks one statement of the full count reads at most (`full_counts`)."""
BUILD_STEP = 500
"""The tasks one backfill step counts at most: a step of 2,000 took up to 179 ms at 5,000 tasks of 1,000 people with
the rows per dimension (inventory V67), one of 500 stays within 100 ms; a step is one transaction, so this also
bounds the time the job holds its row locks."""
ZERO_PAGE = 2000
"""The kept rows of a workgroup one step of a new generation sets to zero at most, over its four tables (`_zero`): one
statement per table over every row took up to 273 ms for 68,570 rows at 100,000 tasks, about 440 ms for the step
(Review 1 of #2239); 2,000 rows took at most 16.5 ms (inventory V67)."""
READ_PENDING_MAX = 1000
"""The marked tasks a request corrects the kept counts by at most; with more it takes the present read within
`PRESENT_MAX` tasks and answers `counting` above."""
PASS_STEPS = 50
"""The steps of one pass of the job."""
FOLD_TURN = 4
"""The fold steps in a row after which the next step is the backfill's turn (`step`, `hub.task_count_job.fold_run`;
Review 2 of #2239 at 7204770, finding 1): while a workgroup is building, at least every fifth step of the job is a
backfill step, and the fold keeps at least four of five steps while tasks are marked faster than it folds them."""
PAUSE_SECONDS = 0.01
"""The pause after each step: the job runs in the hub's process beside its requests (as `workitems.follow`)."""
INTERVAL_SECONDS = 1.0
"""The time between two passes: a change is folded within about a second."""
CHECK_INTERVAL = timedelta(hours=24)
"""How often each ready workgroup is counted fully against its kept counts."""
CHECK_PAGE = 5000
"""The rows of `hub.task_count_by` or `hub.task_count_by_closed` one statement of the drift check reads at most."""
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
WRITER_SQL = "SELECT pg_catalog.set_config('agent_hub.task_counts', 'by', true)"
"""This release's job names itself as the writer of the kept counts for its transaction (migration
`20261223162335_task_counts_by`, `task_count_writer`): a write of the job's or a workgroup's state without it - by the
previous release, which does not keep the counts per person and topic - sets `by_stale`."""
_BY_TRUSTED = "NOT EXISTS (SELECT 1 FROM hub.task_count_job j WHERE j.id = 1 AND j.by_stale)"
"""The counts per person and topic were kept by this release's job alone since it last started them; a condition of
part 0 of every read of them, so it holds in the read's own snapshot."""
_BY_READY = "g.state = 'ready' AND g.by_generation = g.generation"
"""A workgroup whose counts per person and topic are read: `ready` in a generation this release's job built
(`by_generation`, set with `ready` by `_catch_up`). A generation the previous release's job set `ready` has none, so a
lost mark of its write (`_BY_TRUSTED`) still never makes its counts per person and topic read (Review 1 of #2239)."""

KEY_SQL = (
    "t.state, t.status, t.urgency, COALESCE(a.category, ''), COALESCE(a.reason, ''),"
    f" CASE WHEN a.category = '{DONE}' AND a.reason = '{CLOSED}'"
    " THEN date_bin('15 minutes', a.since, TIMESTAMPTZ '2000-01-01 00:00:00+00') END,"
    " t.owner_id, t.assignee_id, t.topic_id"
)
"""The key of a task `t` with its attention record `a` (none: `''`), for a closed task the quarter hour of UTC in
which its record entered `done/closed`, and its owner, person and topic - the nine values `hub.task_count_key`
keeps."""
KEPT_KEY_COLUMNS = "state, status, urgency, category, reason, slot, owner_id, assignee_id, topic_id"
"""The same nine values as columns of `hub.task_count_key`."""
DIMENSIONS = ("assignee", "topic", "owner", "pair", "subject")
"""The dimensions of `hub.task_count_by` (`dimensions`); `hub.task_count_by_closed` keeps every one but `subject`."""
SUBJECT = "subject"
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

_MARK_KEY = "count_xid IS NOT NULL AND {r}.count_xid + 0 >= {w} AND {r}.count_xid + 0 < " + XMAX_SQL
"""The marks at or above `{w}` of the rows `{r}`, by the expression key of `task_count_wg_xid` and
`task_attention_count_wg_xid`: only those indexes fit it (`MARKED_IN_SQL`)."""
MARKED_IN_SQL = (
    "SELECT m.id FROM ((SELECT t.id FROM hub.task t WHERE t.wg_id = ANY({wgs}) AND t."
    + _MARK_KEY.replace("{r}", "t")
    + " LIMIT {n}) UNION (SELECT a.task_id FROM hub.task_attention a WHERE a.wg_id = ANY({wgs}) AND a."
    + _MARK_KEY.replace("{r}", "a")
    + " LIMIT {n})) m(id)"
)
"""The tasks of the workgroups `{wgs}` marked at or above a watermark `{w}`, for a request: each table's ranges of the
indexes `task_count_wg_xid` and `task_attention_count_wg_xid` (migration `20261224093005_task_counts_wg_xid_index`),
read only for the requested workgroups and cut at `{n}` (`READ_PENDING_MAX + 1`) before the two are de-duplicated - the
marks of other workgroups are never read, and no request reads more than `2 * {n}` marks (Review 2 of #2239 at 3168418,
finding 1). The second key of those indexes is `count_xid + 0`, which only this read names: on the plain column the
planner took the job's index of every mark (`task_count_xid`) in a generic plan and with the watermark a column of the
job's row (the state route), and read every mark of the other workgroups (3,010 rows for 10 marks, `tr-a1e39de9616d`);
with the expression no other index fits, in a generic or a custom plan, on stale or fresh statistics (migration
`20261224093005_task_counts_wg_xid_index`). The answer is exact while neither part reached `{n}`; when one did, the
request holds more than
`READ_PENDING_MAX` marked tasks and takes no correction (`read_kept`, `counted_people`, `status`). A task never changes
its workgroup (no write of `hub.task.wg_id` after its insert), and its attention record carries the task's workgroup,
so a mark of either table is found by the workgroup it counts in. The job's fold reads every mark (`MARKED_SQL`)."""

Key = tuple[str, str, str, str, str]
"""`(state, status, urgency, category, reason)`; `''` for a task without an attention record."""
ClosedKey = tuple[datetime, str, str, str]
"""`(slot, state, status, urgency)` of a closed task."""


ByKey = tuple[str, str, str, str, str, str, str]
"""`(dim, value, state, status, urgency, category, reason)` of `hub.task_count_by`."""
ByClosedKey = tuple[str, str, datetime, str, str, str]
"""`(dim, value, slot, state, status, urgency)` of `hub.task_count_by_closed`."""


def _text(value: UUID | None) -> str:
    """An ID as a value of a dimension: `''` for none."""
    return "" if value is None else str(value)


@dataclass(frozen=True)
class Counted:
    """The key a task is counted under, its quarter hour (closed tasks only), its owner, person and topic."""

    key: Key
    slot: datetime | None
    owner: UUID | None = None
    assignee: UUID | None = None
    topic: UUID | None = None

    @staticmethod
    def of(row: Sequence[Any]) -> Counted:
        return Counted(
            cast(Key, tuple(row[:5])),
            cast(datetime | None, row[5]),
            cast(UUID | None, row[6]),
            cast(UUID | None, row[7]),
            cast(UUID | None, row[8]),
        )

    def dimensions(self) -> list[tuple[str, str]]:
        """The value of each dimension the task counts under (`DIMENSIONS`): `pair` only with a person."""
        owner, assignee = _text(self.owner), _text(self.assignee)
        found = [("assignee", assignee), ("topic", _text(self.topic)), ("owner", owner), (SUBJECT, assignee or owner)]
        if self.assignee is not None:
            found.append(("pair", f"{owner}/{assignee}"))
        return found


@dataclass
class Counts:
    """Kept counts with their changes: per key, per closed quarter hour, and both per dimension and value."""

    main: Counter[Key] = field(default_factory=Counter)
    closed: Counter[ClosedKey] = field(default_factory=Counter)
    by: Counter[ByKey] = field(default_factory=Counter)
    by_closed: Counter[ByClosedKey] = field(default_factory=Counter)

    def add(self, counted: Counted | None, sign: int) -> None:
        if counted is None:
            return
        self.main[counted.key] += sign
        state, status, urgency = counted.key[:3]
        if counted.slot is not None:
            self.closed[(counted.slot, state, status, urgency)] += sign
        for dim, value in counted.dimensions():
            self.by[(dim, value, *counted.key)] += sign
            if counted.slot is not None and dim != SUBJECT:
                self.by_closed[(dim, value, counted.slot, state, status, urgency)] += sign

    def change(self, old: Counted | None, new: Counted | None) -> None:
        if old != new:
            self.add(old, -1)
            self.add(new, 1)


@dataclass(frozen=True)
class By:
    """The one selection of a counter request the counts per dimension answer (ADR-108 section 1b, part 2): `assignee`
    or `topic` with its value (`''` for none), or `mine` with the caller."""

    kind: str
    value: str = ""
    user: UUID | None = None

    def weight(self, counted: Counted, mine: frozenset[str]) -> int:
        """How often a task counts in the selection: 0 or 1. `mine`: the caller and the caller's agents."""
        if self.kind == "assignee":
            return int(_text(counted.assignee) == self.value)
        if self.kind == "topic":
            return int(_text(counted.topic) == self.value)
        return int(_text(counted.owner) in mine or _text(counted.assignee) in mine)


def on_slot(today: datetime) -> bool:
    """Whether an instant is the start of a quarter hour of UTC (the start of a day in every time zone of today)."""
    return (today - SLOT_ORIGIN) % SLOT == timedelta(0)


# --- the read ---


_COLUMNS = (
    ("state", "text"),
    ("status", "text"),
    ("urgency", "text"),
    ("category", "text"),
    ("reason", "text"),
    ("slot", "timestamptz"),
    ("owner", "uuid"),
    ("assignee", "uuid"),
    ("topic", "uuid"),
    ("n", "bigint"),
    ("same", "boolean"),
    *((f"k_{name}", kind) for name, kind in (("state", "text"), ("status", "text"), ("urgency", "text"))),
    *((f"k_{name}", kind) for name, kind in (("category", "text"), ("reason", "text"), ("slot", "timestamptz"))),
    *((f"k_{name}", "uuid") for name in ("owner", "assignee", "topic")),
    ("aux", "text"),
)
"""The columns of every part of the read (`_READ_TEMPLATE`), each part filling its own."""


def _part(part: int, tail: str, **given: str) -> str:
    """One part of the read: its number, its columns (the others typed NULL) and the rest of its statement."""
    return f"SELECT {part}, " + ", ".join(given.get(name, f"NULL::{kind}") for name, kind in _COLUMNS) + f" {tail}"


_KEY_COLUMNS = {"state": "c.state", "status": "c.status", "urgency": "c.urgency"}
_MAIN_COLUMNS = {**_KEY_COLUMNS, "category": "c.category", "reason": "c.reason", "n": "sum(c.tasks)::bigint"}
_MAIN_GROUP = "GROUP BY c.state, c.status, c.urgency, c.category, c.reason"
_CLOSED_GROUP = "GROUP BY c.state, c.status, c.urgency{slots}"
_MINE_SET = (
    "s(v) AS (SELECT %(user)s::text UNION SELECT g.id::text FROM hub.agent g WHERE g.user_id = %(user)s::uuid),"
    " m(dim, v) AS (SELECT 'owner', v FROM s UNION ALL SELECT 'assignee', v FROM s)"
)
"""The caller and the caller's agents (`agent_hub.tasks.read.MINE_SQL`), as values of a dimension (`s`), and the
rows of `mine=1` they name by value (`m`): the owner in the set and the person in the set - two per member of the set.
"""
_PAIR_LOW, _PAIR_HIGH = "00000000-0000-0000-0000-000000000000", "ffffffff-ffff-ffff-ffff-ffffffffffff"


_BY_READ = {
    "task_count_by": "c.dim, c.value, c.state, c.status, c.urgency, c.category, c.reason, c.tasks",
    "task_count_by_closed": "c.dim, c.value, c.slot, c.state, c.status, c.urgency, c.tasks",
}
"""The columns of the kept rows per person and topic a part reads from `_mine_rows`, named (a part never depends on
the position of a column, `tests/platform/migrations/test_positions.py`)."""


def _mine_rows(table: str, more: str) -> str:
    """The rows of `table` that `mine=1` reads, as the source `c` of a part: the rows of the owners and persons in the
    set (`m`), read per pair of dimension and value along the table's key (an `OR` over the dimensions read every row
    of the counted workgroups, 20.9 ms at 100,000 tasks, inventory V67), and the stored pairs with both in the set.

    The pairs are read per owner in the set, as the range of the key from its first to its last possible pair (a pair
    is `<owner>/<person>`, two IDs in lower-case text), and kept where the person is in the set as well: the pairs the
    tasks of the workgroups actually store, never every pair of two members of the set - a caller with 1,000 agents
    named about a million of them, and one such statement took 20,271.8 ms (Review 2 of #2239 at b4948d6, finding 3).
    So the read is linear in the set and the rows it finds, as the rows of the owners and persons are."""
    columns = _BY_READ[table]
    return (
        f"FROM (SELECT {columns} FROM hub.{table} c WHERE c.wg_id = ANY(%(wgs)s) AND (c.dim, c.value) IN"
        f" (SELECT dim, v FROM m){more} AND c.tasks > 0 UNION ALL SELECT {columns} FROM s o JOIN hub.{table} c"
        f" ON c.wg_id = ANY(%(wgs)s) AND c.dim = 'pair' AND c.value BETWEEN o.v || '/{_PAIR_LOW}'"
        f" AND o.v || '/{_PAIR_HIGH}' WHERE split_part(c.value, '/', 1) = o.v"
        f" AND split_part(c.value, '/', 2) IN (SELECT v FROM s){more} AND c.tasks > 0) c"
    )


def _mine_scan(table: str, more: str) -> str:
    """The same rows of `table` as `_mine_rows`, read the other way: every row of the owners, persons and pairs of the
    counted workgroups (three ranges of the table's key per workgroup), kept where the owner, the person or both members
    of the pair are in the set (a hash of the set). Its cost follows the rows the workgroups keep, not the set:
    `_mine_rows` reads three ranges of the key per member of the set and workgroup, which took 100.6 to 106.8 ms for
    1,001 members (Review 2 of #2239 at b4948d6, finding 3). `MINE_PROBES_MAX` chooses between them."""
    return (
        f"FROM hub.{table} c WHERE c.wg_id = ANY(%(wgs)s) AND c.dim = ANY(ARRAY['owner', 'assignee', 'pair']){more}"
        " AND c.tasks > 0 AND CASE WHEN c.dim = 'pair' THEN split_part(c.value, '/', 1) IN (SELECT v FROM s)"
        " AND split_part(c.value, '/', 2) IN (SELECT v FROM s) ELSE c.value IN (SELECT v FROM s) END"
    )


MINE_PROBES_MAX = 600
"""The ranges of the key the read of `mine=1` reads by the members of the caller's set at most, three per member and
counted workgroup (`_mine_rows`); a set and workgroups with more read every row of the owners, persons and pairs of the
workgroups instead (`_mine_scan`). Measured on 100,000 tasks of 1,000 people (Review 2 of #2239 at b4948d6, finding 3):
by the members 7.1 ms for 1,001 members in one workgroup and 12.3 ms in 400, by the rows 4.2 and 8.2 ms; but by the
members a generic plan of the prepared statement over tables without statistics took 385.7 ms for 1,001 members in
one workgroup, by the rows 2.3 ms. A set of up to three members in up to 66 workgroups - the reader of one workgroup
with two agents of inventory V67, 2.3 ms - keeps the read by the members."""
_MEMBERS_SQL = "SELECT 1 + count(*) FROM hub.agent WHERE user_id = %s"
"""The caller and its agents (the set `s` of `_MINE_SET`), counted along the index `agent_user`."""

_MINE_SUM = "sum(CASE WHEN c.dim = 'pair' THEN -c.tasks ELSE c.tasks END)::bigint"
"""A task whose owner and person are both in the set counts once: once as owner, once as person, minus its pair."""

_SOURCES = {
    None: (
        "FROM hub.task_count c WHERE c.wg_id = ANY(%(wgs)s) AND c.tasks > 0",
        "FROM hub.task_count_closed c WHERE c.wg_id = ANY(%(wgs)s) AND c.slot >= %(since)s AND c.tasks > 0",
        "sum(c.tasks)::bigint",
    ),
    "value": (
        "FROM hub.task_count_by c WHERE c.wg_id = ANY(%(wgs)s) AND c.dim = %(dim)s AND c.value = %(value)s"
        " AND c.tasks > 0",
        "FROM hub.task_count_by_closed c WHERE c.wg_id = ANY(%(wgs)s) AND c.dim = %(dim)s AND c.value = %(value)s"
        " AND c.slot >= %(since)s AND c.tasks > 0",
        "sum(c.tasks)::bigint",
    ),
    "mine": (
        _mine_rows("task_count_by", ""),
        _mine_rows("task_count_by_closed", " AND c.slot >= %(since)s"),
        _MINE_SUM,
    ),
    "mine_scan": (
        _mine_scan("task_count_by", ""),
        _mine_scan("task_count_by_closed", " AND c.slot >= %(since)s"),
        _MINE_SUM,
    ),
}
"""Where parts 1 and 2 read for each selection (`By`): every task, one value of a dimension, or `mine=1` (by the
members of the caller's set, or by the rows of the workgroups: `MINE_PROBES_MAX`)."""
_MINE_SOURCES = ("mine", "mine_scan")


def _read_sql(source: str | None, *, slots: bool) -> str:
    main, closed, total = _SOURCES[source]
    pending = (
        "(SELECT 3, "
        + KEY_SQL
        + ", 1::bigint, k.generation IS NOT DISTINCT FROM g.generation, "
        + ", ".join(f"k.{name}" for name in KEPT_KEY_COLUMNS.split(", "))
        + ", NULL::text FROM p JOIN hub.task t ON t.id = p.id AND t.wg_id = ANY(%(wgs)s)"
        " LEFT JOIN hub.task_attention a ON a.task_id = t.id LEFT JOIN hub.task_count_key k ON k.task_id = t.id"
        " LEFT JOIN hub.task_count_wg g ON g.wg_id = t.wg_id LIMIT %(pending)s)"
    )
    # the counts per person and topic (and the drift check, which compares them) only while this release kept them
    by = source is not None or slots
    trusted = f" AND {_BY_TRUSTED}" if by else ""
    ready = _BY_READY if by else "g.state = 'ready'"
    parts = [
        _part(
            0,
            f"FROM hub.task_count_wg g WHERE g.wg_id = ANY(%(wgs)s){trusted}",
            n=f"count(*) FILTER (WHERE {ready})",
        ),
        _part(1, f"{main} {_MAIN_GROUP}", **{**_MAIN_COLUMNS, "n": total}),
        _part(
            2,
            f"{closed} {_CLOSED_GROUP.format(slots=', c.slot' if slots else '')}",
            **_KEY_COLUMNS,
            slot="c.slot" if slots else "%(since)s::timestamptz",
            n=total,
        ),
        pending,
    ]
    ctes = ["p AS (" + MARKED_IN_SQL.format(wgs="%(wgs)s", w="%(w)s", n="%(pending)s") + ")"]
    if source in _MINE_SOURCES:
        ctes.append(_MINE_SET)
        parts.append(_part(4, "FROM s", aux="s.v"))
    return "WITH " + ", ".join(ctes) + " " + " UNION ALL ".join(parts)


_READ_SQL = {source: _read_sql(source, slots=False) for source in _SOURCES}
"""The reads of a request: the closed tasks at or after `since` summed per state, status and urgency - the request
needs no quarter hour, and a sum per quarter hour gave one row per quarter hour with a close (thousands in the
seeded scene of inventory M-PR2196, 33 ms of a 40 ms statement at 100,000 tasks).

Each is the read of the kept counts in one statement, so in one snapshot (module docstring): part 0 the counted
workgroups that are `ready`, part 1 the kept counts per key (of the selection), part 2 the closed tasks at or after
`since`, part 3 the tasks of the workgroups marked at or above the watermark `w` (`MARKED_IN_SQL`: each table's marks
cut at `pending` before they are de-duplicated) with their key now, whether the key last counted belongs
to their workgroup's generation, and that key; part 4, for `mine=1`, the caller and the caller's agents. The watermark
is a value of the statement, read just before it (`read_kept`): as a sub-select its value is unknown to the planner
when it plans the ranges of the marks, which it then estimates with the default share of a range instead of the
column's statistics."""
_READ_SLOTS_SQL = _read_sql(None, slots=True)
"""The read of the drift check: the closed tasks per quarter hour, as `full_counts` counts them."""

_WATERMARK_SQL = (
    f"SELECT watermark, cluster IS NOT DISTINCT FROM {CLUSTER_SQL} AND watermark <= {XMAX_SQL}"
    " FROM hub.task_count_job WHERE id = 1"
)
"""The watermark and whether it is this cluster's: a watermark copied from another cluster - another
system identifier, or a number above every transaction of this one - says nothing about the marks written here."""


@dataclass(frozen=True)
class Kept:
    """The kept counts of some workgroups at one snapshot, corrected by the marked tasks (`read_kept`); `pending` the
    marked tasks themselves, each with the key last counted for it (None: not counted) and its key now."""

    main: Counter[Key]
    closed: Counter[ClosedKey]
    pending: tuple[tuple[Counted | None, Counted], ...] = ()
    by: Counter[ByKey] = field(default_factory=Counter)
    by_closed: Counter[ByClosedKey] = field(default_factory=Counter)


_I_N, _I_SAME, _I_OLD, _I_AUX = 9, 10, 11, 20
"""The places of `n`, `same`, the old key and `aux` in a row of the read (after the part's number)."""
NO_JOB = -1
"""`_watermark` without the job's row: no workgroup is `ready` (a transaction number is never negative)."""


def _watermark(connection: Connection) -> int | None:
    """The watermark of the job, `NO_JOB` without the job's row, None for kept counts of another cluster: the job
    starts them again (`_job`), and until then every task is read. Every read of the kept counts takes it, so the
    guard covers every table of them."""
    held = connection.execute(_WATERMARK_SQL).fetchone()
    if held is None:
        return NO_JOB
    if not held[1]:
        LOG.info("tasks.counts_foreign read")
        return None
    return int(held[0])


def read_kept(
    connection: Connection, wgs: Sequence[UUID], since: datetime, *, slots: bool = False, by: By | None = None
) -> Kept | None:
    """The counts of the tasks of `wgs` at the statement's snapshot (`_READ_SQL`), of the selection `by` (every task
    without), with the closed ones per quarter hour at or after `since`; None when a workgroup is not `ready` or more
    than `READ_PENDING_MAX` tasks are marked.

    The watermark is read first, in its own snapshot: the job only raises it, so the statement after it reads the tasks
    marked since this watermark or a lower one - every task whose key changed since the job last counted it, and
    perhaps some it counted already, whose difference is zero. Without the job's row no workgroup is `ready`.
    `slots`: the closed tasks per quarter hour (the drift check); without, summed (`_READ_SQL`), and the closed counts
    are meaningful only summed over their quarter hours, as `counted_rows` sums them."""
    wanted = sorted(set(wgs))
    watermark = _watermark(connection)
    if watermark == NO_JOB:
        return None if wanted else Kept(Counter(), Counter())
    if watermark is None:
        return None
    params: dict[str, Any] = {"w": watermark, "wgs": wanted, "since": since, "pending": READ_PENDING_MAX + 1}
    source = None if by is None else ("mine" if by.kind == "mine" else "value")
    if source == "mine":
        members = int(cast(tuple[int], connection.execute(_MEMBERS_SQL, (cast(By, by).user,)).fetchone())[0])
        source = "mine" if 3 * members * len(wanted) <= MINE_PROBES_MAX else "mine_scan"
    if by is not None:
        params.update(dim=by.kind, value=by.value, user=None if by.user is None else str(by.user))
    found = connection.execute(_READ_SLOTS_SQL if slots else _READ_SQL[source], params).fetchall()
    read = _parts(found, len(wanted))
    if read is None:
        return None
    kept, mine = read
    if len(kept.pending) > READ_PENDING_MAX:
        LOG.info("tasks.counts_pending marked=%d over=%d", len(kept.pending), READ_PENDING_MAX)
        return None
    chosen = frozenset(mine)
    for old, new in kept.pending:
        if old == new:
            continue
        for counted, sign in ((_since(old, since), -1), (_since(new, since), 1)):
            weight = 0 if counted is None else 1 if by is None else by.weight(counted, chosen)
            if counted is None or not weight:
                continue
            kept.main[counted.key] += sign * weight
            if counted.slot is not None:
                kept.closed[(counted.slot, *counted.key[:3])] += sign * weight
    return kept


def _parts(found: Sequence[tuple[Any, ...]], workgroups: int) -> tuple[Kept, set[str]] | None:
    """The rows of the read by part (`_read_sql`): the counts, the marked tasks and the subjects of `mine`; None when
    not every one of the `workgroups` is `ready` (part 0)."""
    kept = Kept(Counter(), Counter())
    pending: list[tuple[Counted | None, Counted]] = []
    mine: set[str] = set()
    for row in found:
        part, values = row[0], row[1:]
        if part == 0:
            if int(values[_I_N]) != workgroups:
                return None
        elif part == 1:
            kept.main[cast(Key, tuple(values[:5]))] += int(values[_I_N])
        elif part == 2:
            kept.closed[(values[5], values[0], values[1], values[2])] += int(values[_I_N])
        elif part == 3:
            old = Counted.of(values[_I_OLD : _I_OLD + 9]) if values[_I_SAME] and values[_I_OLD] is not None else None
            pending.append((old, Counted.of(values[:9])))
        else:
            mine.add(str(values[_I_AUX]))
    return dataclasses.replace(kept, pending=tuple(pending)), mine


def _since(counted: Counted | None, since: datetime) -> Counted | None:
    """A key as the read counts it: the quarter hour only when it lies at or after `since` (part 2 reads only those)."""
    if counted is None or counted.slot is None or counted.slot >= since:
        return counted
    return dataclasses.replace(counted, slot=None)


def counted_rows(
    connection: Connection, wgs: Sequence[UUID], *, state: str | None, today: datetime, by: By | None = None
) -> list[tuple[Any, ...]] | None:
    """The rows `agent_hub.tasks.read.count_tasks` aggregates - `(status, urgency, category, reason, fresh, count)` of
    the tasks of `wgs` (with `state`: of that task state; with `by`: of that selection), `fresh` whether a closed task's
    record entered `done/closed` at or after `today` - from the kept counts, the same rows the present read groups
    (`read._counted`); None when they cannot answer exactly: the request then takes the present read within
    `PRESENT_MAX` tasks and answers `counting` above (module docstring)."""
    if not on_slot(today):
        return None
    kept = read_kept(connection, wgs, today, by=by)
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


PRESENT_MAX = 5000
"""The tasks of a request's workgroups up to which a counter request takes the present read while the kept counts
cannot answer it exactly (Review 2 of #2239 at b4948d6, finding 1). Over it the request answers `counting` instead
(`counting`): the present read of 100,000 tasks took up to 185.1 ms, 203 of 203 requests of
`/v1/me/tasks/counts?people=1` over 100 ms in the scene of 400 workgroups, and no bound of its statement or index keeps
it within 100 ms (inventory V67, which also holds the figures of both answers)."""
_PRESENT_FITS_SQL = "SELECT count(*) FROM (SELECT 1 FROM hub.task t WHERE t.wg_id = ANY(%s) LIMIT %s) n"
"""At most `PRESENT_MAX + 1` tasks of the workgroups, along the index of the tasks of a workgroup."""
BUILDING_REASON, MARKED_REASON = "building", "marked"


def present_fits(connection: Connection, wgs: Sequence[UUID]) -> bool:
    """Whether the present read of `wgs` stays within the bound of a request: at most `PRESENT_MAX` tasks."""
    found = connection.execute(_PRESENT_FITS_SQL, (sorted(set(wgs)), PRESENT_MAX + 1)).fetchone()
    return int(cast(tuple[int], found)[0]) <= PRESENT_MAX


def counting(connection: Connection, wgs: Sequence[UUID], *, by: bool) -> dict[str, str]:
    """`counting` of a counter request the kept counts cannot answer exactly and whose workgroups hold more than
    `PRESENT_MAX` tasks (contracts/changes/KEPT-COUNTS.md): the request answers no figure - none it could not count
    exactly, none counted before as if it were current - but the state the state route shows (`status`):
    `building` while the counts of one of `wgs` are being built or start again (also without the job's row, with the
    counts of another cluster, and - `by`, for the counts per person and topic - with counts another release set
    `ready`), else `marked`: more tasks were written since the job's last round than a request corrects
    (`READ_PENDING_MAX`). The job's next steps end either; nothing of it runs in the request."""
    wanted = sorted(set(wgs))
    watermark = _watermark(connection)
    if watermark is None or watermark == NO_JOB:
        return {"reason": BUILDING_REASON}
    ready = _BY_READY if by else "g.state = 'ready'"
    trusted = f" AND {_BY_TRUSTED}" if by else ""
    found = connection.execute(
        f"SELECT count(*) FILTER (WHERE {ready}) FROM hub.task_count_wg g WHERE g.wg_id = ANY(%s){trusted}", (wanted,)
    ).fetchone()
    every = int(cast(tuple[int], found)[0]) == len(wanted)
    return {"reason": MARKED_REASON if every else BUILDING_REASON}


_PERSON = "coalesce((SELECT ag.user_id FROM hub.agent ag WHERE ag.id = {s}), {s})"
"""The person of a subject `{s}` (`agent_hub.tasks.people.PERSON_SQL`): an agent read as its user, once per subject."""
_PEOPLE_PENDING = (
    "(SELECT 3, NULL::uuid, NULL::bigint, NULL::bigint, "
    + ", ".join("NULL::bigint" for _ in WORK_STATES)
    + ", t.state, t.status, t.urgency, COALESCE(a.category, ''), COALESCE(a.reason, ''), "
    + _PERSON.format(s="coalesce(t.assignee_id, t.owner_id)")
    + ", k.generation IS NOT DISTINCT FROM g.generation, k.state, k.status, k.urgency, k.category, k.reason, "
    + _PERSON.format(s="coalesce(k.assignee_id, k.owner_id)")
    + " FROM p JOIN hub.task t ON t.id = p.id AND t.wg_id = ANY(%s)"
    " LEFT JOIN hub.task_attention a ON a.task_id = t.id LEFT JOIN hub.task_count_key k ON k.task_id = t.id"
    " LEFT JOIN hub.task_count_wg g ON g.wg_id = t.wg_id LIMIT %s)"
)
_PEOPLE_TAIL = (
    ", NULL::text, NULL::text, NULL::text, NULL::text, NULL::text, NULL::uuid, NULL::boolean, NULL::text, NULL::text,"
    " NULL::text, NULL::text, NULL::text, NULL::uuid"
)
"""The columns of the marked tasks, empty in parts 0 and 1."""


@dataclass(frozen=True)
class PersonRow:
    """The open tasks of one person (`agent_hub.tasks.people`): `open`, `active` and per task state."""

    person: UUID
    open: int
    active: int
    by_work_state: tuple[int, ...]


def _people_filter(ticket: Any, state: str | None) -> tuple[list[str], list[Any]]:
    """The conditions over a kept row `c` (category and reason NULL for a task without a record) of every filter of
    the request but the person, the topic and `mine`, as the present read of `people` applies them."""
    statuses = [status for status in OPEN_STATUSES if ticket.status is None or status == ticket.status]
    conditions: list[str] = ["c.status = ANY(%s)"]
    params: list[Any] = [statuses]
    if state is not None:
        conditions.append("c.state = %s")
        params.append(state)
    if ticket.urgency is not None:
        conditions.append("c.urgency = %s")
        params.append(ticket.urgency)
    if ticket.overview is not None:
        conditions.append("(c.category = ANY(%s) AND NOT (c.category = %s AND c.reason = %s))")
        params.extend([list(OVERVIEW[ticket.overview]), DONE, CLOSED])
    if ticket.situation is not None:
        condition, values = situation_clause(ticket.situation, "c")
        conditions.append(condition)
        params.extend(values)
    if ticket.work_state is not None:
        condition, values = work_state_clause(ticket.work_state, "c")
        conditions.append(condition)
        params.extend(values)
    return conditions, params


def _person_matches(key: Key, ticket: Any, state: str | None) -> bool:
    """`_people_filter` for one key, in Python (the correction by the marked tasks)."""
    key_state, status, urgency, category, reason = key
    if status not in OPEN_STATUSES or (ticket.status is not None and status != ticket.status):
        return False
    if (state is not None and key_state != state) or (ticket.urgency is not None and urgency != ticket.urgency):
        return False
    recorded = category != ""
    if ticket.overview is not None and not (recorded and overview_of(category, reason) == ticket.overview):
        return False
    if ticket.situation is not None and not (recorded and situation_of(category, reason) == ticket.situation):
        return False
    return ticket.work_state is None or (recorded and work_state_of(category, reason) == ticket.work_state)


def counted_people(
    connection: Connection, wgs: Sequence[UUID], *, state: str | None, ticket: Any
) -> list[PersonRow] | None:
    """`people` of the counters (`agent_hub.tasks.people.count_people`) from the kept counts of `subject`: the open
    tasks of the counted workgroups per person, the most first, then the person; None when the request must take the
    present read. `ticket` holds the request's status, urgency, overview, situation and work state (a request with a
    person, a topic, `mine=1` or a query never comes here). Only the workgroups `wgs`, which the caller reads, are
    counted, and only their persons named (ADR-906 invariant 2)."""
    wanted = sorted(set(wgs))
    watermark = _watermark(connection)
    if watermark is None or (watermark == NO_JOB and wanted):
        return None
    if not wanted:
        return []
    conditions, condition_params = _people_filter(ticket, state)
    per_state = [work_state_clause(work, "c") for work in WORK_STATES]
    sums = "".join(f", sum(c.tasks) FILTER (WHERE {condition}) AS c{i}" for i, (condition, _) in enumerate(per_state))
    totals = "".join(f", sum(s.c{i})::bigint" for i in range(len(WORK_STATES)))
    statement = (
        "WITH p AS (" + MARKED_IN_SQL.format(wgs="%s", w="%s", n="%s") + "), c AS (SELECT c.value, c.state, c.status,"
        " c.urgency,"
        " NULLIF(c.category, '') AS category, NULLIF(c.reason, '') AS reason, c.tasks FROM hub.task_count_by c"
        " WHERE c.wg_id = ANY(%s) AND c.dim = 'subject' AND c.tasks > 0)"
        f" SELECT 0, NULL::uuid, count(*) FILTER (WHERE {_BY_READY}), NULL::bigint, "
        + ", ".join("NULL::bigint" for _ in WORK_STATES)
        + _PEOPLE_TAIL
        + f" FROM hub.task_count_wg g WHERE g.wg_id = ANY(%s) AND {_BY_TRUSTED}"
        " UNION ALL SELECT 1, "
        + _PERSON.format(s="s.value::uuid")
        + f", sum(s.n)::bigint, sum(s.active)::bigint{totals}"
        + _PEOPLE_TAIL
        + " FROM (SELECT c.value, sum(c.tasks) AS n, sum(c.tasks) FILTER (WHERE c.state = ANY(%s)) AS active"
        + sums
        + " FROM c WHERE "
        + " AND ".join(conditions)
        + " GROUP BY c.value) s GROUP BY 2 UNION ALL "
        + _PEOPLE_PENDING
    )
    params = [
        wanted,
        watermark,
        READ_PENDING_MAX + 1,
        wanted,
        watermark,
        READ_PENDING_MAX + 1,
        wanted,
        wanted,
        list(ACTIVE_STATES),
        *(value for _, values in per_state for value in values),
        *condition_params,
        wanted,
        READ_PENDING_MAX + 1,
    ]
    found = connection.execute(statement, params).fetchall()
    width = len(WORK_STATES)
    people: dict[UUID, list[int]] = {}
    pending = 0
    for row in found:
        part = row[0]
        if part == 0:
            if int(row[2]) != len(wanted):
                return None
        elif part == 1:
            people[row[1]] = [int(value or 0) for value in row[2 : 4 + width]]
        else:
            pending += 1
            _correct_person(people, row[4 + width :], ticket, state)
    if pending > READ_PENDING_MAX:
        LOG.info("tasks.counts_pending marked=%d over=%d", pending, READ_PENDING_MAX)
        return None
    rows = [PersonRow(person, c[0], c[1], tuple(c[2:])) for person, c in people.items() if c[0] > 0]
    return sorted(rows, key=lambda row: (-row.open, str(row.person)))


def _correct_person(people: dict[UUID, list[int]], tail: Sequence[Any], ticket: Any, state: str | None) -> None:
    """One marked task of `counted_people` (`_PEOPLE_PENDING`): off the person and key last counted, onto those now."""
    new_key, new_person = cast(Key, tuple(tail[0:5])), tail[5]
    old_key = cast(Key, tuple(tail[7:12])) if tail[6] and tail[7] is not None else None
    if old_key is not None and (old_key, tail[12]) == (new_key, new_person):
        return
    for key, person, sign in ((old_key, tail[12], -1), (new_key, new_person, 1)):
        if key is None or not _person_matches(key, ticket, state):
            continue
        counts = people.setdefault(person, [0] * (2 + len(WORK_STATES)))
        counts[0] += sign
        if key[0] in ACTIVE_STATES:
            counts[1] += sign
        work = work_state_of(key[3], key[4]) if key[3] else None
        if work is not None:
            counts[2 + WORK_STATES.index(work)] += sign


# --- the job ---


@dataclass(frozen=True)
class Job:
    """The job's one row, read under its lock."""

    watermark: int
    round_xmin: int | None
    round_cursor: UUID | None
    attempts: int
    failed_at: datetime | None
    fold_run: int = 0
    round_xmax: int | None = None


_FOREIGN_SQL = (
    f"cluster IS DISTINCT FROM {CLUSTER_SQL} OR watermark > {XMAX_SQL} OR round_xmin > {XMAX_SQL}"
    f" OR round_xmax > {XMAX_SQL}"
    f" OR EXISTS (SELECT 1 FROM hub.task_count_wg g WHERE g.since_xmin > {XMAX_SQL} OR g.catch_xmin > {XMAX_SQL}"
    f" OR g.catch_xmax > {XMAX_SQL})"
)
"""Whether the job's state is another cluster's: another system identifier, or a transaction number - the watermark,
the round's `xmin` or upper mark, a backfill's `since_xmin`, a catch-up round's `xmin` or upper mark - above every
transaction of this cluster. A number this cluster wrote is the oldest running transaction or the `xmax` of an earlier
snapshot, so it never lies above the `xmax` of a later one. Every way data
arrives here keeps or breaks this in one of those two ways: a data-only copy of the tables into another cluster (the
volume cache) and a `pg_upgrade` bring another system identifier; a point-in-time recovery and a promoted replica keep
the cluster and its transaction numbers, and their kept counts belong to the data they recovered; the hub's own
export carries no kept count at all (`agent_hub.backup.tables.EXCLUDED`)."""


def _job(connection: Connection, now: datetime | None = None) -> Job:
    """The job's row under its lock, entered at the first pass with the watermark at that snapshot and this cluster's
    identifier: no workgroup is `ready` before it, and a backfill folds every task marked since it began
    (`build_step`). A row of another cluster (`_FOREIGN_SQL`), or one another writer moved (`by_stale`, the module
    docstring's writer), starts the kept counts again (`restart`)."""
    connection.execute(WRITER_SQL)
    connection.execute(
        f"INSERT INTO hub.task_count_job (id, watermark, cluster) VALUES (1, ({XMIN_SQL}), {CLUSTER_SQL})"
        " ON CONFLICT (id) DO NOTHING"
    )
    found = connection.execute(
        f"SELECT watermark, round_xmin, round_cursor, attempts, failed_at, {_FOREIGN_SQL}, by_stale, fold_run,"
        " round_xmax FROM hub.task_count_job WHERE id = 1 FOR UPDATE"
    ).fetchone()
    row = cast(tuple[Any, ...], found)
    if row[5] or row[6]:
        restart(connection, now, reason="foreign" if row[5] else "writer")
        return _job(connection, now)
    # a workgroup another release's job set `ready` (`_BY_READY`): counted again under its next generation
    other = connection.execute(
        f"UPDATE hub.task_count_wg SET {_NEW_GENERATION} WHERE state = %s"
        " AND by_generation IS DISTINCT FROM generation",
        (BUILDING, now, READY),
    )
    if other.rowcount:
        LOG.warning("tasks.counts_generation restarted=%d", other.rowcount)
    return Job(
        watermark=row[0],
        round_xmin=row[1],
        round_cursor=row[2],
        attempts=row[3],
        failed_at=row[4],
        fold_run=int(row[7]),
        round_xmax=row[8],
    )


_NEW_GENERATION = (
    "state = %s, generation = generation + 1, cursor_at = NULL, cursor_id = NULL, since_xmin = NULL,"
    " catch_xmin = NULL, catch_cursor = NULL, catch_xmax = NULL, catch_rounds = 0, zero_cursor = NULL, built = 0,"
    " started_at = %s"
)
"""The columns of a workgroup whose counts start again under its next generation (`building`, the cursors of the
zeroing, the backfill and its catch-up at their start), with `BUILDING` and the time as parameters."""


def restart(connection: Connection, now: datetime | None, *, reason: str = "foreign") -> int:
    """Start the kept counts again in the caller's transaction, which holds the job's row: the watermark at this
    snapshot's `xmin` and this cluster's identifier, no round, the counts per person and topic this release's again
    (`by_stale` cleared), and every workgroup `building` under its next generation (its counts set to zero by the first
    steps of its backfill, `_zero`). Logged as `tasks.counts_<reason>` (`foreign`: another cluster's; `writer`: another
    code wrote the job's state; `negative`: a count would fall below zero, `_negative`); the workgroups started
    again."""
    connection.execute(WRITER_SQL)
    connection.execute(
        f"UPDATE hub.task_count_job SET watermark = ({XMIN_SQL}), cluster = {CLUSTER_SQL}, round_xmin = NULL,"
        " round_cursor = NULL, round_xmax = NULL, by_stale = false WHERE id = 1"
    )
    found = connection.execute(f"UPDATE hub.task_count_wg SET {_NEW_GENERATION}", (BUILDING, now))
    LOG.warning("tasks.counts_%s restarted=%d", reason, found.rowcount)
    return found.rowcount


def register(connection: Connection, now: datetime) -> int:
    """Enter every workgroup without a row as `building` (one made after the migration); how many."""
    connection.execute(WRITER_SQL)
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
        row[0]: (int(row[1]), Counted.of(row[2:11]))
        for row in connection.execute(
            f"SELECT task_id, generation, {KEPT_KEY_COLUMNS} FROM hub.task_count_key WHERE task_id = ANY(%s)",
            (ids,),
        ).fetchall()
    }
    per_wg: dict[UUID, Counts] = {}
    changed: list[tuple[Any, ...]] = []
    for row in current:
        task, wg, generation = row[0], row[1], int(row[2])
        new = Counted.of(row[3:12])
        before = stored.get(task)
        counted = before is not None and before[0] == generation
        old = before[1] if before is not None and counted else None
        if counted and old == new:
            continue
        per_wg.setdefault(wg, Counts()).change(old, new)
        changed.append(_kept_row(task, wg, generation, new))
    _write_counts(connection, per_wg)
    _keep_keys(connection, changed)
    return len(changed)


def _kept_row(task: UUID, wg: UUID, generation: int, counted: Counted) -> tuple[Any, ...]:
    """The row of `hub.task_count_key` of a task counted under `counted`."""
    return (task, wg, generation, *counted.key, counted.slot, counted.owner, counted.assignee, counted.topic)


_BY_UP = (
    "INSERT INTO hub.task_count_by (wg_id, dim, value, state, status, urgency, category, reason, tasks)"
    " SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[],"
    " %s::text[], %s::bigint[]) ON CONFLICT (wg_id, dim, value, state, status, urgency, category, reason)"
    " DO UPDATE SET tasks = hub.task_count_by.tasks + EXCLUDED.tasks"
)
_BY_DOWN = (
    "UPDATE hub.task_count_by c SET tasks = c.tasks + d.delta FROM unnest(%s::uuid[], %s::text[], %s::text[],"
    " %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::bigint[]) AS d(wg_id, dim, value, state,"
    " status, urgency, category, reason, delta) WHERE c.wg_id = d.wg_id AND c.dim = d.dim AND c.value = d.value"
    " AND c.state = d.state AND c.status = d.status AND c.urgency = d.urgency AND c.category = d.category"
    " AND c.reason = d.reason"
)
_BY_CLOSED_UP = (
    "INSERT INTO hub.task_count_by_closed (wg_id, dim, value, slot, state, status, urgency, tasks)"
    " SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::timestamptz[], %s::text[], %s::text[],"
    " %s::text[], %s::bigint[]) ON CONFLICT (wg_id, dim, value, slot, state, status, urgency)"
    " DO UPDATE SET tasks = hub.task_count_by_closed.tasks + EXCLUDED.tasks"
)
_BY_CLOSED_DOWN = (
    "UPDATE hub.task_count_by_closed c SET tasks = c.tasks + d.delta FROM unnest(%s::uuid[], %s::text[],"
    " %s::text[], %s::timestamptz[], %s::text[], %s::text[], %s::text[], %s::bigint[]) AS d(wg_id, dim, value,"
    " slot, state, status, urgency, delta) WHERE c.wg_id = d.wg_id AND c.dim = d.dim AND c.value = d.value"
    " AND c.slot = d.slot AND c.state = d.state AND c.status = d.status AND c.urgency = d.urgency"
)


def _write_counts(connection: Connection, per_wg: dict[UUID, Counts]) -> None:
    """Add the differences to the kept counts: a positive one inserts or raises a row, a negative one lowers the row
    its key was counted in (it exists: the key was counted). Rows are never deleted (rule E-66)."""
    for name, up, down, width in (
        ("by", _BY_UP, _BY_DOWN, 9),
        ("by_closed", _BY_CLOSED_UP, _BY_CLOSED_DOWN, 8),
        ("main", _MAIN_UP, _MAIN_DOWN, 7),
        ("closed", _CLOSED_UP, _CLOSED_DOWN, 6),
    ):
        raised: list[tuple[Any, ...]] = []
        lowered: list[tuple[Any, ...]] = []
        for wg, counts in sorted(per_wg.items()):
            for key, delta in sorted(getattr(counts, name).items()):
                if delta:
                    (raised if delta > 0 else lowered).append((wg, *key, delta))
        for statement, rows in ((up, raised), (down, lowered)):
            if rows:
                connection.execute(statement, _columns(rows, width))


_MAIN_UP = (
    "INSERT INTO hub.task_count (wg_id, state, status, urgency, category, reason, tasks)"
    " SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[],"
    " %s::bigint[]) ON CONFLICT (wg_id, state, status, urgency, category, reason)"
    " DO UPDATE SET tasks = hub.task_count.tasks + EXCLUDED.tasks"
)
_MAIN_DOWN = (
    "UPDATE hub.task_count c SET tasks = c.tasks + d.delta FROM unnest(%s::uuid[], %s::text[], %s::text[],"
    " %s::text[], %s::text[], %s::text[], %s::bigint[]) AS d(wg_id, state, status, urgency, category, reason,"
    " delta) WHERE c.wg_id = d.wg_id AND c.state = d.state AND c.status = d.status AND c.urgency = d.urgency"
    " AND c.category = d.category AND c.reason = d.reason"
)
_CLOSED_UP = (
    "INSERT INTO hub.task_count_closed (wg_id, slot, state, status, urgency, tasks)"
    " SELECT * FROM unnest(%s::uuid[], %s::timestamptz[], %s::text[], %s::text[], %s::text[], %s::bigint[])"
    " ON CONFLICT (wg_id, slot, state, status, urgency)"
    " DO UPDATE SET tasks = hub.task_count_closed.tasks + EXCLUDED.tasks"
)
_CLOSED_DOWN = (
    "UPDATE hub.task_count_closed c SET tasks = c.tasks + d.delta FROM unnest(%s::uuid[], %s::timestamptz[],"
    " %s::text[], %s::text[], %s::text[], %s::bigint[]) AS d(wg_id, slot, state, status, urgency, delta)"
    " WHERE c.wg_id = d.wg_id AND c.slot = d.slot AND c.state = d.state AND c.status = d.status"
    " AND c.urgency = d.urgency"
)


def _columns(rows: Sequence[tuple[Any, ...]], width: int) -> list[list[Any]]:
    """The rows as one list per column, for `unnest`."""
    return [[row[index] for row in rows] for index in range(width)]


def _keep_keys(connection: Connection, rows: Sequence[tuple[Any, ...]]) -> None:
    """Keep the key each task is counted under now (`hub.task_count_key`)."""
    if not rows:
        return
    connection.execute(
        f"INSERT INTO hub.task_count_key (task_id, wg_id, generation, {KEPT_KEY_COLUMNS})"
        " SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::bigint[], %s::text[], %s::text[], %s::text[], %s::text[],"
        " %s::text[], %s::timestamptz[], %s::uuid[], %s::uuid[], %s::uuid[]) ON CONFLICT (task_id) DO UPDATE SET"
        " generation = EXCLUDED.generation, state = EXCLUDED.state, status = EXCLUDED.status,"
        " urgency = EXCLUDED.urgency, category = EXCLUDED.category, reason = EXCLUDED.reason, slot = EXCLUDED.slot,"
        " owner_id = EXCLUDED.owner_id, assignee_id = EXCLUDED.assignee_id, topic_id = EXCLUDED.topic_id",
        _columns(rows, 12),
    )


_ROUND_MARKED_SQL = MARKED_SQL.replace(XMAX_SQL, "%s").format(w="%s")
"""`MARKED_SQL` below a fixed upper mark instead of the statement's own `xmax`: the watermark and the upper mark as
parameters, twice (`fold_step`)."""
NOTHING, MORE, ROUND, BUILT = "nothing", "more", "round", "built"
"""What a step of the job did (`step`): nothing; a fold step after which its round goes on (`MORE`); the fold step that
ended its round (`ROUND`); a backfill step (`BUILT`)."""


def fold_step(connection: Connection, now: datetime, job: Job | None = None) -> str:
    """One step of the fold (module docstring) in the caller's transaction, which holds the job's lock: at most
    `FOLD_BATCH` marked tasks after the round's cursor; the round ends, and the watermark moves to its `xmin`, with the
    step that finds fewer. `NOTHING` when nothing is marked since the watermark (nothing written), `MORE` when the
    round goes on, `ROUND` when this step ended it - also with the tasks of its last batch (Review 2 of #2239 at
    609154f, finding 3: such a step is a fold step, and no backfill step follows in its transaction).

    A round is a finite set, as a catch-up's (`_catch_up`): its first step fixes its upper mark `round_xmax` (the first
    transaction its snapshot does not know), and every step of the round takes only the marks below it. The round
    walks the marks in the order of the task IDs, and new tasks get ever higher IDs: without the upper mark a round took
    the tasks created after each of its steps too and never ended while more than one step's worth kept coming, so the
    watermark never moved and the marks since it outgrew `READ_PENDING_MAX` (test
    `test_a_fold_round_ends_while_new_tasks_keep_coming`). Nothing is lost: a mark at or above the upper mark was
    written by a transaction at or above the round's `xmin`, which the snapshot of the round's first step did not see
    as ended, so it lies at or above the watermark the round ends with and the next round takes it. A stored upper mark
    is used only while the round goes on (`round_cursor`) and only when it is not below the round's `xmin` - a round
    the previous release's job started or ended does not know the column - else the step fixes a new one; either way
    the upper mark is never below the round's `xmin`, which is all the argument needs."""
    if job is None:
        job = _job(connection, now)
    xmin = job.round_xmin
    if xmin is None:
        xmin = int(cast(tuple[int], connection.execute(XMIN_SQL).fetchone())[0])
    upper = job.round_xmax
    if job.round_cursor is None or upper is None or upper < xmin:
        upper = int(cast(tuple[int], connection.execute(f"SELECT {XMAX_SQL}").fetchone())[0])
    after = "" if job.round_cursor is None else " WHERE p.id > %s"
    params: list[Any] = [job.watermark, upper, job.watermark, upper]
    params += [] if job.round_cursor is None else [job.round_cursor]
    tasks = [
        row[0]
        for row in connection.execute(
            f"SELECT p.id FROM ({_ROUND_MARKED_SQL}) p{after} ORDER BY p.id LIMIT %s",
            (*params, FOLD_BATCH),
        ).fetchall()
    ]
    if not tasks and job.round_cursor is None:
        # nothing marked since the watermark: the round would change nothing, so it is not written
        return NOTHING
    _apply(connection, tasks)
    if len(tasks) == FOLD_BATCH:
        connection.execute(
            "UPDATE hub.task_count_job SET round_xmin = %s, round_cursor = %s, round_xmax = %s, step_at = %s,"
            " attempts = 0, fold_run = fold_run + 1 WHERE id = 1",
            (xmin, tasks[-1], upper, now),
        )
        return MORE
    # the round ended: the next step is the backfill's turn (`step`)
    connection.execute(
        "UPDATE hub.task_count_job SET watermark = GREATEST(watermark, %s), round_xmin = NULL,"
        " round_cursor = NULL, round_xmax = NULL, rounds = rounds + 1, step_at = %s, attempts = 0,"
        " fold_run = GREATEST(fold_run, %s) WHERE id = 1",
        (xmin, now, FOLD_TURN),
    )
    return ROUND


@dataclass(frozen=True)
class Building:
    """A workgroup whose counts are being built, read under the lock of its row."""

    wg_id: UUID
    generation: int
    cursor_at: datetime | None
    cursor_id: UUID | None
    since_xmin: int | None
    catch_xmin: int | None = None
    catch_cursor: UUID | None = None
    zero_cursor: list[str] | None = None
    catch_rounds: int = 0
    catch_xmax: int | None = None


def build_step(connection: Connection, now: datetime) -> bool:
    """One step of the backfill of one `building` workgroup (module docstring) in the caller's transaction, which
    holds the job's lock. A new generation first sets the workgroup's kept rows to zero in steps of at most `ZERO_PAGE`
    rows (`_zero`); the step that ends it takes the backfill's `since_xmin`. Every later step counts at most
    `BUILD_STEP` tasks along `task_wg` (the newest first) after the cursor; the step that finds fewer begins the
    catch-up (`_catch_up`), which folds the tasks marked since `since_xmin` in steps of at most `FOLD_BATCH` and sets
    the workgroup `ready`. Whether a backfill step was made.

    The step takes the building workgroup with the fewest catch-up rounds that ended without it becoming ready
    (`catch_rounds`), then the lowest ID (Review 2 of #2239 at 609154f, finding 2): a workgroup whose writes outpace
    its catch-up gives the next one its turn after each of its rounds, so it holds no other workgroup up, and two such
    workgroups take turns round by round."""
    connection.execute(WRITER_SQL)
    found = connection.execute(
        "SELECT wg_id, generation, cursor_at, cursor_id, since_xmin, catch_xmin, catch_cursor, zero_cursor,"
        " catch_rounds, catch_xmax FROM hub.task_count_wg WHERE state = %s ORDER BY catch_rounds, wg_id LIMIT 1"
        " FOR UPDATE",
        (BUILDING,),
    ).fetchone()
    if found is None:
        return False
    wg = Building(*found)
    if wg.catch_xmin is not None:
        return _catch_up(connection, now, wg)
    since = wg.since_xmin
    if since is None:
        read = _zero(connection, wg)
        if read is None:
            return True
        since = int(cast(tuple[int], connection.execute(XMIN_SQL).fetchone())[0])
        connection.execute(
            "UPDATE hub.task_count_wg SET since_xmin = %s, zero_cursor = NULL, started_at = %s, built = 0"
            " WHERE wg_id = %s",
            (since, now, wg.wg_id),
        )
        if read:
            # the step set rows to zero: the counting starts with the next step, so no step does both
            return True
    after = "" if wg.cursor_at is None else " AND (t.created_at, t.id) < (%s, %s)"
    params: list[Any] = [wg.wg_id] + ([] if wg.cursor_at is None else [wg.cursor_at, wg.cursor_id])
    batch = connection.execute(
        f"SELECT t.id, t.created_at, {KEY_SQL} FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id"
        f" WHERE t.wg_id = %s{after} ORDER BY t.created_at DESC, t.id DESC LIMIT %s",
        (*params, BUILD_STEP),
    ).fetchall()
    counts = Counts()
    keys = []
    for row in batch:
        counted = Counted.of(row[2:11])
        counts.add(counted, 1)
        keys.append(_kept_row(row[0], wg.wg_id, wg.generation, counted))
    _write_counts(connection, {wg.wg_id: counts})
    _keep_keys(connection, keys)
    if len(batch) == BUILD_STEP:
        last = batch[-1]
        connection.execute(
            "UPDATE hub.task_count_wg SET cursor_at = %s, cursor_id = %s, built = built + %s WHERE wg_id = %s",
            (last[1], last[0], len(batch), wg.wg_id),
        )
        return True
    # every task is counted: the catch-up's first round takes what was marked since the backfill began, and the
    # cursor says to the previous release that nothing is left to count (`COUNTED`)
    xmin = int(cast(tuple[int], connection.execute(XMIN_SQL).fetchone())[0])
    connection.execute(
        "UPDATE hub.task_count_wg SET cursor_at = %s, cursor_id = %s, built = built + %s, catch_xmin = %s,"
        " catch_cursor = NULL WHERE wg_id = %s",
        (*COUNTED, len(batch), xmin, wg.wg_id),
    )
    return True


COUNTED = (datetime(1970, 1, 1, tzinfo=UTC), UUID(int=0))
"""The cursor of a backfill whose tasks are all counted, kept through its catch-up (Review 2 of #2239 at 609154f,
finding 1). The previous release's job knows no catch-up: when it takes a workgroup over at any commit of the
catch-up, it reads a backfill with nothing left to count after this cursor - no task is older -, folds every task of
the workgroup marked since `since_xmin` (each folded against the key it was counted under, so a task the catch-up
folded already changes nothing) and sets it `ready`; it never counts the workgroup's tasks a second time. A NULL
cursor would be the start of the task list to it."""


_ZERO_TABLES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "task_count",
        (("state", "text"), ("status", "text"), ("urgency", "text"), ("category", "text"), ("reason", "text")),
    ),
    ("task_count_closed", (("slot", "timestamptz"), ("state", "text"), ("status", "text"), ("urgency", "text"))),
    (
        "task_count_by",
        (
            ("dim", "text"),
            ("value", "text"),
            ("state", "text"),
            ("status", "text"),
            ("urgency", "text"),
            ("category", "text"),
            ("reason", "text"),
        ),
    ),
    (
        "task_count_by_closed",
        (
            ("dim", "text"),
            ("value", "text"),
            ("slot", "timestamptz"),
            ("state", "text"),
            ("status", "text"),
            ("urgency", "text"),
        ),
    ),
)
"""The tables of the kept counts a new generation sets to zero, in this order, each with the columns of its primary
key after `wg_id` and their types: `_zero` reads them along that key."""


def _zero_sql(table: str, columns: Sequence[tuple[str, str]], *, after: bool) -> str:
    """One page of `_zero`: at most a number of rows of one workgroup in `table` after a key, in the order of the
    primary key, those not zero set to zero; how many rows the page read and the last key read, as text."""
    names = ", ".join(name for name, _ in columns)
    cursor = f" AND ({names}) > (" + ", ".join(f"%s::{kind}" for _, kind in columns) + ")" if after else ""
    match = " AND ".join(f"c.{name} = p.{name}" for name, _ in columns)
    last = ", ".join(f"{name}::text" for name, _ in columns)
    backwards = ", ".join(f"{name} DESC" for name, _ in columns)
    return (
        f"WITH p AS (SELECT {names} FROM hub.{table} WHERE wg_id = %s{cursor} ORDER BY {names} LIMIT %s),"
        f" z AS (UPDATE hub.{table} c SET tasks = 0 FROM p WHERE c.wg_id = %s AND {match} AND c.tasks <> 0"
        f" RETURNING 1) SELECT (SELECT count(*) FROM p), (SELECT ARRAY[{last}] FROM p ORDER BY {backwards} LIMIT 1),"
        " (SELECT count(*) FROM z)"
    )


def _zero(connection: Connection, wg: Building) -> int | None:
    """Set the kept rows of a new generation of `wg` to zero (Review 1 of #2239, C1): at most `ZERO_PAGE` rows in this
    step, along the primary keys of `_ZERO_TABLES` from the workgroup's `zero_cursor` (the table's place in
    `_ZERO_TABLES`, then the last key read, as text). None while rows are left, the cursor kept for the next step; else
    the rows this step read. A count of the workgroup is never read meanwhile: it is `building`, and the fold leaves its
    tasks to the backfill. No row is deleted (rule E-66)."""
    cursor = wg.zero_cursor or []
    table = int(cursor[0]) if cursor else 0
    last: list[str] | None = list(cursor[1:]) or None
    room = ZERO_PAGE
    read = 0
    while table < len(_ZERO_TABLES) and room > 0:
        name, columns = _ZERO_TABLES[table]
        statement = _zero_sql(name, columns, after=last is not None)
        found = connection.execute(statement, (wg.wg_id, *(last or ()), room, wg.wg_id)).fetchone()
        count, final = int(cast(tuple[Any, ...], found)[0]), cast(tuple[Any, ...], found)[1]
        read += count
        if count < room:
            table, last = table + 1, None
        else:
            last = list(final)
        room -= count
    if table >= len(_ZERO_TABLES):
        return read
    connection.execute(
        "UPDATE hub.task_count_wg SET zero_cursor = %s WHERE wg_id = %s", ([str(table), *(last or ())], wg.wg_id)
    )
    return None


_WG_MARKED_SQL = (
    "SELECT p.id FROM (SELECT t.id FROM hub.task t WHERE t.wg_id = %s AND t.count_xid >= %s"
    " AND t.count_xid < %s UNION SELECT a.task_id FROM hub.task_attention a WHERE a.wg_id = %s"
    " AND a.count_xid >= %s AND a.count_xid < %s) p{after} ORDER BY p.id LIMIT %s"
)
"""The tasks of one workgroup marked at or above a transaction and below another, after a cursor, in the order of
their IDs."""


def _catch_up(connection: Connection, now: datetime, wg: Building) -> bool:
    """One step of the catch-up of a backfill (Review 2 of #2239, finding 2): at most `FOLD_BATCH` tasks of the
    workgroup marked since `since_xmin` after the round's cursor, folded against the keys of its generation. The rounds
    work as the fold's (`fold_step`): a round takes the oldest running transaction before its first step
    (`catch_xmin`), and a task marked by a transaction the round did not see carries a mark at or above it, so the next
    round takes the marks since then. The workgroup becomes `ready` with a step that found every mark of its round at
    once - the marks since `since_xmin` that this snapshot sees, as the backfill's last step folded them before: a task
    marked by a transaction this snapshot does not see carries a mark at or above the snapshot's oldest running
    transaction, which the watermark has not passed (a round of the fold ends before a backfill step runs), so the fold
    takes it once the workgroup is `ready`.

    The catch-up ends once the tasks the workgroup's writes mark during one round fit one step (`FOLD_BATCH`). Writes
    that mark more for every round keep it `building` - its counters take the present read within `PRESENT_MAX` tasks
    meanwhile and answer `counting` above - and it ends with the first round after they ease (Review 2 of #2239 at
    609154f, finding 2). Making it `ready` earlier and leaving the rest to the fold would be wrong: the fold's watermark
    has passed marks of the workgroup the fold skipped while it was `building`. Each such round is counted
    (`catch_rounds`, in the state route, logged `tasks.counts catch_up`) and gives the other building workgroups their
    turn first.

    A round is a finite set (Review 2 of #2239 at b4948d6, finding 2): its first step fixes its upper mark, the first
    transaction its snapshot does not know (`catch_xmax`), and every step of the round takes only the marks below it.
    New tasks get ever higher IDs, so without it a round would take the tasks created after each of its steps too and
    never end while more than one step's worth keeps coming - no round counted, no turn for the other building
    workgroups. A task marked at or above the upper mark during the round carries a mark at or above `catch_xmin`, so
    the next round takes it: no mark is lost."""
    after = "" if wg.catch_cursor is None else " WHERE p.id > %s"
    since = cast(int, wg.since_xmin)
    if wg.catch_xmax is None:
        upper = int(cast(tuple[int], connection.execute(f"SELECT {XMAX_SQL}").fetchone())[0])
    else:
        upper = wg.catch_xmax
    params: list[Any] = [wg.wg_id, since, upper, wg.wg_id, since, upper]
    params += [] if wg.catch_cursor is None else [wg.catch_cursor]
    statement = _WG_MARKED_SQL.replace("{after}", after)
    found = [row[0] for row in connection.execute(statement, (*params, FOLD_BATCH + 1)).fetchall()]
    tasks = found[:FOLD_BATCH]
    _apply(connection, tasks, building=wg.wg_id)
    if len(found) > FOLD_BATCH:
        connection.execute(
            "UPDATE hub.task_count_wg SET catch_cursor = %s, catch_xmax = %s WHERE wg_id = %s",
            (tasks[-1], upper, wg.wg_id),
        )
        return True
    if wg.catch_cursor is None:
        connection.execute(
            "UPDATE hub.task_count_wg SET state = %s, cursor_at = NULL, cursor_id = NULL, since_xmin = NULL,"
            " catch_xmin = NULL, catch_cursor = NULL, catch_xmax = NULL, by_generation = generation, ready_at = %s"
            " WHERE wg_id = %s",
            (READY, now, wg.wg_id),
        )
        LOG.info("tasks.counts ready generation=%d", wg.generation)
        return True
    # the round ended over several steps: the next one takes what was marked since it began, and the next building
    # workgroup with fewer such rounds goes first (`build_step`)
    xmin = int(cast(tuple[int], connection.execute(XMIN_SQL).fetchone())[0])
    connection.execute(
        "UPDATE hub.task_count_wg SET since_xmin = %s, catch_xmin = %s, catch_cursor = NULL, catch_xmax = NULL,"
        " catch_rounds = catch_rounds + 1 WHERE wg_id = %s",
        (wg.catch_xmin, xmin, wg.wg_id),
    )
    LOG.info("tasks.counts catch_up generation=%d rounds=%d", wg.generation, wg.catch_rounds + 1)
    return True


def step(connection: Connection, now: datetime) -> str:
    """One step of the job, one transaction with one kind of work (Review 2 of #2239 at 609154f, finding 3): a fold
    step (`fold_step`), or a backfill step (`build_step`) - so a step stays within the bound of one of them.

    Which one (Review 2 of #2239 at 7204770, finding 1) follows from the job's row, not from the pass that runs it:
    `fold_run` counts the fold steps since the backfill's last turn, and a fold step that ended its round sets it to
    `FOLD_TURN`. At `FOLD_TURN` the step is the backfill's turn - a backfill step when a workgroup is building, else a
    fold step - and `fold_run` starts again at 0; below it the step folds, and counts when nothing is marked since the
    watermark. So while a workgroup is building, the step after a round of the fold ended and at least every
    `FOLD_TURN + 1`-th step is a backfill step, across the passes of `run`, a restart of the hub and any length of the
    fold's rounds: marks written between steps, or a watermark a long transaction holds back, never hold a backfill up.
    What the step did: `NOTHING`, `MORE`, `ROUND` or `BUILT`."""
    job = _job(connection, now)
    if job.fold_run >= FOLD_TURN:
        built = build_step(connection, now)
        connection.execute("UPDATE hub.task_count_job SET fold_run = 0 WHERE id = 1")
        did = BUILT if built else fold_step(connection, now, job)
    else:
        did = fold_step(connection, now, job)
        if did == NOTHING and build_step(connection, now):
            did = BUILT
            connection.execute("UPDATE hub.task_count_job SET fold_run = 0 WHERE id = 1 AND fold_run <> 0")
    # a step that did not fail: the failed steps in a row are 0 again
    connection.execute("UPDATE hub.task_count_job SET attempts = 0 WHERE id = 1 AND attempts <> 0")
    return did


def backoff(attempts: int) -> timedelta:
    """The pause before the next pass after `attempts` failed steps in a row."""
    return timedelta(seconds=BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1])


def _failed(connection: Connection, now: datetime, error: Exception) -> None:
    connection.execute(
        "UPDATE hub.task_count_job SET attempts = attempts + 1, failed_at = %s, error = %s WHERE id = 1",
        (now, type(error).__name__[:64]),
    )


def _negative(connection: Connection, now: datetime) -> None:
    """A step failed on a check of the kept tables (Review 1 of #2239, a note): a count lower than the tasks counted
    under it, which only a drift leaves, would fall below zero (`tasks >= 0`), so the same step would fail on every
    pass and the drift check, which runs after the steps, would never run. The counts start again under the job's lock
    (`restart`, logged `tasks.counts_negative`); until each workgroup is ready, requests take the present read within
    `PRESENT_MAX` tasks and answer `counting` above."""
    locked = connection.execute(JOB_LOCK_SQL).fetchone()
    if locked and locked[0]:
        restart(connection, now, reason="negative")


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
                did = step(connection, context.clock())
        except Exception as error:
            LOG.error("tasks.counts: a step failed with %s", type(error).__name__)
            with transaction(context.pool) as connection:
                _failed(connection, context.clock(), error)
                if isinstance(error, psycopg.errors.CheckViolation):
                    _negative(connection, context.clock())
            return made
        made += 1
        if did == NOTHING:
            break
        time.sleep(PAUSE_SECONDS)
    check(context)
    return made


# --- the drift check ---


def full_counts(connection: Connection, wg: UUID) -> Kept:
    """The counts of every task of `wg`, in the form of `read_kept` with every quarter hour: read as the backfill reads
    them, `BUILD_BATCH` tasks per statement along `task_wg` (one statement over 100,000 tasks took 127 to 186 ms on a
    work VM of one core, inventory M-PR2196). The caller's `REPEATABLE READ` transaction makes them one snapshot."""
    counts = Counts()
    cursor: tuple[datetime, UUID] | None = None
    while True:
        after = "" if cursor is None else " AND (t.created_at, t.id) < (%s, %s)"
        batch = connection.execute(
            f"SELECT t.id, t.created_at, {KEY_SQL} FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id"
            f" WHERE t.wg_id = %s{after} ORDER BY t.created_at DESC, t.id DESC LIMIT %s",
            (wg, BUILD_BATCH) if cursor is None else (wg, cursor[0], cursor[1], BUILD_BATCH),
        ).fetchall()
        for row in batch:
            counts.add(Counted.of(row[2:11]), 1)
        if len(batch) < BUILD_BATCH:
            return Kept(counts.main, counts.closed, by=counts.by, by_closed=counts.by_closed)
        cursor = (batch[-1][1], batch[-1][0])


def _nonzero(counter: Counter[Any]) -> dict[Any, int]:
    return {key: value for key, value in counter.items() if value}


def differences(kept: Kept, full: Kept) -> int:
    """How many keys and quarter hours differ between two counts, of every dimension."""
    keys = 0
    for mine, theirs in (
        (kept.main, full.main),
        (kept.closed, full.closed),
        (kept.by, full.by),
        (kept.by_closed, full.by_closed),
    ):
        a, b = _nonzero(mine), _nonzero(theirs)
        keys += sum(1 for key in set(a) | set(b) if a.get(key, 0) != b.get(key, 0))
    return keys


_BY_PAGES = (
    (
        "SELECT dim, value, state, status, urgency, category, reason, tasks FROM hub.task_count_by WHERE wg_id = %s"
        "{after} ORDER BY dim, value, state, status, urgency, category, reason LIMIT %s",
        "(dim, value, state, status, urgency, category, reason)",
        7,
    ),
    (
        "SELECT dim, value, slot, state, status, urgency, tasks FROM hub.task_count_by_closed WHERE wg_id = %s"
        "{after} ORDER BY dim, value, slot, state, status, urgency LIMIT %s",
        "(dim, value, slot, state, status, urgency)",
        6,
    ),
)
"""The pages of the drift check over the counts per dimension, in the order of their primary keys."""


def _kept_by(connection: Connection, wg: UUID) -> list[Counter[Any]]:
    """The kept counts per dimension of `wg` as stored, read in pages of `CHECK_PAGE` rows: one statement over every
    row of a large workgroup would hold the check's snapshot as long as it reads them all."""
    found: list[Counter[Any]] = []
    for template, columns, width in _BY_PAGES:
        counter: Counter[Any] = Counter()
        last: tuple[Any, ...] | None = None
        while True:
            after = "" if last is None else f" AND {columns} > ({', '.join('%s' for _ in range(width))})"
            page = connection.execute(template.replace("{after}", after), (wg, *(last or ()), CHECK_PAGE)).fetchall()
            for row in page:
                counter[tuple(row[:width])] += int(row[width])
            if len(page) < CHECK_PAGE:
                break
            last = tuple(page[-1][:width])
        found.append(counter)
    return found


def check_one(connection: Connection, wg: UUID) -> int | None:
    """Compare the kept counts of `wg`, of every dimension, with a full count in the caller's `REPEATABLE READ`
    transaction (one snapshot): how many keys differ, None when the workgroup is not `ready` or too many tasks are
    marked to compare now. The counts per dimension are corrected by the same marked tasks as the counts per key."""
    kept = read_kept(connection, [wg], SLOT_ORIGIN, slots=True)
    if kept is None:
        return None
    by, by_closed = _kept_by(connection, wg)
    corrected = Counts(by=by, by_closed=by_closed)
    for old, new in kept.pending:
        corrected.change(old, new)
    kept = dataclasses.replace(kept, by=corrected.by, by_closed=corrected.by_closed)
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
        connection.execute(WRITER_SQL)
        if differing:
            LOG.warning("tasks.counts_drift keys=%d generation=%d", differing, generation)
            connection.execute(
                f"UPDATE hub.task_count_wg SET checked_at = %s, drifts = drifts + 1, drift_at = %s, {_NEW_GENERATION}"
                " WHERE wg_id = %s AND generation = %s AND state = %s",
                (now, now, BUILDING, now, wg, generation, READY),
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
    started and became ready, its last check, how often a check found a difference, and the rounds of the catch-up of
    this generation that ended without it becoming ready (`catch_rounds`, `_catch_up`). A round ends without `ready`
    when it found more marks than one step takes, so a number that keeps rising while it is `building` has one of two
    causes (Review 2 of #2239 at b4948d6, finding 4): its writes mark more tasks per round than one step takes, or a
    long transaction holds the oldest snapshot back, so every round takes the marks since then again, also after the
    writes stopped; it ends with the first round after the writes ease and the transaction ended. `marked`: the tasks of
    `wgs` marked since the watermark, at most `READ_PENDING_MAX + 1` counted (a request with more takes the present
    read within `PRESENT_MAX` tasks and answers `counting` above).

    The job's part names its health only - its failed steps in a row, the time and the class of the last failure, a
    fact of the hub's code that names no tenant -, never a figure every tenant's writes move (a count of rounds, the
    time of the last change, the marks of other workgroups): the route needs only `org:member` (Review 2 of #2196)."""
    wanted = sorted(set(wgs))[:WORKGROUPS_MAX]
    # the marks of `wanted` alone, each table's cut before they are de-duplicated (`MARKED_IN_SQL`)
    marks = MARKED_IN_SQL.format(wgs="%s", w="j.watermark", n="%s")
    job = connection.execute(
        f"SELECT attempts, failed_at, error, (SELECT count(*) FROM (SELECT p.id FROM ({marks}) p LIMIT %s) m)"
        " FROM hub.task_count_job j WHERE j.id = 1",
        (wanted, READ_PENDING_MAX + 1, wanted, READ_PENDING_MAX + 1, READ_PENDING_MAX + 1),
    ).fetchone()
    # before the job's first pass it has no row: nothing failed, nothing marked since
    attempts, failed_at, error, marked = job or (0, None, None, 0)
    found = {
        row[0]: row
        for row in connection.execute(
            "SELECT wg_id, state, generation, built, started_at, ready_at, checked_at, drifts, drift_at, catch_rounds"
            " FROM hub.task_count_wg WHERE wg_id = ANY(%s)",
            (wanted,),
        ).fetchall()
    }
    # a workgroup the job has not entered yet (made since its last pass) is building: its counters read every task
    # within `PRESENT_MAX` and answer `counting` above
    rows = [found.get(wg, (wg, BUILDING, 1, 0, None, None, None, 0, None, 0)) for wg in wanted]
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
                "catch_rounds": int(row[9]),
            }
            for row in rows
        ],
    }


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)
