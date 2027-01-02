"""Rewriting `hub.event` beside the running hub: `agent-hub storage-swap` (ADR-111 section 1).

`VACUUM FULL` (`agent_hub.storage.reclaim`) holds an `ACCESS EXCLUSIVE` lock for the whole copy, about a minute per GB.
This command writes the same fresh copy while the hub reads and appends, and locks the table only to exchange the two.
It fits `hub.event` because its rows are never updated: a row is appended, and a retention may delete it.

**What is left out** (`_rule`): what the retention `hub.prune_events_onward` removes up to one place in the order the
events were stored, and only where the database has that retention with its place `hub.event_expiry_cursor`; else
nothing. The place (`PLACE`) is chosen once, before the first row is copied: the last event that is old enough, in front
of the first one the audit job has not counted (`hub.event_audit_cover`). The rules are those in the database
(`hub.event_expired`, `hub.operation_event_expired`); this command has none of its own. The exchange books these rows in
`hub.event_pruned`, so the restore proves that no other row is missing, and moves the retention's place to this one:
what the hub says is no longer stored is gone in the same moment. The hub says it with `hub.contents_removed`, a row per
operation, task and session. The notes of the rows left out are far too many to write under the lock, so they go into a
new table of that name while the copy is written (`LOST`), together with those the retention wrote itself (`_tell`), and
the two tables are exchanged along with `hub.event`. An attempt is given up when the retention moved its place after
its notes were taken over. The time of an operation's note is that of the copy, at most the length of the run too early.

**The copy** (`copy`), each step in transactions of its own:

1. Schema `event_swap_new` with a table `event` of the same columns and checks, and a change log. An `AFTER` trigger on
   `hub.event` writes the key of every row appended or deleted from now on into the log. Creating it waits for the
   writers that run (`SHARE ROW EXCLUSIVE`), so every row missing in the log was there before the copy began. Two more
   tables hold the keys of the rows left out (`left_out`) and their sums per scope (`left_sum`).
2. The rows, by ranges of the table's pages: a row never moves, and one appended into an earlier page is in the log.
3. The indexes, the constraints that own one, the rights and the storage parameters, read from the catalog.
4. The log: each key it names is removed from the copy and from the rows left out and taken again from `hub.event`,
   whatever happened to it. A row the retention deleted meanwhile is booked by the retention and by nobody else.
5. `VACUUM (ANALYZE)` of the copy, so index-only scans and the planner work from the first read on.
6. The check: every row of the copy equals its row of `hub.event` in every column, and every row of `hub.event` is in
   the copy or was left out by the rule; a key that stands in the log is left to the log. The sums agree with the keys.
   A row whose operation expired since it was copied goes back into the log, which leaves it out.

**The swap** (`_exchange`), one transaction of the first connection:

1. `SHARE UPDATE EXCLUSIVE` on `hub.event`, without waiting (`_keep_vacuum_off`): a vacuum holds the same lock, and no
   request of the hub is in its way. Under it the copy catches up (`_follow`), so no vacuum can begin any more.
2. `ACCESS EXCLUSIVE`: every request for the table waits from here on. It is taken in a quiet moment (`_quiet`), in
   which nobody uses the table and the copy lacks nothing, and without waiting for it: so nobody stands in a queue, and
   nothing is left to do under it. A hub that appends without a pause would else put a key into the log again and
   again while the lock is asked for, and every reader behind it would hold a snapshot too old (step 4). Only when no
   such moment comes within `QUIET_SECONDS` the lock is awaited. It is never reached over a weaker lock that stops the
   appends. A transaction that had read the table and then appends would wait for that weaker lock, this command for
   the transaction, and PostgreSQL would end the append (`deadlock detected`). So it goes first.
3. The rest of the log, a few keys, is read here and written by the second connection (`_apply`), which commits.
4. A `REPEATABLE READ` transaction keeps its snapshot, also while it waits for this lock, and would miss rows written
   into the copy after it. So no session may hold a snapshot older than the last of them (`OLDER_SNAPSHOTS`); they are
   awaited for at most `SNAPSHOT_WAIT_SECONDS`, else the attempt is given up. Only the waiting appends are left out:
   they run `READ COMMITTED` and get a new snapshot once they have their lock. With nothing in the log, the usual
   case, the last row was written before the lock was asked for, and a request that began since is no older.
5. The triggers are created on the copy, the catalog descriptions of both tables are compared (`describe`), the sums of
   the rows left out are added to `hub.event_pruned`, and the retention's place is moved.
6. `hub.event` moves to the schema `event_swap_old`, the copy to `hub`. Both are entries of the catalog, no row is
   touched, and the names of table, indexes, constraints and triggers stay. The log goes afterwards.

No request waits longer than one attempt, and an attempt takes at most `ATTEMPT_LOCK_TIMEOUTS` times the lock timeout
from asking for the lock to the end: every statement gets only what is left of that time (`Bounded`), and a commit made
under the lock does not wait for the disk (`synchronous_commit`). Its record reaches the disk in front of every later
one, so a crash cannot keep an append and lose the exchange before it. An attempt that is given up leaves both tables as
they were; the next one follows after a pause. The trigger of the log is created and removed under the same bound
(`_locked`).

**One run at a time:** a run, `--abort` and `--drop-old` hold an advisory lock of the database (`_alone`).

**A vacuum** of the table keeps its lock for as long as it works, perhaps for hours. It is never ended: every lock this
command waits for it gives up before PostgreSQL's `deadlock_timeout`, after which the server would end an automatic one.
The copy and its log stay, and the command looks again every `VACUUM_RETRY_SECONDS`, for `vacuum_wait_seconds`. Once a
minute it names the worker (step `vacuum`) and brings the copy up to date.

**The old table stays** in `event_swap_old` with every row until `drop_old` (`--drop-old`), which frees its space.
`drop_old` first compares the two tables (`compare_old`, alone with `--check-old`) and refuses when they disagree: every
row of the old table is in the new one or is one the retention's rules name, and per scope the rows of the new table and
those booked in `hub.event_pruned` are every position from 1 to the newest, `hub.scope_head`, as the restore counts.
`abort` (`--abort`) removes what an interrupted copy left: the trigger, the log and the copy, never `hub.event` and
never the old table. A run that fails does the same itself (`_clean`); what it could not remove, because the table
stayed locked or the connections are gone, it names with the way out (step `left` and the message).

Anything of the table this module does not carry over (`UNSUPPORTED`) refuses the run before it writes.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any, TextIO

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

Connection = psycopg.Connection[Any]

LIVE, NEW, OLD = "hub", "event_swap_new", "event_swap_old"
"""The schema of the live table, of the copy and of the table that was exchanged."""
CAPTURE = "event_swap_capture"
"""The trigger on `hub.event` that fills the log."""
PAGES = 256
"""Pages of the table per transaction of the copy and of the check (2 MiB without the values stored out of line). Each
is followed by a pause (`Swap.rest`), so the disk never gets much at once."""
KEYS = 1000
"""Keys of the log applied in one transaction."""
FEW = 20
"""With so few keys in a pass the copy has caught up with the appends."""
LAST_PASSES = 100
"""After that, so many more passes at most until one finds the log empty: then the exchange has nothing to apply."""
MOST_PASSES = 10_000
QUIET_SECONDS = 5.0
"""How long an attempt looks for a quiet moment before it waits for the lock like everybody."""
SNAPSHOT_WAIT_SECONDS = 0.1
APPLY_SECONDS = 0.1
"""How long the rest of the log may take while the appends wait, before the attempt is given up."""
RESERVE_BYTES = 10 * 1024**3
"""What must stay free beside the largest possible copy."""
ALONE = "agent-hub storage-swap"
"""The name of the advisory lock of a run."""
DEFAULT_LOCK_TIMEOUT_MS = 150
"""How long one lock is awaited that a request of the hub may have to wait behind."""
ATTEMPT_LOCK_TIMEOUTS = 2
"""An attempt takes at most this many times the lock timeout, its work included, by default 300 ms: so a request that
waits for it stays below the 500 ms an endpoint may take (ADR-1191)."""
VACUUM_MODE = "SHARE UPDATE EXCLUSIVE"
"""The lock a vacuum takes."""
VACUUM_RETRY_SECONDS = 0.25
"""So soon a waiting run looks again: a longer pause would leave the next vacuum the time to begin first."""
DEFAULT_VACUUM_WAIT_SECONDS = 6 * 3600
"""How long a finished copy waits for a vacuum of the table. One of some tens of GB can take hours."""
TELL_SECONDS = 60
"""How often a waiting run says so."""
DEFAULT_ATTEMPTS = 60
DEFAULT_PAUSE_MS = 20
RETRY_SECONDS = 1.0
DEFAULT_MEGABYTES_PER_SECOND = 16
"""What the server may write into its log per second for a piece of work, its pause included; 0: no limit, and no
pause but `pause_ms`."""
SLOW_COMMIT_SECONDS = 0.05
"""A commit that takes longer shows a disk that does not keep up."""
SLOW_PAUSE_SECONDS = 0.5
SLOW_LOOKS = 60
"""How long and how often the run pauses for it after one piece of work."""

UNSUPPORTED = """
SELECT 'foreign key' FROM pg_constraint WHERE contype = 'f'
  AND (conrelid = %(t)s::regclass OR confrelid = %(t)s::regclass)
