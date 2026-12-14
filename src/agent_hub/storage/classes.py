"""The named classes of `agent-hub storage-cleanup`: rows that are no real data, each with its reason (task 01a2699c).

Rule E-66 (KONZEPT): the hub does not delete; E-67 allows the operator to clean up by hand. Every class here is such a
manual step, and each one is the owner's decision: the command only measures a class (the dry run) unless the owner
names it with `--apply --class <name>`. A class names its table, its reason and a predicate that a second run finds
empty (idempotent), and it never touches a row outside its predicate.

Archive classes (`hub.<table>_removed`, migration `20261210092541_removed_archives`) and the history classes
(`hub.row_history`, migration `20261210092540_row_history`) delete from append-only tables whose trigger
`<table>_no_change` refuses every UPDATE and DELETE, for every role (ENABLE ALWAYS). Each batch runs as the owner in one
transaction: `ALTER TABLE ... DISABLE TRIGGER <table>_no_change`, the delete, `ALTER TABLE ... ENABLE ALWAYS TRIGGER
<table>_no_change`, commit. DDL is transactional in PostgreSQL, so a batch that fails anywhere rolls the disabling back
with the delete; after every batch, failed or not, the trigger's state is read from `pg_trigger` and must be `A`
(enabled always) - otherwise it is enabled again and the run stops (`TriggerNotRestored`). `ALTER TABLE ... TRIGGER`
holds a SHARE ROW EXCLUSIVE lock on the table until the commit: the hub's own moves into that archive (and, for
`row_history`, every kept update of a table with a `hub.keep_row()` trigger) wait for the batch. The batches are
therefore short (`MAX_BATCH` caps the large chunk rows) and the lock is awaited at most `lock_timeout_ms`; a busy table
is skipped and reported (`LockNotAvailable`), never queued behind.

`bytes` of a class is the sum of `pg_column_size` of every column of the rows it removes: the stored bytes (compressed
and TOASTed values at their stored size, without the tuple headers), read without fetching TOAST. The two event
classes report the dry run that way too; their apply reports the sealed bytes the database functions account for in
`hub.event_pruned` (`agent_hub.storage.terminal`).

The classes, in the order a run takes them:

- `checkpoint-superseded`: the archived chunks of a complete context checkpoint (`context_object_removed`, kind
  `context`, state `complete`, no longer live) created on or after `NO_WORKSPACE_SINCE` (the UUIDv7 time of its ID)
  when a newer complete context checkpoint of the same task, session and conversation exists, live or archived (object
  IDs are UUIDv7 chosen by the session's device, ADR-072). Both rows must name their conversation (`conversation_id`,
  pull request #1129); without that column the class finds nothing and says why (`blocked`). A checkpoint sealed
  before 2026-12-12, one of another conversation (after `/clear`, a resume under a new ID) and one without a known
  conversation are never taken. The object's row stays. Nothing is decrypted: the hub holds no key.
- `checkpoint-duplicate`: a second archived copy of a chunk - the same object, index and SHA-256 - keeping the first
  one moved (`removed_seq`).
- `checkpoint-expired-upload`: the archived chunks of an object that was only ever archived as `uploading` (never
  committed, never live any more).
- `nonce-archive`: every archived request nonce (the replay window reads only the live table).
- `receipt-archive`: every archived outbox receipt but those of `dfx_key_state`.
- `sample-archive`: archived raw samples that a rollup of their 5-minute bucket (live or archived) took in: samples
  that count for a rollup (`agent_hub.monitoring.rollup.RAN`) and arrived while the rollup of their bucket was still
  recomputed (`FOLDED_WITHIN` after the bucket's start).
- `history-queue-jitter`: versions of `device_vm_queue` in `row_history` that changed nothing but the entries' `since`
  by less than `SINCE_JITTER` (the lag of a runner before task 01a2699c, `agent_hub.outbox.handlers_metrics`).
- `history-capacity-measured`: versions of `device` in `row_history` whose `capacity` differs from the next kept version
  only in the measured `vm_memory_used_mib` and `vm_slots_free`.
- `browser-pictures`: every stored `browser.action` event, through `hub.prune_browser` (accounted in `event_pruned`).
  Before 2026-12-12 an entry carried a JPEG of the page; the hub cannot tell the sealed entries apart, so the class
  removes the text-only entries after that day too.
- `terminal`: every stored `session.terminal` event, through `hub.prune_terminal` (rule E-46).

**Which version of a history run stays.** A history row holds the old values of the columns an update changed; the
value of a column at some moment is the old value of the next newer row that holds the column, else the live row's. A
removed row therefore hands its moment to the next newer row that holds the column. So a history class compares each row
with the next newer kept row of the same key that holds the column and removes the row only when that one differs from
it by the ignored fields alone, and only when the row holds no other column (removing it would change what the history
says of that column). Of a run of such versions the newest stays; every removed moment is then described by a version
that differs from it by the ignored fields alone, and a second pass finds nothing (each kept row is compared with the
same kept successor again).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_hub.capacity.room import _readable_time
from agent_hub.monitoring.rollup import BUCKET_SECONDS, ran
from agent_hub.outbox.handlers_metrics import SINCE_JITTER
from agent_hub.storage import terminal
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
DEFAULT_LOCK_TIMEOUT_MS = 2000
FOLDED_WITHIN_SECONDS = 6 * 3600
"""A raw sample counts as taken into its bucket's rollup when it arrived within this time after the bucket's start: the
rollup pass recomputes a bucket while it starts within the raw retention (7 h, `agent_hub.monitoring.rollup`), and the
pass runs every 5 minutes - an hour of margin."""
ALWAYS = "A"
"""`pg_trigger.tgenabled` of a trigger enabled with ENABLE ALWAYS."""


class TriggerNotRestored(RuntimeError):
    """The refuse-change trigger of a table is not enabled always after a batch (module docstring)."""


@dataclass
class Batches:
    """How a class removes: rows per batch, the pause between batches, the lock timeout, and a test seam called inside
    each batch's transaction after the delete (a test raises there to prove the trigger is restored)."""

    batch: int
    pause: Callable[[], None] = lambda: None
    lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS
    fault: Callable[[str], None] = lambda _name: None
    sizes: list[int] = field(default_factory=list)
    """Rows each batch deleted."""
    timings: list[float] = field(default_factory=list)
    """Seconds each batch's transaction held the table's lock (from the ALTER TABLE to the commit)."""


