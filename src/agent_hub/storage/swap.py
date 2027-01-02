"""Rewriting `hub.event` beside the running hub: `agent-hub storage-swap` (ADR-111 section 1).

`VACUUM FULL` (`agent_hub.storage.reclaim`) holds an `ACCESS EXCLUSIVE` lock for the whole copy, about a minute per GB.
This command writes the same fresh copy while the hub reads and appends, and locks the table only to exchange the two.
It fits `hub.event` because its rows are never updated: a row is appended, and a retention may delete it.

**What is left out** (`_expired`): a row the retention of the events may remove at once, by the rules in the database
(`hub.event_expired` and, where it exists, `hub.operation_event_expired`) and only when the audit job has counted it
(`hub.event_audit_cover`). This command has no rule of its own. It books these rows like the retention, in
`hub.event_pruned` and in the same transaction that exchanges the tables, so the restore proves that no other row is
missing.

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

**The swap** (`_exchange`), one transaction of the first connection:

1. `SHARE UPDATE EXCLUSIVE` on `hub.event` (`_keep_vacuum_off`), which a vacuum needs and no request of the hub: while it
   is awaited and held, nobody else waits. After PostgreSQL's `deadlock_timeout` an automatic vacuum gives way to it.
   Then `SHARE ROW EXCLUSIVE`: the appends wait from here on, the reads go on.
2. The second connection applies the rest of the log and commits. It applied all but a `FEW` keys just before the lock.
3. A `REPEATABLE READ` transaction whose snapshot is older than the last applied row would miss it in the new table. It
   is awaited (`pg_stat_activity.backend_xmin`) for at most `SNAPSHOT_WAIT_SECONDS`; else the attempt is given up. The
   sessions that wait for this lock are left out: they hold a snapshot only because they wait, and PostgreSQL gives an
   append a new one once it has its lock.
4. The triggers are created on the copy, the catalog descriptions of both tables are compared (`describe`), and the
   sums of the rows left out are added to `hub.event_pruned`.
5. `ACCESS EXCLUSIVE`: the reads wait from here on. `hub.event` moves to the schema `event_swap_old`, the copy to `hub`.
   Both are entries of the catalog, no row is touched, and the names of table, indexes, constraints and triggers stay.

Each lock the hub may have to wait for is awaited for `lock_timeout_ms`, below PostgreSQL's `deadlock_timeout`, so this
command gives way and never the hub. From asking for the first of them to getting the last one no more than
`ATTEMPT_LOCK_TIMEOUTS` times that passes. An attempt that is given up leaves both tables as they were; the next one
follows after a pause.

**After the swap** (`_onward`), where the database has `hub.prune_events_onward`: the retention keeps the place up to
which it looked at the events, and the hub names that place to say what is no longer stored. The rows left out lie behind
it, so this command calls the retention's own function until it looked at everything it may. What is interrupted here
the retention's job goes on with.

**The old table stays** in `event_swap_old` with every row until `drop_old` (`--drop-old`), which frees its space.
`abort` (`--abort`) removes what an interrupted copy left: the trigger, the log and the copy, never `hub.event` and
never the old table. A run that fails does the same itself (`_clean`); where the table stays locked or the connection is
gone it cannot, and says so.

Anything of the table this module does not carry over (`UNSUPPORTED`) refuses the run before it writes.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TextIO

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

Connection = psycopg.Connection[Any]

LIVE, NEW, OLD = "hub", "event_swap_new", "event_swap_old"
"""The schema of the live table, of the copy and of the table that was exchanged."""
CAPTURE = "event_swap_capture"
"""The trigger on `hub.event` that fills the log."""
PAGES = 4096
"""Pages of the table per transaction of the copy and of the check (32 MiB without the values stored out of line)."""
KEYS = 1000
"""Keys of the log applied in one transaction."""
FEW = 20
"""So few keys may be left in the log when the appends are made to wait: their work is a few milliseconds."""
MOST_PASSES = 10_000
SNAPSHOT_WAIT_SECONDS = 0.1
APPLY_SECONDS = 0.1
"""How long the rest of the log may take while the appends wait, before the attempt is given up."""
RESERVE_BYTES = 10 * 1024**3
"""What must stay free beside the largest possible copy."""
DEFAULT_LOCK_TIMEOUT_MS = 200
"""How long one lock is awaited that a request of the hub may have to wait behind."""
ATTEMPT_LOCK_TIMEOUTS = 2
"""The locks of an attempt and the work between them take at most this many times the lock timeout, by default 400 ms:
so a request that waits for an attempt stays below the 500 ms an endpoint may take (ADR-1191)."""
VACUUM_WAIT_MS = 5_000
"""How long the lock is awaited that a vacuum holds. Longer than PostgreSQL's `deadlock_timeout` (1 s by default), after
which an automatic vacuum ends for the one who waits; no request of the hub waits meanwhile."""
ONWARD_EVENTS = 1000
"""Events the retention looks at per statement after the swap; nearly all of them are kept."""
DEFAULT_ATTEMPTS = 60
DEFAULT_PAUSE_MS = 20
RETRY_SECONDS = 1.0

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
  AND NOT pg_blocking_pids(a.pid) && %(own)s::int[]
"""
"""The snapshots at least as old as the last row of the copy. A session shows its type only to its own role, so the
workers of the server are told apart by having no user (`usesysid`)."""