UNION SELECT 'view' FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid WHERE d.classid = 'pg_rewrite'::regclass
  AND d.refobjid = %(t)s::regclass
UNION SELECT 'policy' FROM pg_policy WHERE polrelid = %(t)s::regclass
UNION SELECT 'publication' FROM pg_publication_rel WHERE prrelid = %(t)s::regclass
UNION SELECT 'inheritance' FROM pg_inherits WHERE inhrelid = %(t)s::regclass OR inhparent = %(t)s::regclass
UNION SELECT 'statistics object' FROM pg_statistic_ext WHERE stxrelid = %(t)s::regclass
UNION SELECT 'comment' FROM pg_description WHERE classoid = 'pg_class'::regclass AND objoid = %(t)s::regclass
UNION SELECT 'invalid index' FROM pg_index WHERE indrelid = %(t)s::regclass AND NOT indisvalid
UNION SELECT 'table option' FROM pg_class WHERE oid = %(t)s::regclass AND (relkind <> 'r' OR relpersistence <> 'p'
  OR relreplident <> 'd' OR relrowsecurity OR reltablespace <> 0)
UNION SELECT 'column option' FROM pg_attribute WHERE attrelid = %(t)s::regclass AND attnum > 0 AND NOT attisdropped
  AND (attidentity <> '' OR attgenerated <> '' OR attacl IS NOT NULL OR COALESCE(attstattarget, -1) <> -1
    OR EXISTS (SELECT 1 FROM unnest(attoptions) o WHERE starts_with(o, 'n_distinct')))
"""
"""What a column option is: those a person can set. Some servers stamp every column with one of their own."""

DESCRIBE = """
SELECT concat_ws(' ', 'column', row_number() OVER (ORDER BY attnum), attname, format_type(atttypid, atttypmod),
    attnotnull, attstorage, attcompression, pg_get_expr(d.adbin, d.adrelid))
  FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
  WHERE attrelid = %(t)s::text::regclass AND attnum > 0 AND NOT attisdropped
UNION ALL SELECT 'constraint ' || conname || ' ' || pg_get_constraintdef(oid) FROM pg_constraint
  WHERE conrelid = %(t)s::text::regclass
UNION ALL SELECT 'index ' || replace(pg_get_indexdef(indexrelid), ' ON ' || %(t)s::text || ' ', ' ON ')
  FROM pg_index WHERE indrelid = %(t)s::text::regclass
UNION ALL SELECT 'trigger ' || tgenabled::text || ' '
    || replace(pg_get_triggerdef(oid), ' ON ' || %(t)s::text || ' ', ' ON ')
  FROM pg_trigger WHERE tgrelid = %(t)s::text::regclass AND NOT tgisinternal AND tgname <> %(capture)s::text
UNION ALL SELECT 'right ' || grantee || ' ' || privilege_type || ' ' || is_grantable
  FROM pg_class c, aclexplode(c.relacl) WHERE c.oid = %(t)s::text::regclass
    AND grantee <> c.relowner
UNION ALL SELECT 'owner ' || relowner FROM pg_class WHERE oid = %(t)s::text::regclass
UNION ALL SELECT 'option ' || unnest(reloptions) FROM pg_class WHERE oid = %(t)s::text::regclass
UNION ALL SELECT 'toast option ' || unnest(t.reloptions) FROM pg_class c JOIN pg_class t ON t.oid = c.reltoastrelid
  WHERE c.oid = %(t)s::text::regclass
ORDER BY 1
"""
"""One line for everything the copy must have like the table."""

OLDER_SNAPSHOTS = """
SELECT count(*) FROM pg_stat_activity a WHERE a.datname = current_database() AND a.usesysid IS NOT NULL
  AND a.backend_xmin IS NOT NULL AND a.pid <> ALL (%(own)s::int[]) AND age(a.backend_xmin) >= age(%(xid)s::text::xid)
  AND NOT EXISTS (SELECT 1 FROM pg_locks l WHERE l.pid = a.pid AND NOT l.granted AND l.locktype = 'relation'
    AND l.relation = 'hub.event'::regclass AND l.mode = 'RowExclusiveLock')
"""
"""The snapshots at least as old as the last row of the copy, without those of the waiting appends. A session shows its
type only to its own role, so the workers of the server are told apart by having no user (`usesysid`)."""

QUIET = f"""
SELECT NOT EXISTS (SELECT 1 FROM {NEW}.log) AND NOT EXISTS (SELECT 1 FROM pg_locks l WHERE l.locktype = 'relation'
    AND l.relation = 'hub.event'::regclass AND l.granted AND l.pid <> ALL (%(own)s::int[]))
  AND ({OLDER_SNAPSHOTS}) = 0
"""
"""Whether the log is empty, nobody uses the table and no snapshot is as old as the copy's last row."""

COVERED = (
    """EXISTS (SELECT 1 FROM hub.event_audit_cover c WHERE c.scope_id = a.scope_id AND a.scope_seq <= c.covered_seq)"""
)
OPERATION_RULE = "hub.operation_event_expired(text, text, timestamptz)"
PLACED = "SELECT to_regclass('hub.event_expiry_cursor') IS NOT NULL AND to_regprocedure(%s) IS NOT NULL"
"""Whether the database has the retention that keeps a place."""

PLACE = """
WITH RECURSIVE scopes AS (
  (SELECT e.scope_id FROM hub.event e ORDER BY e.scope_id LIMIT 1)
  UNION ALL
  SELECT (SELECT e.scope_id FROM hub.event e WHERE e.scope_id > s.scope_id ORDER BY e.scope_id LIMIT 1)
    FROM scopes s WHERE s.scope_id IS NOT NULL
), uncounted AS MATERIALIZED (
  SELECT f.received_at, f.scope_id, f.scope_seq FROM scopes s
    LEFT JOIN hub.event_audit_cover c ON c.scope_id = s.scope_id
    CROSS JOIN LATERAL (SELECT e.received_at, e.scope_id, e.scope_seq FROM hub.event e
      WHERE e.scope_id = s.scope_id AND e.scope_seq > COALESCE(c.covered_seq, 0)
      ORDER BY e.received_at + interval '0', e.scope_seq LIMIT 1) f
   ORDER BY 1, 2, 3 LIMIT 1
)
SELECT e.received_at, e.scope_id, e.scope_seq FROM hub.event e
 WHERE e.received_at < now() - interval '14 days 1 hour' AND hub.event_expired('session.tool', e.received_at)
   AND e.received_at <= COALESCE((SELECT u.received_at FROM uncounted u), 'infinity')
   AND NOT EXISTS (SELECT 1 FROM uncounted u
     WHERE (u.received_at, u.scope_id, u.scope_seq) <= (e.received_at, e.scope_id, e.scope_seq))
 ORDER BY e.received_at DESC, e.scope_id DESC, e.scope_seq DESC LIMIT 1
"""
"""The last event `hub.prune_events_onward` would reach now: an hour after the 14 days, as it waits, in front of the
first event that is not counted. Each scope's first uncounted event is found by its key."""