def size_of(connection: Connection, table: str, alias: str) -> sql.Composed:
    """`pg_column_size` of every column of `hub.<table>` as one sum over the row `alias` (module docstring)."""
    rows = connection.execute(
        "SELECT a.attname::text FROM pg_catalog.pg_attribute a WHERE a.attrelid = %s::regclass AND a.attnum > 0"
        " AND NOT a.attisdropped ORDER BY a.attnum",
        (f"hub.{table}",),
    ).fetchall()
    parts = [
        sql.SQL("COALESCE(pg_catalog.pg_column_size({}), 0)").format(sql.Identifier(alias, str(row[0]))) for row in rows
    ]
    return sql.SQL("(") + sql.SQL(" + ").join(parts) + sql.SQL(")::bigint")


def trigger_state(connection: Connection, table: str, trigger: str) -> str:
    """`pg_trigger.tgenabled` of `trigger` on `hub.<table>`."""
    row = connection.execute(
        "SELECT tgenabled::text FROM pg_catalog.pg_trigger WHERE tgrelid = %s::regclass AND tgname = %s",
        (f"hub.{table}", trigger),
    ).fetchone()
    assert row is not None  # every keep table has its refuse-change trigger (the migrations)
    return str(row[0])


def guard(table: str) -> str:
    """The refuse-change trigger of an append-only keep table."""
    return f"{table}_no_change"


DISABLE = "ALTER TABLE {} DISABLE TRIGGER {}"
ENABLE = "ALTER TABLE {} ENABLE ALWAYS TRIGGER {}"
"""The statements around the delete of a batch (the trigger's state before the migration's own ENABLE ALWAYS)."""