COVERED = (
    """EXISTS (SELECT 1 FROM hub.event_audit_cover c WHERE c.scope_id = a.scope_id AND a.scope_seq <= c.covered_seq)"""
)
OPERATION_RULE = "hub.operation_event_expired(text, text, timestamptz)"
ONWARD = "hub.prune_events_onward(integer, timestamptz)"
LEFT = "the copy, its trigger and its log may still be there and fill the disk: run storage-swap --abort"


class SwapError(Exception):
    """The run is refused or the copy is wrong; the message names why. `hub.event` is as it was."""


class Busy(Exception):
    """An attempt of the swap is given up: a lock or an older snapshot did not go in time."""


@dataclass(frozen=True)
class Settings:
    """How gently the command works."""

    pages: int = PAGES
    keys: int = KEYS
    pause_ms: int = DEFAULT_PAUSE_MS
    lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS
    attempts: int = DEFAULT_ATTEMPTS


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

    def emit(self, step: str, **values: object) -> None:
        print(json.dumps({"step": step, **values}, separators=(",", ":")), file=self.out, flush=True)


def _table(schema: str) -> sql.Identifier:
    return sql.Identifier(schema, "event")


def _one(connection: Connection, query: str, params: Any = None) -> Any:
    row = connection.execute(query.encode(), params).fetchone()
    assert row is not None  # one row always
    return row[0]


def _exists(connection: Connection, schema: str) -> bool:
    return bool(_one(connection, "SELECT to_regnamespace(%s) IS NOT NULL", (schema,)))


def describe(connection: Connection, schema: str) -> list[str]:
    """What the table `event` of `schema` is made of (`DESCRIBE`), without the name of the schema."""
    rows = connection.execute(DESCRIBE.encode(), {"t": f"{schema}.event", "capture": CAPTURE}).fetchall()
    return [str(row[0]) for row in rows]


def _same(live: list[str], new: list[str]) -> None:
    if live != new:
        raise SwapError(f"the copy is not built like hub.event: {sorted(set(live) ^ set(new))}")


def _columns(connection: Connection) -> list[str]:
    rows = connection.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = 'hub.event'::regclass AND attnum > 0 AND NOT attisdropped"
        " ORDER BY attnum"
    ).fetchall()
    return [str(row[0]) for row in rows]


def _names(columns: list[str], alias: str | None = None) -> sql.Composed:
    return sql.SQL(", ").join(sql.Identifier(alias, name) if alias else sql.Identifier(name) for name in columns)