CURSOR = "SELECT received_at, scope_id, scope_seq FROM hub.event_expiry_cursor WHERE id = 1"
REMOVED = "contents_removed"
"""The table of what the hub says is no longer stored, which the retention writes with each removal."""
MERGED = """
ON CONFLICT (id) DO UPDATE SET at = GREATEST(k.at, EXCLUDED.at),
  parts = ARRAY(SELECT DISTINCT both_of.part FROM unnest(k.parts || EXCLUDED.parts) AS both_of(part) ORDER BY 1)
WHERE k.at < EXCLUDED.at OR NOT EXCLUDED.parts <@ k.parts
"""
LOST = f"""
INSERT INTO {NEW}.{REMOVED} AS k (id, org_id, wg_id, parts, at)
SELECT l.id, (array_agg(l.org_id))[1], (array_agg(l.wg_id))[1], array_agg(DISTINCT l.part ORDER BY l.part), max(l.at)
  FROM (
    SELECT g.ref::uuid AS id, g.org_id, g.wg_id, substr(g.kind, length('operation.') + 1) AS part, now() AS at
      FROM {{source}} WHERE g.kind IN ('operation.params', 'operation.result')
    UNION ALL
    SELECT named.id, g.org_id, g.wg_id, 'tool', g.received_at
      FROM {{source}} CROSS JOIN LATERAL (VALUES (g.task_id), (g.session_id)) AS named(id)
     WHERE g.kind = 'session.tool' AND named.id IS NOT NULL
  ) l GROUP BY l.id ORDER BY l.id {MERGED}
"""
"""What the rows `g` of `source` are to the hub once they are gone, in the words of `hub.prune_events_onward`."""
TOLD = f"INSERT INTO {NEW}.{REMOVED} AS k SELECT * FROM hub.{REMOVED} ORDER BY id {MERGED}"

VACUUMS = """
SELECT COALESCE(string_agg(DISTINCT CASE WHEN a.usesysid IS NULL THEN 'autovacuum worker ' ELSE 'session ' END || l.pid,
    ', '), 'a session that has just ended')
  FROM pg_locks l LEFT JOIN pg_stat_activity a ON a.pid = l.pid
 WHERE l.locktype = 'relation' AND l.relation = to_regclass(%s) AND l.granted AND l.pid <> ALL (%s::int[])
   AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
   AND l.mode NOT IN ('AccessShareLock', 'RowShareLock', 'RowExclusiveLock')
"""
"""Who holds a lock like the one of a vacuum. A worker of the server has no user."""

REMAINS = f"""
SELECT array_remove(ARRAY[
  CASE WHEN to_regclass('{NEW}.event') IS NOT NULL THEN 'the copy {NEW}.event' END,
  CASE WHEN EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = '{CAPTURE}' AND tgrelid = 'hub.event'::regclass)
    THEN 'the trigger {CAPTURE} on hub.event' END,
  CASE WHEN to_regclass('{NEW}.log') IS NOT NULL THEN 'the log {NEW}.log' END], NULL)
"""

SCOPES = f"""
WITH new AS (SELECT scope_id, count(*) AS events, bit_xor(scope_seq) AS seqs, max(scope_seq) AS newest
    FROM hub.event GROUP BY scope_id),
  old AS (SELECT scope_id, count(*) AS events, max(scope_seq) AS newest FROM {OLD}.event GROUP BY scope_id)
SELECT count(*), COALESCE(sum(o.events), 0)::bigint, COALESCE(sum(n.events), 0)::bigint,
    count(*) FILTER (WHERE COALESCE(n.newest, 0) < o.newest),
    count(*) FILTER (WHERE h.seq IS NULL OR h.seq < GREATEST(n.newest, o.newest)
      OR h.seq <> COALESCE(n.events, 0) + COALESCE(p.events, 0)
      OR COALESCE(n.seqs, 0) # COALESCE(p.seq_xor, 0)
        <> CASE h.seq % 4 WHEN 0 THEN h.seq WHEN 1 THEN 1 WHEN 2 THEN h.seq + 1 ELSE 0 END)
  FROM old o FULL JOIN new n USING (scope_id) LEFT JOIN hub.scope_head h USING (scope_id)
    LEFT JOIN hub.event_pruned p USING (scope_id)
"""
"""The scopes, the events of both tables, the scopes whose newest event is gone, and those that do not add up: the XOR
of every number from 1 to the head must be that of the rows and of what is booked."""


class SwapError(Exception):
    """The run is refused or the copy is wrong; the message names why. `hub.event` is as it was."""


class Busy(Exception):
    """An attempt of the swap is given up: a lock or an older snapshot did not go in time."""


class Vacuum(Exception):
    """Somebody holds the table with the lock of a vacuum."""


@dataclass(frozen=True)
class Settings:
    """How gently the command works."""

    pages: int = PAGES
    keys: int = KEYS
    pause_ms: int = DEFAULT_PAUSE_MS
    lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS
    attempts: int = DEFAULT_ATTEMPTS
    vacuum_wait_seconds: int = DEFAULT_VACUUM_WAIT_SECONDS
    megabytes_per_second: int = DEFAULT_MEGABYTES_PER_SECOND


@dataclass
class Swap:
    """One run with its two owner connections, both in autocommit."""

    holder: Connection
    worker: Connection
    out: TextIO
    settings: Settings = field(default_factory=Settings)
    sleep: Callable[[float], None] = time.sleep
    last_xid: int = 0
    """The newest transaction that wrote rows into the copy."""
    place: tuple[Any, ...] | None = None
    """The last event the retention's place moves to; None when nothing is left out."""
    rule: sql.Composable = field(default_factory=lambda: sql.SQL("false"))
    """Whether the row `a` is left out."""
    tells: bool = False
    """Whether the database has the table `REMOVED` and the run exchanges it along."""
    told: tuple[Any, ...] | None = None
    """The retention's place when its table `REMOVED` was last taken over."""

    piece: tuple[float, int] | None = None
    """When the work since the last pause began, and the place of the server's log then."""

    def rest(self) -> None:
        """A pause after a piece of work, at least as long as the piece itself, and long enough that the server wrote no
        more than `megabytes_per_second` into its log for it. Then it waits until the disk keeps up (`_disk`)."""
        pause = self.settings.pause_ms / 1000
        if not self.settings.megabytes_per_second:
            self.sleep(pause)
            return
        if self.piece is not None:
            began, first = self.piece
            worked = time.monotonic() - began
            pause = max(pause, worked, (self._log() - first) / (self.settings.megabytes_per_second * 2**20) - worked)
        self.sleep(pause)
        self._disk()
        self.piece = time.monotonic(), self._log()

    def _log(self) -> int:
        return int(_one(self.worker, "SELECT (pg_current_wal_lsn() - '0/0')::bigint"))

    def _disk(self) -> None:
        """Write nothing more while a commit takes long: the appends of the hub wait for the same disk. It goes on after
        `SLOW_LOOKS`, so a disk that is always slow does not stop the run for good."""
        for _ in range(SLOW_LOOKS):
            began = time.monotonic()
            self.worker.execute("SELECT pg_logical_emit_message(true, 'storage-swap', '')")  # the smallest commit
            if time.monotonic() - began <= SLOW_COMMIT_SECONDS:
                return
            self.sleep(SLOW_PAUSE_SECONDS)

    def emit(self, step: str, **values: object) -> None:
        print(json.dumps({"step": step, **values}, separators=(",", ":")), file=self.out, flush=True)


class Bounded:
    """A connection in a transaction that the hub waits for: each statement, its wait for a lock and its work together,
    may take until `until` and no longer; afterwards none begins."""

    def __init__(self, run: Swap, connection: Connection, until: float) -> None:
        self.connection, self.until, self.lock_timeout_ms = connection, until, run.settings.lock_timeout_ms
        self.began = time.monotonic()
        connection.execute("SET LOCAL synchronous_commit = off")

    def limited(self) -> Connection:
        """The connection for one more statement."""
        rest = int((self.until - time.monotonic()) * 1000)
        if rest <= 0:
            raise Busy("the requests of the hub may wait no longer")
        self.connection.execute(
            "SELECT set_config('lock_timeout', %s, true), set_config('statement_timeout', %s, true)",
            (f"{min(self.lock_timeout_ms, rest)}ms", f"{rest}ms"),
        )
        return self.connection

    def execute(self, query: Any, params: Any = None) -> psycopg.Cursor[Any]:
        return self.limited().execute(query, params)