def restore(connection: Connection, table: str) -> None:
    """After a batch: the trigger must be enabled always; else enable it always again and stop the run."""
    if connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        connection.rollback()
    state = trigger_state(connection, table, guard(table))
    connection.commit()
    if state != ALWAYS:
        connection.execute(
            sql.SQL("ALTER TABLE {} ENABLE ALWAYS TRIGGER {}").format(
                sql.Identifier("hub", table), sql.Identifier(guard(table))
            )
        )
        connection.commit()
        raise TriggerNotRestored(f"hub.{table}: {guard(table)} was {state!r} after a batch, enabled always again")


def delete_batch(
    connection: Connection,
    table: str,
    delete: sql.SQL | sql.Composed,
    params: dict[str, Any],
    *,
    batches: Batches,
    name: str,
) -> list[tuple[Any, ...]]:
    """One batch on an append-only keep table (module docstring): the rows `delete` returns."""
    hub_table = sql.Identifier("hub", table)
    trigger = sql.Identifier(guard(table))
    try:
        with connection.transaction():
            timeout = f"{batches.lock_timeout_ms}ms"
            connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (timeout,))
            started = time.monotonic()
            connection.execute(sql.SQL(DISABLE).format(hub_table, trigger))
            rows: list[tuple[Any, ...]] = list(connection.execute(delete, params).fetchall())
            batches.fault(name)
            connection.execute(sql.SQL(ENABLE).format(hub_table, trigger))
        batches.timings.append(time.monotonic() - started)
        batches.sizes.append(len(rows))
    finally:
        restore(connection, table)
    return rows


@dataclass(frozen=True)
class Class:
    """One class of rows that are no real data (module docstring)."""

    name: str
    table: str
    reason: str

    def blocked(self, connection: Connection) -> str | None:
        """Why the class cannot run on this schema (it then finds and removes nothing), None when it can."""
        return None

    def found(self, connection: Connection, now: datetime) -> Pruned:
        """What the class would remove now: rows and bytes (the dry run, read only)."""
        raise NotImplementedError

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        """Remove what the class names, batch by batch (owner role); rows and bytes removed."""
        raise NotImplementedError


def missing_columns(connection: Connection, columns: tuple[tuple[str, str], ...]) -> list[str]:
    """`hub.<table>.<column>` of each `(table, column)` the schema does not have."""
    missing = []
    for table, column in columns:
        row = connection.execute(
            "SELECT 1 FROM pg_catalog.pg_attribute WHERE attrelid = %s::regclass AND attname = %s AND attnum > 0"
            " AND NOT attisdropped",
            (f"hub.{table}", column),
        ).fetchone()
        if row is None:
            missing.append(f"hub.{table}.{column}")
    return missing


@dataclass(frozen=True)
class ArchiveClass(Class):
    """Rows of an archive `hub.<table>_removed` that match `where` (an SQL condition on the row `t`)."""

    where: str = "true"
    max_batch: int = 100_000
    """At most this many rows per batch whatever `--batch` says (the chunk rows are 1-2 MB of TOAST each)."""
    requires: tuple[tuple[str, str], ...] = ()
    """`(table, column)` the condition reads that a migration of another pull request adds: without them the class
    finds nothing and says why (`blocked`), whatever order the pull requests are merged in."""

    def blocked(self, connection: Connection) -> str | None:
        missing = missing_columns(connection, self.requires)
        if not missing:
            return None
        return f"finds nothing: the schema has no {', '.join(missing)} yet (pull request #1129)"

    def found(self, connection: Connection, now: datetime) -> Pruned:
        if self.blocked(connection):
            return Pruned()
        query = sql.SQL("SELECT count(*), COALESCE(sum({}), 0) FROM {} t WHERE {}").format(
            size_of(connection, self.table, "t"), sql.Identifier("hub", self.table), sql.SQL(self.where)
        )
        row = connection.execute(query).fetchone()
        assert row is not None  # an aggregate returns one row
        return Pruned(int(row[0]), int(row[1]))

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        """The keys of the class are read once, in one snapshot and one set-based scan (as the dry run counts them),
        through a server-side cursor on one connection; the other connection deletes them batch by batch, in the order
        of removal (`removed_seq`), each batch only by its keys. The rows of an archive never change and what a class
        names does not depend on the rows any class removes (module docstring), so a key found stays one to remove; a
        key gone meanwhile is simply not counted. (Searching each batch anew under its lock cost about 10 s a batch
        on 50,000 chunks: the correlated conditions per row.)"""
        batch = min(batches.batch, self.max_batch)
        total = Pruned()
        table = sql.Identifier("hub", self.table)
        search = sql.SQL("SELECT t.removed_seq FROM {} t WHERE {} ORDER BY t.removed_seq").format(
            table, sql.SQL(self.where)
        )
        with pool.connection() as reader, pool.connection() as writer:
            if self.blocked(writer):
                writer.commit()
                return total
            size = size_of(writer, self.table, "t")
            writer.commit()
            delete = sql.SQL("DELETE FROM {} t WHERE t.removed_seq = ANY(%(keys)s) RETURNING {}").format(table, size)

            def remove_keys(keys: list[int]) -> Pruned:
                rows = delete_batch(writer, self.table, delete, {"keys": keys}, batches=batches, name=self.name)
                return Pruned(len(rows), sum(int(row[0]) for row in rows))

            with reader.transaction(), reader.cursor(name=f"storage_cleanup_{self.table}") as cursor:
                reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.itersize = 10_000
                cursor.execute(search)
                keys: list[int] = []
                for row in cursor:
                    keys.append(int(row[0]))
                    if len(keys) == batch:
                        total += remove_keys(keys)
                        keys = []
                        batches.pause()
                if keys:
                    total += remove_keys(keys)
        return total