def _expired(connection: Connection) -> sql.SQL:
    """Whether the retention may remove the row `a` now (module docstring). Once true it stays true: time only passes,
    an ended operation stays ended, and the audit job only counts further."""
    rule = "hub.event_expired(a.kind, a.received_at)"
    if _one(connection, "SELECT to_regprocedure(%s) IS NOT NULL", (OPERATION_RULE,)):
        rule = (
            "CASE WHEN a.kind IN ('operation.params', 'operation.result')"
            f" THEN hub.operation_event_expired(a.kind, a.ref, a.received_at) ELSE {rule} END"
        )
    return sql.SQL(f"(({rule}) AND {COVERED})")  # constants of this module alone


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
            " seq_xor = s.seq_xor # EXCLUDED.seq_xor, bytes = s.bytes + EXCLUDED.bytes)"
            " SELECT (SELECT count(*) FROM kept), (SELECT count(*) FROM gone)"
        ).format(
            names=_names(columns, "a"),
            plain=_names(columns),
            expired=_expired(run.worker),
            source=source,
            new=_table(NEW),
            left=sql.Identifier(NEW, "left_out"),
            sums=sql.Identifier(NEW, "left_sum"),
        ),
        values,
    ).fetchone()
    assert row is not None  # one row always
    return int(row[0]), int(row[1])


def _with_lock_timeout(run: Swap, connection: Connection, statements: list[sql.Composed]) -> None:
    """The statements in one transaction that waits at most the lock timeout, tried again until the attempts end."""
    for attempt in range(run.settings.attempts):
        if attempt:
            run.sleep(RETRY_SECONDS)
        try:
            with connection.transaction():
                _keep_vacuum_off(connection)
                _lock_timeout(connection, run.settings.lock_timeout_ms)
                for statement in statements:
                    connection.execute(statement)
            return
        except psycopg.errors.LockNotAvailable:
            continue
    raise Busy("hub.event stayed busy")


def _lock_timeout(connection: Connection, milliseconds: int) -> None:
    connection.execute("SELECT set_config('lock_timeout', %s, true)", (f"{milliseconds}ms",))


def _keep_vacuum_off(connection: Connection) -> None:
    """Take the lock a vacuum needs until the transaction ends (module docstring); no request of the hub waits for it."""
    _lock_timeout(connection, VACUUM_WAIT_MS)
    connection.execute("LOCK TABLE hub.event IN SHARE UPDATE EXCLUSIVE MODE")


def _prepare(run: Swap) -> None:
    """The working schema, the empty copy, the log and the trigger that fills it, in one transaction."""
    connection = run.worker
    options = connection.execute(
        "SELECT '' AS scope, option_name, option_value FROM pg_class c, pg_options_to_table(c.reloptions)"
        " WHERE c.oid = 'hub.event'::regclass UNION ALL SELECT 'toast', option_name, option_value FROM pg_class c"
        " JOIN pg_class t ON t.oid = c.reltoastrelid, pg_options_to_table(t.reloptions)"
        " WHERE c.oid = 'hub.event'::regclass ORDER BY 1, 2"
    ).fetchall()
    like = sql.SQL(
        "CREATE TABLE {} (LIKE hub.event INCLUDING DEFAULTS INCLUDING CONSTRAINTS INCLUDING STORAGE"
        " INCLUDING COMPRESSION)"
    ).format(_table(NEW))
    if options:
        pairs = [
            sql.SQL("{} = {}").format(sql.Identifier(*filter(None, (scope, name))), sql.Literal(value))
            for scope, name, value in options
        ]
        like = sql.SQL("{} WITH ({})").format(like, sql.SQL(", ").join(pairs))
    new = sql.Identifier(NEW)
    _with_lock_timeout(
        run,
        connection,
        [
            sql.SQL("CREATE SCHEMA {}").format(new),
            like,
            sql.SQL("REVOKE ALL ON {} FROM PUBLIC").format(_table(NEW)),
            sql.SQL("CREATE TABLE {}.log (scope_id uuid NOT NULL, scope_seq bigint NOT NULL)").format(new),
            sql.SQL(
                "CREATE TABLE {}.left_out (scope_id uuid NOT NULL, scope_seq bigint NOT NULL, size bigint NOT NULL)"
            ).format(new),
            sql.SQL(
                "CREATE TABLE {}.left_sum (scope_id uuid PRIMARY KEY, events bigint NOT NULL, seq_xor bigint NOT NULL,"
                " bytes bigint NOT NULL)"
            ).format(new),
            # the writer appends the event, the log belongs to the owner: the function runs with the owner's rights
            sql.SQL(
                "CREATE FUNCTION {schema}.note() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER"
                " SET search_path = pg_catalog, pg_temp AS $$ BEGIN"
                " IF TG_OP = 'DELETE' THEN INSERT INTO {schema}.log VALUES (OLD.scope_id, OLD.scope_seq);"
                " ELSE INSERT INTO {schema}.log VALUES (NEW.scope_id, NEW.scope_seq); END IF; RETURN NULL; END $$"
            ).format(schema=new),
            sql.SQL("REVOKE ALL ON FUNCTION {}.note() FROM PUBLIC").format(new),
            sql.SQL(
                "CREATE TRIGGER {} AFTER INSERT OR UPDATE OR DELETE ON hub.event FOR EACH ROW"
                " EXECUTE FUNCTION {}.note()"
            ).format(sql.Identifier(CAPTURE), new),
            sql.SQL("ALTER TABLE hub.event ENABLE ALWAYS TRIGGER {}").format(sql.Identifier(CAPTURE)),
        ],
    )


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
            _wrote(run)
        copied, left_out = copied + kept, left_out + gone
        run.sleep(run.settings.pause_ms / 1000)
    return copied, left_out