Executes = Connection | Bounded


def _until(run: Swap) -> float:
    """When an attempt that begins now has to be over."""
    return time.monotonic() + ATTEMPT_LOCK_TIMEOUTS * run.settings.lock_timeout_ms / 1000


def _table(schema: str) -> sql.Identifier:
    return sql.Identifier(schema, "event")


def _one(connection: Executes, query: str, params: Any = None) -> Any:
    row = connection.execute(query.encode(), params).fetchone()
    assert row is not None  # one row always
    return row[0]


def _exists(connection: Connection, schema: str) -> bool:
    return bool(_one(connection, "SELECT to_regnamespace(%s) IS NOT NULL", (schema,)))


def describe(connection: Executes, schema: str, table: str = "event") -> list[str]:
    """What the table of `schema` is made of (`DESCRIBE`), without the name of the schema."""
    rows = connection.execute(DESCRIBE.encode(), {"t": f"{schema}.{table}", "capture": CAPTURE}).fetchall()
    return [str(row[0]) for row in rows]


def _same(live: list[str], new: list[str], table: str = "event") -> None:
    if live != new:
        raise SwapError(f"the copy is not built like hub.{table}: {sorted(set(live) ^ set(new))}")


def _supported(run: Swap, table: str = "event") -> None:
    found = run.worker.execute(UNSUPPORTED.encode(), {"t": f"hub.{table}"}).fetchall()
    if found:
        names = ", ".join(sorted(row[0] for row in found))
        raise SwapError(f"hub.{table} has what this command does not carry over: {names}")


def _columns(connection: Connection) -> list[str]:
    rows = connection.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = 'hub.event'::regclass AND attnum > 0 AND NOT attisdropped"
        " ORDER BY attnum"
    ).fetchall()
    return [str(row[0]) for row in rows]


def _names(columns: list[str], alias: str | None = None) -> sql.Composed:
    return sql.SQL(", ").join(sql.Identifier(alias, name) if alias else sql.Identifier(name) for name in columns)


def _expired(connection: Connection) -> str:
    """Whether the retention may remove the row `a` now (module docstring). Once true it stays true: time only passes,
    an ended operation stays ended, and the audit job only counts further."""
    rule = "hub.event_expired(a.kind, a.received_at)"
    if _one(connection, "SELECT to_regprocedure(%s) IS NOT NULL", (OPERATION_RULE,)):
        rule = (
            "CASE WHEN a.kind IN ('operation.params', 'operation.result')"
            f" THEN hub.operation_event_expired(a.kind, a.ref, a.received_at) ELSE {rule} END"
        )
    return f"(({rule}) AND {COVERED})"


def _rule(run: Swap) -> None:
    """Choose the place and with it what is left out (module docstring). Both events of an operation go together, as in
    the retention: one of them up to the place takes the other along."""
    connection = run.worker
    if not _one(connection, PLACED, (OPERATION_RULE,)):
        return
    run.place = connection.execute(PLACE.encode()).fetchone()
    if run.place is None:
        return
    place = sql.SQL("({})").format(sql.SQL(", ").join(map(sql.Literal, run.place)))
    run.rule = sql.SQL(
        "({expired} AND ((a.received_at, a.scope_id, a.scope_seq) <= {place}"
        " OR (a.kind IN ('operation.params', 'operation.result') AND EXISTS (SELECT 1 FROM hub.operation o"
        " CROSS JOIN LATERAL unnest(ARRAY[o.params_event_id, o.result_event_id]) AS named(id)"
        " JOIN hub.event e ON e.id = named.id WHERE o.id ="
        " CASE WHEN a.ref ~ '^[0-9a-f]{{8}}(-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}$' THEN a.ref::uuid END"
        " AND (e.received_at, e.scope_id, e.scope_seq) <= {place}"
        " AND hub.operation_event_expired(e.kind, e.ref, e.received_at)))))"
    ).format(expired=sql.SQL(_expired(connection)), place=place)  # constants of this module alone
    if _one(connection, "SELECT to_regclass(%s) IS NOT NULL", (f"hub.{REMOVED}",)):
        _supported(run, REMOVED)
        with connection.transaction():
            connection.execute(f"CREATE TABLE {NEW}.{REMOVED} (LIKE hub.{REMOVED} INCLUDING ALL)".encode())
            connection.execute(f"REVOKE ALL ON {NEW}.{REMOVED} FROM PUBLIC".encode())
            _rights(connection, REMOVED)
            _same(describe(connection, LIVE, REMOVED), describe(connection, NEW, REMOVED), REMOVED)
        run.tells = True


def _tell(run: Swap) -> None:
    """Take over what the retention itself has written into `hub.contents_removed`, and remember its place: it writes
    there only when it moves that place."""
    if run.tells:
        with run.worker.transaction():
            run.told = run.worker.execute(CURSOR.encode()).fetchone()
            run.worker.execute(TOLD.encode())
            _wrote(run, run.worker)


def _take(run: Swap, columns: list[str], source: sql.SQL, values: tuple[Any, ...]) -> tuple[int, int]:
    """Read the rows of `hub.event` that `source` names once and put each into the copy or among the rows left out; the
    number of both."""
    row = run.worker.execute(
        sql.SQL(
            "WITH found AS MATERIALIZED (SELECT {names}, {expired} AS gone FROM hub.event a {source}),"
            " kept AS (INSERT INTO {new} ({plain}) SELECT {plain} FROM found WHERE NOT gone RETURNING 1),"
            " gone AS (INSERT INTO {left} (scope_id, scope_seq, size)"
            " SELECT scope_id, scope_seq, size FROM found WHERE gone RETURNING scope_id, scope_seq, size),"
            " summed AS (INSERT INTO {sums} AS s (scope_id, events, seq_xor, bytes)"
            " SELECT scope_id, count(*), bit_xor(scope_seq), sum(size) FROM gone GROUP BY scope_id"
            " ON CONFLICT (scope_id) DO UPDATE SET events = s.events + EXCLUDED.events,"
            " seq_xor = s.seq_xor # EXCLUDED.seq_xor, bytes = s.bytes + EXCLUDED.bytes){told}"
            " SELECT (SELECT count(*) FROM kept), (SELECT count(*) FROM gone)"
        ).format(
            told=sql.SQL(
                f", told AS ({LOST.format(source='(SELECT * FROM found WHERE gone) AS g')})" if run.tells else ""
            ),
            names=_names(columns, "a"),
            plain=_names(columns),
            expired=run.rule,
            source=source,
            new=_table(NEW),
            left=sql.Identifier(NEW, "left_out"),
            sums=sql.Identifier(NEW, "left_sum"),
        ),
        values,
    ).fetchone()
    assert row is not None  # one row always
    return int(row[0]), int(row[1])


def _retry(
    run: Swap,
    attempt: Callable[[], Any],
    schema: str = LIVE,
    patience: float | None = None,
    meanwhile: Callable[[], object] = lambda: None,
) -> tuple[Any, int]:
    """What `attempt` answers, and the number of attempts it took. Waiting for a vacuum is no attempt: it goes on for
    `patience` seconds, by default the run's, and `meanwhile` runs once a minute."""
    failed, waited = 0, 0.0
    if patience is None:
        patience = run.settings.vacuum_wait_seconds
    while True:
        try:
            return attempt(), failed + 1
        except Vacuum:
            own = [run.holder.info.backend_pid, run.worker.info.backend_pid]
            holder = _one(run.worker, VACUUMS, (f"{schema}.event", own))
            if waited >= patience:
                raise Busy(f"{holder} kept {schema}.event for {waited:.0f} s") from None
            if waited % TELL_SECONDS == 0:
                run.emit("vacuum", holder=holder, waited=int(waited))
                meanwhile()
            waited += VACUUM_RETRY_SECONDS
            run.sleep(VACUUM_RETRY_SECONDS)
        except (
            Busy,
            psycopg.errors.LockNotAvailable,
            psycopg.errors.DeadlockDetected,
            psycopg.errors.QueryCanceled,
        ) as error:
            failed += 1
            text = str(error).partition("\n")[0]
            run.emit("busy", attempt=failed, reason=type(error).__name__, text=text)
            if failed >= run.settings.attempts:
                raise Busy(f"{schema}.event stayed busy, at last: {text}") from None
            run.sleep(RETRY_SECONDS)