def _same_queue(newer: Any, older: Any) -> bool:
    """Two kept values of `device_vm_queue.entries` name the same waits: the same requests in the same order, each
    `since` less than `SINCE_JITTER` apart (the rule of `handlers_metrics.steady_entries`); else it is a change."""
    if not isinstance(newer, list) or not isinstance(older, list) or len(newer) != len(older):
        return False
    for new, old in zip(newer, older, strict=True):
        if not isinstance(new, dict) or not isinstance(old, dict):
            return False
        if {k: v for k, v in new.items() if k != "since"} != {k: v for k, v in old.items() if k != "since"}:
            return False
        was, now = _readable_time(old.get("since")), _readable_time(new.get("since"))
        if was is None or now is None or abs(was - now) >= SINCE_JITTER:
            return False
    return True


MEASURED_CAPACITY = frozenset({"vm_memory_used_mib", "vm_slots_free"})


def _same_capacity(newer: Any, older: Any) -> bool:
    """Two kept values of `device.capacity` that differ only in the measured `MEASURED_CAPACITY`."""
    if not isinstance(newer, dict) or not isinstance(older, dict):
        return False
    return {k: v for k, v in newer.items() if k not in MEASURED_CAPACITY} == {
        k: v for k, v in older.items() if k not in MEASURED_CAPACITY
    }


@dataclass(frozen=True)
class HistoryClass(Class):
    """Versions of `row_history` of one table and column (module docstring, "Which version of a history run stays")."""

    source: str = ""
    """The `row_history.table_name`."""
    column: str = ""
    """The kept column the versions differ in."""
    key: str = ""
    """The key of the row in `row_key` (one column)."""
    same: Callable[[Any, Any], bool] = field(default=lambda _a, _b: False)
    """Whether the newer kept version (first) differs from the older (second) by the ignored fields alone."""

    def candidates(self, connection: Connection) -> Iterator[tuple[Any, int]]:
        """The `(id, bytes)` of every version the class removes, newest first, read in one snapshot with a
        server-side cursor (the table may hold millions of versions)."""
        size = size_of(connection, "row_history", "h")
        connection.commit()
        query = sql.SQL(
            "SELECT h.id, h.row_key ->> %(key)s, h.op, h.old_values, {size} FROM hub.row_history h"
            " WHERE h.table_name = %(source)s AND h.old_values ? %(column)s"
            " ORDER BY h.changed_at DESC, h.xact DESC, h.id DESC"
        ).format(size=size)
        anchors: dict[str, Any] = {}
        with (
            connection.transaction(),
            connection.cursor(name=f"storage_cleanup_{self.source}") as cursor,
        ):
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.itersize = 2000
            cursor.execute(query, {"key": self.key, "source": self.source, "column": self.column})
            for row_id, key, op, old_values, size_bytes in cursor:
                value = old_values[self.column]
                anchor = anchors.get(key, _NONE)
                if (
                    anchor is not _NONE
                    and op == "update"
                    and set(old_values) == {self.column}
                    and self.same(anchor, value)
                ):
                    yield row_id, int(size_bytes)
                    continue
                anchors[key] = value

    def found(self, connection: Connection, now: datetime) -> Pruned:
        total = Pruned()
        for _row_id, size_bytes in self.candidates(connection):
            total += Pruned(1, size_bytes)
        return total

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        """The versions found in one snapshot, removed in batches of IDs: a removed version is never another one's
        successor that decides (it equals its own successor by the ignored fields, module docstring), and versions
        written meanwhile are newer than every one found."""
        total = Pruned()
        with pool.connection() as connection:
            found = [row_id for row_id, _size in self.candidates(connection)]
            size = size_of(connection, "row_history", "h")
            connection.commit()
            delete = sql.SQL("DELETE FROM hub.row_history h WHERE h.id = ANY(%(ids)s) RETURNING {}").format(size)
            for start in range(0, len(found), batches.batch):
                if start:
                    batches.pause()
                ids = found[start : start + batches.batch]
                rows = delete_batch(connection, "row_history", delete, {"ids": ids}, batches=batches, name=self.name)
                total += Pruned(len(rows), sum(int(row[0]) for row in rows))
        return total