def _wrote(run: Swap) -> None:
    run.last_xid = int(_one(run.worker, "SELECT pg_current_xact_id()::text"))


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
    rights = connection.execute(
        "SELECT a.privilege_type, r.rolname, a.is_grantable FROM pg_class c, aclexplode(c.relacl) a"
        " LEFT JOIN pg_roles r ON r.oid = a.grantee WHERE c.oid = 'hub.event'::regclass AND a.grantee <> c.relowner"
    ).fetchall()
    for privilege, role, grantable in rights:
        grantee = sql.SQL("PUBLIC") if role is None else sql.Identifier(role)
        suffix = sql.SQL(" WITH GRANT OPTION") if grantable else sql.SQL("")
        statement = sql.SQL("GRANT {} ON {} TO {}{}").format(
            sql.SQL(privilege),  # a key word of PostgreSQL's own catalog function
            _table(NEW),
            grantee,
            suffix,
        )
        connection.execute(statement)


def _apply(run: Swap, columns: list[str]) -> int:
    """Take the next keys out of the log and make the copy agree with `hub.event` for them; the number of keys."""
    connection = run.worker
    with connection.transaction():
        keys = connection.execute(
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
        connection.execute(
            sql.SQL(
                "DELETE FROM {} e USING unnest(%s::uuid[], %s::bigint[]) k (scope_id, scope_seq)"
                " WHERE e.scope_id = k.scope_id AND e.scope_seq = k.scope_seq"
            ).format(_table(NEW)),
            values,
        )
        connection.execute(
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
        source = sql.SQL(
            "JOIN unnest(%s::uuid[], %s::bigint[]) k (scope_id, scope_seq)"
            " ON a.scope_id = k.scope_id AND a.scope_seq = k.scope_seq"
        )
        _take(run, columns, source, values)
        _wrote(run)
    return len(keys)


def _catch_up(run: Swap, columns: list[str]) -> int:
    """Apply the log until a pass took only a `FEW` keys, when the copy has caught up with the appends, or until the
    passes end; the number of keys."""
    applied = 0
    for _ in range(MOST_PASSES):
        taken = _apply(run, columns)
        applied += taken
        if taken <= FEW:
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
        "{logged} AND NOT (EXISTS (SELECT 1 FROM {left} o WHERE o.scope_id = a.scope_id AND o.scope_seq = a.scope_seq)"
        " AND {expired})"
    ).format(logged=logged, left=sql.Identifier(NEW, "left_out"), expired=_expired(run.worker))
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
            assert row is not None  # one row always
            if row[1]:
                raise SwapError(f"{row[1]} rows of the copy differ from hub.event")
            compared += row[0] if one == NEW else 0
            run.sleep(run.settings.pause_ms / 1000)
    return compared


def copy(run: Swap, free_bytes: int | None) -> list[str]:
    """Write the copy and check it; its columns. `free_bytes` of the database's volume, None when it is not known."""
    for schema, way in ((NEW, "--abort"), (OLD, "--drop-old")):
        if _exists(run.worker, schema):
            raise SwapError(f"an earlier run left the schema {schema}: run storage-swap {way} first")
    found = run.worker.execute(UNSUPPORTED.encode(), {"t": "hub.event"}).fetchall()
    if found:
        names = ", ".join(sorted(row[0] for row in found))
        raise SwapError(f"hub.event has what this command does not carry over: {names}")
    size = int(_one(run.worker, "SELECT pg_total_relation_size('hub.event')"))
    run.emit("start", bytes=size, free=free_bytes)
    if free_bytes is not None and free_bytes < size + RESERVE_BYTES:
        raise SwapError(f"the copy needs up to {size + RESERVE_BYTES} free bytes, the volume has {free_bytes}")
    columns = _columns(run.worker)
    _prepare(run)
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


def _await_snapshots(run: Swap) -> None:
    """Wait until no session can hold a snapshot from before the last row written into the copy (module docstring)."""
    values = {"own": [run.holder.info.backend_pid, run.worker.info.backend_pid], "xid": run.last_xid % 2**32}
    deadline = time.monotonic() + SNAPSHOT_WAIT_SECONDS
    while _one(run.holder, OLDER_SNAPSHOTS, values):
        if time.monotonic() >= deadline:
            raise Busy("a session still reads from a snapshot older than the copy")
        time.sleep(0.01)


def _triggers(connection: Connection) -> None:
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


def _book(connection: Connection) -> int:
    """Add the rows left out to `hub.event_pruned`, as the retention does for those it deletes; their number."""
    connection.execute(
        f"INSERT INTO hub.event_pruned AS p (scope_id, events, seq_xor, bytes, updated_at)"
        f" SELECT scope_id, events, seq_xor, bytes, now() FROM {NEW}.left_sum WHERE events > 0 ORDER BY scope_id"
        " ON CONFLICT (scope_id) DO UPDATE SET events = p.events + EXCLUDED.events,"
        " seq_xor = p.seq_xor # EXCLUDED.seq_xor, bytes = p.bytes + EXCLUDED.bytes,"
        " updated_at = EXCLUDED.updated_at".encode()
    )
    return int(_one(connection, f"SELECT COALESCE(sum(events), 0) FROM {NEW}.left_sum"))


def _exchange(run: Swap, columns: list[str]) -> tuple[float, float, int]:
    """One attempt of the swap (module docstring); how long the appends and the reads waited, in seconds, and
    the number of rows left out."""
    holder, most = run.holder, run.settings.lock_timeout_ms
    with holder.transaction():
        _keep_vacuum_off(holder)
        _catch_up(run, columns)
        _lock_timeout(holder, most)
        asked = time.monotonic()
        holder.execute("LOCK TABLE hub.event IN SHARE ROW EXCLUSIVE MODE")
        appends = time.monotonic()
        while _apply(run, columns):
            if time.monotonic() - appends > APPLY_SECONDS:
                raise Busy("more events came than the lock may wait for")
        _await_snapshots(run)
        _triggers(holder)
        _same(describe(holder, LIVE), describe(holder, NEW))
        left_out = _book(holder)
        rest = ATTEMPT_LOCK_TIMEOUTS * most - int((time.monotonic() - asked) * 1000)
        if rest <= 0:
            raise Busy("the appends may wait no longer")
        _lock_timeout(holder, min(most, rest))
        holder.execute("LOCK TABLE hub.event IN ACCESS EXCLUSIVE MODE")
        reads = time.monotonic()
        for statement in (
            sql.SQL("DROP TRIGGER {} ON hub.event").format(sql.Identifier(CAPTURE)),
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(OLD)),
            sql.SQL("ALTER TABLE hub.event SET SCHEMA {}").format(sql.Identifier(OLD)),
            sql.SQL("ALTER TABLE {} SET SCHEMA hub").format(_table(NEW)),
            sql.SQL("DROP FUNCTION {}.note()").format(sql.Identifier(NEW)),
            *(sql.SQL("DROP TABLE {}").format(sql.Identifier(NEW, name)) for name in ("log", "left_out", "left_sum")),
            sql.SQL("DROP SCHEMA {}").format(sql.Identifier(NEW)),
        ):
            holder.execute(statement)
    done = time.monotonic()
    return done - appends, done - reads, left_out