def _locked(run: Swap, statements: list[sql.Composed], schema: str = LIVE, mode: str = VACUUM_MODE) -> None:
    """The statements in one transaction of the worker that waits at most the lock timeout for each lock; on the live
    table within the bound of an attempt."""
    connection = run.worker
    with connection.transaction():
        _keep_vacuum_off(connection, schema, mode)
        _lock_timeout(connection, run.settings.lock_timeout_ms)
        within: Executes = Bounded(run, connection, _until(run)) if schema == LIVE else connection
        for statement in statements:
            within.execute(statement)


def _lock_timeout(connection: Connection, milliseconds: int) -> None:
    connection.execute("SELECT set_config('lock_timeout', %s, true)", (f"{milliseconds}ms",))


def _keep_vacuum_off(connection: Connection, schema: str = LIVE, mode: str = VACUUM_MODE) -> None:
    """Take the lock a vacuum needs until the transaction ends, or give up at once: a wait would make PostgreSQL end an
    automatic vacuum. No request of the hub waits for this lock."""
    try:
        connection.execute(
            sql.SQL("LOCK TABLE {} IN {} MODE NOWAIT").format(_table(schema), sql.SQL(mode))  # a constant
        )
    except psycopg.errors.LockNotAvailable:
        raise Vacuum from None


def _options(connection: Executes) -> list[tuple[str, str, str]]:
    """The storage parameters of `hub.event` and of its TOAST table: scope, name and value."""
    return connection.execute(
        "SELECT '' AS scope, option_name, option_value FROM pg_class c, pg_options_to_table(c.reloptions)"
        " WHERE c.oid = 'hub.event'::regclass UNION ALL SELECT 'toast', option_name, option_value FROM pg_class c"
        " JOIN pg_class t ON t.oid = c.reltoastrelid, pg_options_to_table(t.reloptions)"
        " WHERE c.oid = 'hub.event'::regclass ORDER BY 1, 2"
    ).fetchall()


def _pairs(options: list[tuple[str, str, str]]) -> sql.Composed:
    return sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(*filter(None, (scope, name))), sql.Literal(value))
        for scope, name, value in options
    )


def _prepare(run: Swap) -> None:
    """The working schema, the empty copy and the log; then the trigger that fills it: it alone makes appends wait."""
    options = [option for option in _options(run.worker) if option[1] != "autovacuum_enabled"]
    # an automatic vacuum of the copy would be in the way of the exchange; the table gets its own value back there
    off = [(scope, "autovacuum_enabled", "false") for scope in ("", "toast")]
    like = sql.SQL(
        "CREATE TABLE {} (LIKE hub.event INCLUDING DEFAULTS INCLUDING CONSTRAINTS INCLUDING STORAGE"
        " INCLUDING COMPRESSION) WITH ({})"
    ).format(_table(NEW), _pairs([*options, *off]))
    new = sql.Identifier(NEW)
    statements = [
        sql.SQL("CREATE SCHEMA {}").format(new),
        like,
        sql.SQL("REVOKE ALL ON {} FROM PUBLIC").format(_table(NEW)),
        sql.SQL(
            "CREATE TABLE {}.log (scope_id uuid NOT NULL, scope_seq bigint NOT NULL) WITH (autovacuum_enabled = false)"
        ).format(new),
        sql.SQL(
            "CREATE TABLE {}.left_out (scope_id uuid NOT NULL, scope_seq bigint NOT NULL, size bigint NOT NULL)"
            " WITH (autovacuum_enabled = false)"
        ).format(new),
        sql.SQL(
            "CREATE TABLE {}.left_sum (scope_id uuid PRIMARY KEY, events bigint NOT NULL, seq_xor bigint NOT NULL,"
            " bytes bigint NOT NULL) WITH (autovacuum_enabled = false)"
        ).format(new),
        # the writer appends the event, the log belongs to the owner: the function runs with the owner's rights
        sql.SQL(
            "CREATE FUNCTION {schema}.note() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER"
            " SET search_path = pg_catalog, pg_temp AS $$ BEGIN"
            " IF TG_OP = 'DELETE' THEN INSERT INTO {schema}.log VALUES (OLD.scope_id, OLD.scope_seq);"
            " ELSE INSERT INTO {schema}.log VALUES (NEW.scope_id, NEW.scope_seq); END IF; RETURN NULL; END $$"
        ).format(schema=new),
        sql.SQL("REVOKE ALL ON FUNCTION {}.note() FROM PUBLIC").format(new),
    ]
    with run.worker.transaction():
        for statement in statements:
            run.worker.execute(statement)
    trigger = [
        sql.SQL(
            "CREATE TRIGGER {} AFTER INSERT OR UPDATE OR DELETE ON hub.event FOR EACH ROW EXECUTE FUNCTION {}.note()"
        ).format(sql.Identifier(CAPTURE), new),
        sql.SQL("ALTER TABLE hub.event ENABLE ALWAYS TRIGGER {}").format(sql.Identifier(CAPTURE)),
    ]
    _retry(run, lambda: _locked(run, trigger))


def _ranges(run: Swap, schema: str) -> list[tuple[str, str]]:
    """The pages the table of `schema` has now, in ranges of `settings.pages`, as bounds of `ctid`."""
    size = _one(
        run.worker,
        "SELECT pg_relation_size(%s::regclass) / current_setting('block_size')::bigint",
        (f"{schema}.event",),
    )
    step = run.settings.pages
    return [(f"({low},0)", f"({low + step},0)") for low in range(0, int(size), step)]


def _rows(run: Swap, columns: list[str]) -> tuple[int, int]:
    """Copy every row that was there when the trigger was; the number of rows copied and of those left out."""
    source = sql.SQL("WHERE a.ctid >= %s::tid AND a.ctid < %s::tid")
    copied = left_out = 0
    for bounds in _ranges(run, LIVE):
        with run.worker.transaction():
            kept, gone = _take(run, columns, source, bounds)
            _wrote(run, run.worker)
        copied, left_out = copied + kept, left_out + gone
        run.rest()
    return copied, left_out


def _wrote(run: Swap, writer: Executes) -> None:
    run.last_xid = int(_one(writer, "SELECT pg_current_xact_id()::text"))


def _indexes(run: Swap) -> None:
    """The indexes and the constraints that own one, under the same names, and the rights of the table."""
    connection = run.worker
    left = sql.Identifier(NEW, "left_out")
    connection.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY (scope_id, scope_seq)").format(left))
    found = connection.execute(
        "SELECT pg_get_indexdef(i.indexrelid), r.relname, c.contype FROM pg_index i"
        " JOIN pg_class r ON r.oid = i.indexrelid LEFT JOIN pg_constraint c ON c.conindid = i.indexrelid"
        " AND c.conrelid = i.indrelid WHERE i.indrelid = 'hub.event'::regclass ORDER BY i.indisprimary DESC, r.relname"
    ).fetchall()
    for definition, name, owner in found:
        started = time.monotonic()
        with connection.transaction():
            connection.execute(definition.replace(" ON hub.event ", f" ON {NEW}.event ", 1).encode())
            if owner is not None:
                kind = sql.SQL("PRIMARY KEY") if owner == "p" else sql.SQL("UNIQUE")
                connection.execute(
                    sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {} USING INDEX {}").format(
                        _table(NEW), sql.Identifier(name), kind, sql.Identifier(name)
                    )
                )
        run.emit("index", name=name, seconds=round(time.monotonic() - started, 1))
        run.rest()
    _rights(connection, "event")


def _rights(connection: Connection, table: str) -> None:
    """Give the new table the rights others than the owner have on the one of `hub`."""
    rights = connection.execute(
        "SELECT a.privilege_type, r.rolname, a.is_grantable FROM pg_class c, aclexplode(c.relacl) a"
        " LEFT JOIN pg_roles r ON r.oid = a.grantee WHERE c.oid = %s::regclass AND a.grantee <> c.relowner",
        (f"hub.{table}",),
    ).fetchall()
    for privilege, role, grantable in rights:
        grantee = sql.SQL("PUBLIC") if role is None else sql.Identifier(role)
        suffix = sql.SQL(" WITH GRANT OPTION") if grantable else sql.SQL("")
        statement = sql.SQL("GRANT {} ON {} TO {}{}").format(
            sql.SQL(privilege),  # a key word of PostgreSQL's own catalog function
            sql.Identifier(NEW, table),
            grantee,
            suffix,
        )
        connection.execute(statement)