_NONE = object()


@dataclass(frozen=True)
class EventClass(Class):
    """Stored events of one kind, removed through the kind's database function (`agent_hub.storage.terminal`)."""

    kind: str = ""

    def found(self, connection: Connection, now: datetime) -> Pruned:
        query = sql.SQL("SELECT count(*), COALESCE(sum({}), 0) FROM hub.event t WHERE t.kind = %s").format(
            size_of(connection, "event", "t")
        )
        row = connection.execute(query, (self.kind,)).fetchone()
        assert row is not None  # an aggregate returns one row
        return Pruned(int(row[0]), int(row[1]))

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        return terminal.prune_all(pool, now, batches.batch, self.kind, pause=batches.pause)


NO_WORKSPACE_SINCE = datetime(2026, 12, 12, tzinfo=UTC)
"""From this day no checkpoint holds a workspace (`work/`, rule E-67, ADR-072 addendum 2026-12-12): an older one holds
files every successor strips, so `checkpoint-superseded` never takes it."""


def uuid7_floor(moment: datetime) -> str:
    """The lowest UUID whose UUIDv7 time is `moment` (milliseconds): every UUIDv7 created at or after it compares
    greater or equal (PostgreSQL compares UUIDs bytewise, the time is the first 48 bits)."""
    digits = f"{int(moment.timestamp() * 1000):012x}"
    return f"{digits[:8]}-{digits[8:]}-0000-0000-000000000000"


CONVERSATION = (("context_object", "conversation_id"), ("context_object_removed", "conversation_id"))
"""The columns pull request #1129 adds: the conversation a checkpoint holds. Without them `checkpoint-superseded` cannot
tell a later checkpoint of the same conversation from one after `/clear` or a resume, and finds nothing."""
_SUCCESSOR = (
    " n.task_id = r.task_id AND n.session_id = r.session_id AND n.conversation_id = r.conversation_id"
    " AND n.kind = 'context' AND n.state = 'complete' AND n.id > r.id"
)
SUPERSEDED = (
    "EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = t.object_id AND r.kind = 'context'"
    " AND r.state = 'complete' AND r.task_id IS NOT NULL AND r.session_id IS NOT NULL"
    " AND r.conversation_id IS NOT NULL"
    f" AND r.id >= '{uuid7_floor(NO_WORKSPACE_SINCE)}'::uuid"
    " AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = r.id)"
    f" AND (EXISTS (SELECT 1 FROM hub.context_object n WHERE{_SUCCESSOR})"
    f" OR EXISTS (SELECT 1 FROM hub.context_object_removed n WHERE{_SUCCESSOR})))"
)
DUPLICATE = (
    "EXISTS (SELECT 1 FROM hub.context_chunk_removed d WHERE d.object_id = t.object_id"
    " AND d.chunk_index = t.chunk_index AND d.sha256 = t.sha256 AND d.removed_seq < t.removed_seq)"
)
EXPIRED_UPLOAD = (
    "EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = t.object_id AND r.state = 'uploading')"
    " AND NOT EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = t.object_id"
    " AND r.state IS DISTINCT FROM 'uploading')"
    " AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = t.object_id)"
)
BUCKET = f"to_timestamp(floor(extract(epoch FROM t.ts) / {BUCKET_SECONDS}) * {BUCKET_SECONDS})"
FOLDED = (
    f"t.received_at < {BUCKET} + make_interval(secs => {FOLDED_WITHIN_SECONDS}) AND {ran('t')}"
    " AND (EXISTS (SELECT 1 FROM hub.metric_rollup r WHERE r.entity_kind = t.entity_kind"
    f" AND r.entity_id = t.entity_id AND r.ts = {BUCKET})"
    " OR EXISTS (SELECT 1 FROM hub.metric_rollup_removed r WHERE r.entity_kind = t.entity_kind"
    f" AND r.entity_id = t.entity_id AND r.ts = {BUCKET}))"
)
CHUNK_BATCH = 20
"""Chunk rows per batch at most: 20 rows of up to 2 MB, about 20,000 TOAST rows deleted while the archive is locked."""