def _onward(run: Swap) -> None:
    """Let the retention look at the events up to its end (module docstring, "After the swap"), where it has a place."""
    if not _one(run.worker, "SELECT to_regprocedure(%s) IS NOT NULL", (ONWARD,)):
        return
    started, looked, seen = time.monotonic(), 0, ONWARD_EVENTS
    while seen == ONWARD_EVENTS:
        seen = int(_one(run.worker, "SELECT seen_events FROM hub.prune_events_onward(%s, now())", (ONWARD_EVENTS,)))
        looked += seen
        run.sleep(run.settings.pause_ms / 1000)
    run.emit("retention", looked_at=looked, seconds=round(time.monotonic() - started, 1))


def swap(run: Swap, free_bytes: int | None = None) -> None:
    """The whole run: copy, check and exchange, then the retention's place. On a failure before the exchange the copy is
    removed again and the error goes on."""
    _swap(run, free_bytes)
    _onward(run)


def _swap(run: Swap, free_bytes: int | None) -> None:
    for connection in (run.holder, run.worker):
        # ranges of pages and lookups by key, whatever the planner knows of a table that just filled
        connection.execute("SET enable_seqscan = off; SET jit = off")
    columns = copy_or_clean(run, free_bytes)
    try:
        for attempt in range(1, run.settings.attempts + 1):
            _catch_up(run, columns)
            try:
                appends, reads, left_out = _exchange(run, columns)
            except (Busy, psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected) as error:
                run.emit("busy", attempt=attempt, reason=type(error).__name__)
                run.sleep(RETRY_SECONDS)
                continue
            size = int(_one(run.worker, "SELECT pg_total_relation_size('hub.event')"))
            run.emit(
                "swapped",
                attempts=attempt,
                appends=round(appends, 3),
                reads=round(reads, 3),
                left_out=left_out,
                bytes=size,
            )
            return
        raise Busy("hub.event stayed busy")
    except BaseException as error:
        _clean(run, error)
        raise