def _leave(run: Swap, writer: Executes, rows: list[tuple[Any, ...]]) -> None:
    """Note the rows (scope, position, size, then what `LOST` reads) as left out: in the keys, in the sums and, with
    `tells`, in the new table of what is no longer stored."""
    if run.tells:
        kinds = ("text", "text", "uuid", "uuid", "uuid", "uuid", "timestamptz")
        arrays = ", ".join(f"%s::{kind}[]" for kind in kinds)
        source = f"unnest({arrays}) AS g (kind, ref, org_id, wg_id, task_id, session_id, received_at)"
        values = [[row[place] for row in rows] for place in range(4, 11)]
        writer.execute(LOST.format(source=source).encode(), [*values, *values])
    writer.execute(
        sql.SQL(
            "WITH gone AS (INSERT INTO {left} (scope_id, scope_seq, size)"
            " SELECT * FROM unnest(%s::uuid[], %s::bigint[], %s::bigint[]) RETURNING scope_id, scope_seq, size)"
            " INSERT INTO {sums} AS s (scope_id, events, seq_xor, bytes)"
            " SELECT scope_id, count(*), bit_xor(scope_seq), sum(size) FROM gone GROUP BY scope_id"
            " ON CONFLICT (scope_id) DO UPDATE SET events = s.events + EXCLUDED.events,"
            " seq_xor = s.seq_xor # EXCLUDED.seq_xor, bytes = s.bytes + EXCLUDED.bytes"
        ).format(left=sql.Identifier(NEW, "left_out"), sums=sql.Identifier(NEW, "left_sum")),
        tuple([row[place] for row in rows] for place in range(3)),
    )


def _carry(reader: Executes, writer: Executes, columns: list[str], keys: tuple[list[Any], list[Any]]) -> None:
    """Write the rows of `hub.event` with these keys into the copy, in the server's own form and so unchanged."""
    whence = reader.limited() if isinstance(reader, Bounded) else reader
    query = sql.SQL(
        "COPY (SELECT {} FROM hub.event a JOIN unnest(%s::uuid[], %s::bigint[]) k (scope_id, scope_seq)"
        " ON a.scope_id = k.scope_id AND a.scope_seq = k.scope_seq) TO STDOUT (FORMAT binary)"
    ).format(_names(columns, "a"))
    with whence.cursor() as cursor, cursor.copy(query, keys) as source:
        found = b"".join(bytes(part) for part in source)
    where = writer.limited() if isinstance(writer, Bounded) else writer
    target = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT binary)").format(_table(NEW), _names(columns))
    with where.cursor() as cursor, cursor.copy(target) as sink:
        sink.write(found)


def _apply(run: Swap, columns: list[str], held: Bounded | None = None) -> int:
    """Take the next keys out of the log and make the copy agree with `hub.event` for them; the number of keys. `held`
    is the connection that has locked the table: then it alone can read it, and the worker writes within its bound."""
    with run.worker.transaction():
        writer: Executes = run.worker if held is None else Bounded(run, run.worker, held.until)
        reader: Executes = run.worker if held is None else held
        keys = writer.execute(
            sql.SQL(
                "DELETE FROM {log} WHERE ctid = ANY (ARRAY(SELECT ctid FROM {log} LIMIT %s))"
                " RETURNING scope_id, scope_seq"
            ).format(log=sql.Identifier(NEW, "log")),
            (run.settings.keys,),
        ).fetchall()
        if not keys:
            return 0
        unique = sorted(set(keys))
        values = ([key[0] for key in unique], [key[1] for key in unique])
        writer.execute(
            sql.SQL(
                "DELETE FROM {} e USING unnest(%s::uuid[], %s::bigint[]) k (scope_id, scope_seq)"
                " WHERE e.scope_id = k.scope_id AND e.scope_seq = k.scope_seq"
            ).format(_table(NEW)),
            values,
        )
        writer.execute(
            sql.SQL(
                "WITH back AS (DELETE FROM {} e USING unnest(%s::uuid[], %s::bigint[]) k (scope_id, scope_seq)"
                " WHERE e.scope_id = k.scope_id AND e.scope_seq = k.scope_seq"
                " RETURNING e.scope_id, e.scope_seq, e.size) UPDATE {} s"
                " SET events = s.events - b.events, seq_xor = s.seq_xor # b.seq_xor, bytes = s.bytes - b.bytes"
                " FROM (SELECT scope_id, count(*) AS events, bit_xor(scope_seq) AS seq_xor, sum(size) AS bytes"
                " FROM back GROUP BY scope_id) b WHERE s.scope_id = b.scope_id"
            ).format(sql.Identifier(NEW, "left_out"), sql.Identifier(NEW, "left_sum")),
            values,
        )
        found = reader.execute(
            sql.SQL(
                "SELECT a.scope_id, a.scope_seq, a.size, {}, a.kind, a.ref, a.org_id, a.wg_id, a.task_id, a.session_id,"
                " a.received_at FROM hub.event a"
                " JOIN unnest(%s::uuid[], %s::bigint[]) k (scope_id, scope_seq)"
                " ON a.scope_id = k.scope_id AND a.scope_seq = k.scope_seq"
            ).format(run.rule),
            values,
        ).fetchall()
        kept, gone = [row for row in found if not row[3]], [row for row in found if row[3]]
        if kept:  # one that is deleted before it is read now stands in the log again
            _carry(reader, writer, columns, ([row[0] for row in kept], [row[1] for row in kept]))
        if gone:
            _leave(run, writer, gone)
        _wrote(run, writer)
    return len(keys)


def _catch_up(run: Swap, columns: list[str]) -> int:
    """Apply the log until a pass finds it empty, or until the passes end; the number of keys. Appends that never pause
    leave a few keys each time: then the last passes end it."""
    applied = few = 0
    for _ in range(MOST_PASSES):
        taken = _apply(run, columns)
        applied += taken
        few += taken <= FEW
        if not taken or few > LAST_PASSES:
            break
    return applied


def _check(run: Swap, columns: list[str]) -> int:
    """Compare the two tables row by row (module docstring, step 6); the number of rows compared."""
    logged = sql.SQL(
        "NOT EXISTS (SELECT 1 FROM {} l WHERE l.scope_id = a.scope_id AND l.scope_seq = a.scope_seq)"
    ).format(sql.Identifier(NEW, "log"))
    query = sql.SQL(
        "SELECT count(*), count(*) FILTER (WHERE (b.scope_id IS NULL OR {differs}) AND {logged}) FROM {one} a"
        " LEFT JOIN {two} b ON b.scope_id = a.scope_id AND b.scope_seq = a.scope_seq"
        " WHERE a.ctid >= %s::tid AND a.ctid < %s::tid"
    )
    differs = sql.SQL("({}) IS DISTINCT FROM ({})").format(_names(columns, "a"), _names(columns, "b"))
    # a row missing in the copy must stand among those left out, and the rule must name it
    unexplained = sql.SQL(
        "NOT (EXISTS (SELECT 1 FROM {left} o WHERE o.scope_id = a.scope_id AND o.scope_seq = a.scope_seq)"
        " AND {expired}) AND {logged}"  # the log has no index, so it is asked last
    ).format(logged=logged, left=sql.Identifier(NEW, "left_out"), expired=run.rule)
    wrong = _one(
        run.worker,
        "SELECT count(*) FROM (SELECT scope_id, count(*), bit_xor(scope_seq), sum(size)::bigint"
        f" FROM {NEW}.left_out GROUP BY scope_id) k (scope_id, events, seq_xor, bytes)"
        f" FULL JOIN (SELECT * FROM {NEW}.left_sum WHERE events <> 0) s USING (scope_id)"
        " WHERE (k.events, k.seq_xor, k.bytes) IS DISTINCT FROM (s.events, s.seq_xor, s.bytes)",
    )
    if wrong:
        raise SwapError(f"the sums of the rows left out are wrong in {wrong} scopes")
    compared = 0
    for one, two, difference, excuse in ((NEW, LIVE, differs, logged), (LIVE, NEW, sql.SQL("false"), unexplained)):
        statement = query.format(differs=difference, logged=excuse, one=_table(one), two=_table(two))
        for bounds in _ranges(run, one):
            with run.worker.transaction():
                # the rows of a range by their key, never the other table as a whole
                run.worker.execute("SET LOCAL enable_hashjoin = off; SET LOCAL enable_mergejoin = off")
                row = run.worker.execute(statement, bounds).fetchone()
                if one == NEW and run.place is not None:
                    run.worker.execute(
                        sql.SQL(
                            "INSERT INTO {} SELECT a.scope_id, a.scope_seq FROM {} a"
                            " WHERE a.ctid >= %s::tid AND a.ctid < %s::tid AND {}"
                        ).format(sql.Identifier(NEW, "log"), _table(NEW), run.rule),
                        bounds,
                    )
            assert row is not None  # one row always
            if row[1]:
                raise SwapError(f"{row[1]} rows of the copy differ from hub.event")
            compared += row[0] if one == NEW else 0
            run.rest()
    return compared