CLASSES: tuple[Class, ...] = (
    ArchiveClass(
        "checkpoint-superseded",
        "context_chunk_removed",
        "the chunks of a complete context checkpoint created on or after 2026-12-12 when a newer complete checkpoint of"
        " the same task, session and conversation exists: its transcript is a prefix of that one's; never a checkpoint"
        " from before 2026-12-12 (it holds a workspace), of another conversation (/clear, a resume under a new id) or"
        " without a known conversation; the object's row stays. Needs the conversation column of #1129",
        SUPERSEDED,
        CHUNK_BATCH,
        requires=CONVERSATION,
    ),
    ArchiveClass(
        "checkpoint-duplicate",
        "context_chunk_removed",
        "a second archived copy of the same chunk (object, index and SHA-256); the first copy moved stays",
        DUPLICATE,
        CHUNK_BATCH,
    ),
    ArchiveClass(
        "checkpoint-expired-upload",
        "context_chunk_removed",
        "chunks of an upload that was never committed (archived only as uploading)",
        EXPIRED_UPLOAD,
        CHUNK_BATCH,
    ),
    ArchiveClass(
        "nonce-archive",
        "request_nonce_removed",
        "a request nonce matters only within the replay window of 600 s, which reads the live table alone",
    ),
    ArchiveClass(
        "receipt-archive",
        "outbox_receipt_removed",
        "an outbox receipt only answers a repeated push within an hour; dfx_key_state receipts stay (the second copy"
        " of dfx_issuer.announced_at)",
        "t.item_kind IS DISTINCT FROM 'dfx_key_state'",
    ),
    ArchiveClass(
        "sample-archive",
        "metric_sample_removed",
        "a raw sample that the rollup of its 5-minute bucket took in (the rollup stays, live or archived)",
        FOLDED,
    ),
    HistoryClass(
        "history-queue-jitter",
        "row_history",
        "a version of a device's VM start queue that changed only the entries' since by less than a second (the lag"
        " of the runner's two clocks); the newest version of each run stays",
        source="device_vm_queue",
        column="entries",
        key="device_id",
        same=_same_queue,
    ),
    HistoryClass(
        "history-capacity-measured",
        "row_history",
        "a version of a device's capacity that changed only the measured vm_memory_used_mib and vm_slots_free; the"
        " newest version of each run stays",
        source="device",
        column="capacity",
        key="id",
        same=_same_capacity,
    ),
    EventClass(
        "browser-pictures",
        "event",
        "the platform browser's record (browser.action) with a picture of the page per action before 2026-12-12; the"
        " text-only entries since go with them, accounted in event_pruned",
        kind=terminal.BROWSER,
    ),
    EventClass(
        "terminal",
        "event",
        "terminal recordings (session.terminal), refused since rule E-46, accounted in event_pruned",
        kind=terminal.KIND,
    ),
)
NAMES = tuple(found.name for found in CLASSES)
BY_NAME = {found.name: found for found in CLASSES}