def copy_or_clean(run: Swap, free_bytes: int | None) -> list[str]:
    """`copy`; a failure after the working schema was made removes it again."""
    before = _exists(run.worker, NEW)
    try:
        return copy(run, free_bytes)
    except BaseException as error:
        if not before:
            _clean(run, error)
        raise


def _clean(run: Swap, error: BaseException) -> None:
    """`abort` after `error`. When the connection is gone or the table stays locked, it is left to the operator: the step
    `left` says so, and so does the message of a run that gave up."""
    if not run.worker.closed and run.worker.info.transaction_status == TransactionStatus.IDLE:
        try:
            abort(run)
        except (Busy, psycopg.Error):
            pass
        else:
            return
    run.emit("left", next="storage-swap --abort")
    if isinstance(error, (SwapError, Busy)):
        raise SwapError(f"{error}; {LEFT}") from error


def abort(run: Swap) -> None:
    """Remove the trigger, the log and the copy of an interrupted run; nothing when there is none."""
    if not _exists(run.worker, NEW):
        run.emit("abort", removed=False)
        return
    _with_lock_timeout(
        run,
        run.worker,
        [
            sql.SQL("DROP TRIGGER IF EXISTS {} ON hub.event").format(sql.Identifier(CAPTURE)),
            sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(NEW)),
        ],
    )
    run.emit("abort", removed=True)


def drop_old(run: Swap) -> None:
    """Remove the exchanged table and give its space back; refused while `hub.event` is missing."""
    if not _exists(run.worker, OLD):
        run.emit("drop-old", bytes=0)
        return
    if not _one(run.worker, "SELECT to_regclass('hub.event') IS NOT NULL"):
        raise SwapError("hub.event is missing, the old table stays")
    size = int(_one(run.worker, "SELECT pg_total_relation_size(%s)", (f"{OLD}.event",)))
    with run.worker.transaction():
        run.worker.execute(sql.SQL("DROP TABLE {}").format(_table(OLD)))
        run.worker.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(OLD)))
    run.emit("drop-old", bytes=size)