def copy(run: Swap, free_bytes: int) -> list[str]:
    """Write the copy and check it; its columns. `free_bytes` of the database's volume."""
    for schema, way in ((NEW, "--abort"), (OLD, "--drop-old")):
        if _exists(run.worker, schema):
            raise SwapError(f"an earlier run left the schema {schema}: run storage-swap {way} first")
    _supported(run)
    size = int(_one(run.worker, "SELECT pg_total_relation_size('hub.event')"))
    run.emit("start", bytes=size, free=free_bytes)
    if free_bytes < size + RESERVE_BYTES:
        raise SwapError(f"the copy needs up to {size + RESERVE_BYTES} free bytes, the volume has {free_bytes}")
    columns = _columns(run.worker)
    _prepare(run)
    _rule(run)
    run.rest()
    started = time.monotonic()
    rows, left_out = _rows(run, columns)
    run.emit("rows", rows=rows, left_out=left_out, seconds=round(time.monotonic() - started, 1))
    _indexes(run)
    run.emit("log", keys=_catch_up(run, columns))
    for table in ("event", "left_out"):
        run.worker.execute(sql.SQL("VACUUM (ANALYZE, SKIP_DATABASE_STATS) {}").format(sql.Identifier(NEW, table)))
    started = time.monotonic()
    rows = _check(run, columns)
    run.emit("check", rows=rows, seconds=round(time.monotonic() - started, 1))
    return columns


def _last(run: Swap) -> dict[str, Any]:
    """What `OLDER_SNAPSHOTS` asks for: the sessions of the run and the transaction of the copy's last row."""
    return {"own": [run.holder.info.backend_pid, run.worker.info.backend_pid], "xid": run.last_xid % 2**32}


def _await_snapshots(run: Swap, held: Bounded) -> None:
    """Wait until no session can hold a snapshot from before the last row written into the copy (module docstring).
    A transaction keeps what it first read of the sessions, so each look begins by forgetting that."""
    deadline = time.monotonic() + SNAPSHOT_WAIT_SECONDS
    while True:
        held.execute("SELECT pg_stat_clear_snapshot()")
        if not _one(held, OLDER_SNAPSHOTS, _last(run)):
            return
        if time.monotonic() >= deadline:
            raise Busy("a session still reads from a snapshot older than the copy")
        time.sleep(0.01)


def _finish(connection: Executes) -> None:
    """Give the copy the triggers of the table and the value it has for automatic vacuums."""
    connection.execute(f"ALTER TABLE {NEW}.event RESET (autovacuum_enabled, toast.autovacuum_enabled)".encode())
    options = [option for option in _options(connection) if option[1] == "autovacuum_enabled"]
    if options:
        connection.execute(sql.SQL("ALTER TABLE {} SET ({})").format(_table(NEW), _pairs(options)))
    found = connection.execute(
        "SELECT pg_get_triggerdef(oid), tgname, tgenabled FROM pg_trigger WHERE tgrelid = 'hub.event'::regclass"
        " AND NOT tgisinternal AND tgname <> %s ORDER BY tgname",
        (CAPTURE,),
    ).fetchall()
    modes = {"A": "ENABLE ALWAYS", "R": "ENABLE REPLICA", "D": "DISABLE"}
    for definition, name, enabled in found:
        connection.execute(definition.replace(" ON hub.event ", f" ON {NEW}.event ", 1).encode())
        if enabled in modes:
            connection.execute(f'ALTER TABLE {NEW}.event {modes[enabled]} TRIGGER "{name}"'.encode())


def _book(connection: Executes) -> int:
    """Add the rows left out to `hub.event_pruned`, as the retention does for those it deletes; their number."""
    connection.execute(
        f"INSERT INTO hub.event_pruned AS p (scope_id, events, seq_xor, bytes, updated_at)"
        f" SELECT scope_id, events, seq_xor, bytes, now() FROM {NEW}.left_sum WHERE events > 0 ORDER BY scope_id"
        " ON CONFLICT (scope_id) DO UPDATE SET events = p.events + EXCLUDED.events,"
        " seq_xor = p.seq_xor # EXCLUDED.seq_xor, bytes = p.bytes + EXCLUDED.bytes,"
        " updated_at = EXCLUDED.updated_at".encode()
    )
    return int(_one(connection, f"SELECT COALESCE(sum(events), 0) FROM {NEW}.left_sum"))


def _follow(run: Swap, columns: list[str]) -> None:
    """Bring the copy up to date while the hub works. The keys taken out of the log stay as dead rows until a vacuum;
    without truncating, no append waits for it."""
    run.worker.execute(f"VACUUM (TRUNCATE false, SKIP_DATABASE_STATS) {NEW}.log".encode())
    _tell(run)
    _catch_up(run, columns)


PLACE_HELD = "SELECT 1 FROM hub.event_expiry_cursor WHERE id = 1 FOR UPDATE"


def _quiet(run: Swap, columns: list[str]) -> Bounded | None:
    """Take the lock in a moment in which it is had at once and nothing is left to apply under it (`QUIET`); None when
    there was none for `QUIET_SECONDS`. The hub works on meanwhile: a lock that comes a moment too late is given back
    at once, and nobody ever waits behind one that is only asked for."""
    deadline = time.monotonic() + QUIET_SECONDS
    while time.monotonic() < deadline:
        _apply(run, columns)
        # by the connection without an open transaction: each look sees the sessions anew
        if _one(run.worker, QUIET, _last(run)):
            with suppress(psycopg.errors.LockNotAvailable, Busy), run.holder.transaction():
                held = Bounded(run, run.holder, _until(run))
                held.execute("LOCK TABLE hub.event IN ACCESS EXCLUSIVE MODE NOWAIT")
                if run.place is not None:
                    held.execute(f"{PLACE_HELD} NOWAIT".encode())
                if run.tells:
                    held.execute(f"LOCK TABLE hub.{REMOVED} IN ACCESS EXCLUSIVE MODE NOWAIT".encode())
                if _one(held, f"SELECT EXISTS (SELECT 1 FROM {NEW}.log)"):
                    raise Busy("an event came before the lock")
                return held
        time.sleep(0.002)
    return None


def _exchange(run: Swap, columns: list[str]) -> tuple[float, int]:
    """One attempt of the swap (module docstring); how long a request may have waited for it, in seconds, and the number
    of rows left out."""
    holder = run.holder
    with holder.transaction():
        _keep_vacuum_off(holder)
        _follow(run, columns)
        held = _quiet(run, columns)
        if held is None:
            _lock_timeout(holder, run.settings.lock_timeout_ms)
            if run.place is not None:
                # before the table, in the order of the retention, which holds its place while it deletes
                holder.execute(PLACE_HELD.encode())
            held = Bounded(run, holder, _until(run))
            held.execute("LOCK TABLE hub.event IN ACCESS EXCLUSIVE MODE")
        locked = time.monotonic()
        while _apply(run, columns, held):
            if time.monotonic() - locked > APPLY_SECONDS:
                raise Busy("more events came than the lock may wait for")
        _await_snapshots(run, held)
        _finish(held)
        _same(describe(held, LIVE), describe(held, NEW))
        left_out = _book(held)
        statements: list[sql.Composed] = []
        if run.tells:
            if held.execute(CURSOR.encode()).fetchone() != run.told:
                raise Busy("the retention went on since its notes were taken over")
            removed = sql.Identifier(REMOVED)
            statements = [
                sql.SQL("ALTER TABLE hub.{} SET SCHEMA {}").format(removed, sql.Identifier(OLD)),
                sql.SQL("ALTER TABLE {}.{} SET SCHEMA hub").format(sql.Identifier(NEW), removed),
            ]
        if run.place is not None:
            held.execute(
                "UPDATE hub.event_expiry_cursor SET received_at = %(at)s, scope_id = %(scope)s, scope_seq = %(seq)s"
                " WHERE id = 1 AND (received_at, scope_id, scope_seq) < (%(at)s, %(scope)s, %(seq)s)",
                dict(zip(("at", "scope", "seq"), run.place, strict=True)),
            )
        for statement in (
            sql.SQL("DROP TRIGGER {} ON hub.event").format(sql.Identifier(CAPTURE)),
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(OLD)),
            sql.SQL("ALTER TABLE hub.event SET SCHEMA {}").format(sql.Identifier(OLD)),
            sql.SQL("ALTER TABLE {} SET SCHEMA hub").format(_table(NEW)),
            *statements,
        ):
            held.execute(statement)
    return time.monotonic() - held.began, left_out


def _alone(run: Swap) -> None:
    """Hold the advisory lock of a run until its connection ends."""
    if not _one(run.holder, "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (ALONE,)):
        raise SwapError("another storage-swap works on the table")


def _gentle(run: Swap) -> None:
    """Refuse a lock timeout that reaches the time after which PostgreSQL ends an automatic vacuum for who waits."""
    most = int(_one(run.worker, "SELECT setting::int FROM pg_settings WHERE name = 'deadlock_timeout'"))
    if run.settings.lock_timeout_ms >= most:
        raise SwapError(f"the lock timeout must be below the deadlock_timeout of the server, {most} ms")


def _by_key(run: Swap) -> None:
    """Ranges of pages and lookups by key, whatever the planner knows of a table that just filled. What is written
    goes to the disk in small parts at once: gathered by the system it goes in one burst, for which every commit of
    the hub waits. A vacuum pauses as an automatic one does."""
    for connection in (run.holder, run.worker):
        connection.execute(
            "SET enable_seqscan = off; SET jit = off; SET backend_flush_after = '256kB'; SET vacuum_cost_delay = '2ms'"
        )


def swap(run: Swap, free_bytes: int) -> None:
    """The whole run: copy, check and exchange. On any failure the copy is removed again and the error goes on."""
    _gentle(run)
    _alone(run)
    _by_key(run)
    columns = copy_or_clean(run, free_bytes)
    try:
        (waited, left_out), attempts = _retry(
            run, lambda: _exchange(run, columns), meanwhile=lambda: _follow(run, columns)
        )
    except BaseException as error:
        _clean(run, error)
        raise
    try:
        # removing files makes the server write its log to the disk, and with it the exchange in front of this
        run.worker.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(NEW)))
    except psycopg.Error as error:
        raise SwapError("the tables are exchanged, but the log is left: run storage-swap --abort") from error
    run.emit(
        "swapped",
        attempts=attempts,
        waited=round(waited, 3),
        left_out=left_out,
        place=None if run.place is None else run.place[0].isoformat(),
        bytes=int(_one(run.worker, "SELECT pg_total_relation_size('hub.event')")),
    )


def copy_or_clean(run: Swap, free_bytes: int) -> list[str]:
    """`copy`; a failure after the working schema was made removes it again."""
    before = _exists(run.worker, NEW)
    try:
        return copy(run, free_bytes)
    except BaseException as error:
        if not before:
            _clean(run, error)
        raise


def _clean(run: Swap, error: BaseException) -> None:
    """`_remove` after `error`, over the connection that still works. What is left is named with the way out: in the
    step `left`, and in the message of a run that gave up."""
    found = [
        connection
        for connection in (run.worker, run.holder)
        if not connection.closed and connection.info.transaction_status == TransactionStatus.IDLE
    ]
    remains = [f"perhaps the copy, its trigger on hub.event and its log in {NEW}"]
    if found:
        rest = replace(run, worker=found[0], holder=found[-1])
        with suppress(Busy, psycopg.Error):
            _remove(rest, run.settings.attempts * RETRY_SECONDS)
            return
        with suppress(psycopg.Error):
            remains = [str(name) for name in _one(rest.worker, REMAINS)]
    run.emit("left", remains=remains, next="storage-swap --abort")
    if isinstance(error, (SwapError, Busy, psycopg.Error)):
        raise SwapError(f"{error}; not removed: {', '.join(remains)}: run storage-swap --abort") from error


def abort(run: Swap) -> None:
    """Remove what an interrupted run left; refused while a run goes on."""
    _gentle(run)
    _alone(run)
    _remove(run)


def _remove(run: Swap, patience: float | None = None) -> None:
    """Remove the trigger, the log and the copy; nothing when there is none. The trigger goes first and alone: only it
    needs a lock the hub feels."""
    if not _exists(run.worker, NEW):
        run.emit("abort", removed=False)
        return
    if _one(run.worker, "SELECT count(*) FROM pg_trigger WHERE tgname = %s AND NOT tgisinternal", (CAPTURE,)):
        drop = sql.SQL("DROP TRIGGER {} ON hub.event").format(sql.Identifier(CAPTURE))
        _retry(run, lambda: _locked(run, [drop]), patience=patience)
    run.worker.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(NEW)))
    run.emit("abort", removed=True)


def compare_old(run: Swap) -> None:
    """Compare the exchanged table with the new one (module docstring); a difference is a `SwapError`."""
    _by_key(run)
    if not _one(run.worker, "SELECT to_regclass('hub.event') IS NOT NULL"):
        raise SwapError("hub.event is missing, the old table stays")
    started, gone = time.monotonic(), 0
    query = sql.SQL(
        "SELECT count(*), count(*) FILTER (WHERE NOT {}) FROM {} a WHERE a.ctid >= %s::tid AND a.ctid < %s::tid"
        " AND NOT EXISTS (SELECT 1 FROM hub.event n WHERE n.scope_id = a.scope_id AND n.scope_seq = a.scope_seq)"
    ).format(sql.SQL(_expired(run.worker)), _table(OLD))  # constants of this module alone
    for bounds in _ranges(run, OLD):
        with run.worker.transaction():
            run.worker.execute("SET LOCAL enable_hashjoin = off; SET LOCAL enable_mergejoin = off")
            row = run.worker.execute(query, bounds).fetchone()
        assert row is not None  # one row always
        if row[1]:
            raise SwapError(f"{row[1]} events of the old table are missing and no rule names them: it stays")
        gone += row[0]
        run.rest()
    figures = run.worker.execute(SCOPES.encode()).fetchone()
    assert figures is not None  # one row always
    scopes, old, new, behind, wrong = figures
    run.emit(
        "compare",
        scopes=scopes,
        old=old,
        new=new,
        gone_by_rule=gone,
        newest_gone=behind,
        wrong=wrong,
        seconds=round(time.monotonic() - started, 1),
    )
    if wrong:
        raise SwapError(f"the events of {wrong} scopes do not add up to their newest position: the old table stays")


def check_old(run: Swap) -> None:
    """`compare_old`, when there is an old table."""
    if not _exists(run.worker, OLD):
        raise SwapError("there is no old table")
    compare_old(run)


def drop_old(run: Swap) -> None:
    """Remove the exchanged table and give its space back; refused unless `compare_old` finds nothing missing."""
    _gentle(run)
    _alone(run)
    if not _exists(run.worker, OLD):
        run.emit("drop-old", bytes=0)
        return
    compare_old(run)
    size = int(_one(run.worker, "SELECT pg_total_relation_size(%s)", (f"{OLD}.event",)))
    statements = [
        sql.SQL("DROP TABLE {}").format(_table(OLD)),
        sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(OLD, REMOVED)),
        sql.SQL("DROP SCHEMA {}").format(sql.Identifier(OLD)),
    ]
    _retry(run, lambda: _locked(run, statements, OLD, "ACCESS EXCLUSIVE"), OLD)
    run.emit("drop-old", bytes=size)
