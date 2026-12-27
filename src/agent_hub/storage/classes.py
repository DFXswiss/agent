"""The named classes of `agent-hub storage-cleanup`: rows that are no real data, each with its reason (task 01a2699c).

Rule E-66 (KONZEPT): the hub does not delete; E-67 allows the operator to clean up by hand. Every class here is such a
manual step, and each one is the owner's decision: the command only measures a class (the dry run) unless the owner
names it with `--apply --class <name>`. A class names its table, its reason and a predicate that a second run finds
empty (idempotent), and it never touches a row outside its predicate.

**The archive classes follow the owner's decision of 2026-12-14** (it replaces the earlier one that dropped the
archives with migration `20261214104832_drop_unneeded_archives`; task 01a2739a retired that drop and restored the
archives with pull request #1182; migration `20261214164822_narrow_archives` narrows the triggers that fill the
archives to the same rule for the rows removed from then on). Delete: checkpoint chunks superseded within the same
session, outbox receipts including `dfx_key_state`, request nonces, metric samples that have a rollup. Keep: the last
checkpoint of each session, attachments, rollups, metric samples without a rollup for 90 days. These classes clean the
rows that already sit in the archives `hub.<table>_removed`; no class deletes attachments or rollups. An archive class
works on whichever schema the hub has: when a table it reads is missing (a hub on which the drop ran before #1182
restored it), it finds and removes nothing and says why (`blocked`).

The archives and `hub.row_history` (migrations `20261210092541_removed_archives`, `20261210092540_row_history`) are
append-only tables whose trigger `<table>_no_change` refuses every UPDATE and DELETE, for every role (ENABLE ALWAYS).
Each batch runs as the owner in one transaction: `ALTER TABLE ... DISABLE TRIGGER <table>_no_change`, the delete,
`ALTER TABLE ... ENABLE ALWAYS TRIGGER <table>_no_change`, commit (an archive without that trigger is deleted from
directly). DDL is transactional in PostgreSQL, so a batch that fails anywhere rolls the disabling back with the delete;
after every batch, failed or not, the trigger's state is read from `pg_trigger` and must be `A` (enabled always) -
otherwise it is enabled again and the run stops (`TriggerNotRestored`). `ALTER TABLE ... TRIGGER` holds a SHARE ROW
EXCLUSIVE lock on the table until the commit: the hub's own moves into that archive (and, for `row_history`, every kept
update of a table with a `hub.keep_row()` trigger) wait for the batch. The batches are therefore short (`CHUNK_BATCH`
caps the chunk rows of up to 2 MB) and the lock is awaited at most `lock_timeout_ms`; a busy table is skipped and
reported (`LockNotAvailable`), never queued behind.

`bytes` of a class is the sum of `pg_column_size` of every column of the rows it removes: the stored bytes (compressed
and TOASTed values at their stored size, without the tuple headers), read without fetching TOAST. The two event
classes report the dry run that way too; their apply reports the sealed bytes the database functions account for in
`hub.event_pruned` (`agent_hub.storage.terminal`).

The classes, in the order a run takes them:

- `checkpoint-superseded`: the archived chunks (`context_chunk_removed`) of a complete context checkpoint
  (`context_object_removed`, kind `context`, not live any more) when a newer complete context checkpoint of the same
  session exists, live or archived (object IDs are UUIDv7 chosen by the session's device, ADR-072): the owner's
  "superseded within the same session". The newest checkpoint of each session is never taken. The owner's wording
  sets no further condition, so the class takes such a checkpoint whatever conversation it held (a `/clear` or a
  resume under a new ID within the session) and also when it was sealed before 2026-12-12. The object's row stays.
- `receipt-archive`: every archived outbox receipt (`outbox_receipt_removed`), `dfx_key_state` included.
- `nonce-archive`: every archived request nonce (`request_nonce_removed`); the replay check reads the live table only.
- `sample-archive`: archived raw samples (`metric_sample_removed`) that the rollup of their 5-minute bucket live when
  they were pruned took in (the first one archived at or after the sample, else the live one; `folded`): samples that
  count for a rollup (`agent_hub.monitoring.rollup.RAN`) and were received no later than that rollup's
  `received_through`, the newest `received_at` the rollup pass took in (migration `20261214164822_narrow_archives`).
  A rollup whose `received_through` is later than the sample's `removed_at` less `LATE_COMMIT_SECONDS` was built after
  the sample was pruned, in the pruning pass itself, or by a pass that committed while the pruning pass waited for the
  cursor's lock; in each case it took in no archived sample.
  A sample received after its bucket's rollup became final (also after a stalled pass) is not taken in. A rollup
  written before that column has none: whether it took a sample in is not known, so its samples are not in this class.
- `sample-unrolled-expired`: archived raw samples no rollup took in as `sample-archive` knows it, taken more than
  `UNROLLED_KEEP` (90 days) ago - also those of a rollup without `received_through`, so archived samples whose rollup
  predates that column stay up to 90 days. The owner's "metric samples without a rollup for 90 days" is read as a
  retention: they are kept 90 days, then they go.
- `history-queue-jitter`: versions of `device_vm_queue` in `row_history` that changed nothing but the entries' `since`
  by less than `SINCE_JITTER` (the lag of a runner before task 01a2699c, `agent_hub.outbox.handlers_metrics`).
- `history-capacity-measured`: versions of `device` in `row_history` whose `capacity` differs from the next kept version
  only in the measured `vm_memory_used_mib` and `vm_slots_free`.
- `browser-pictures`: every stored `browser.action` event, through `hub.prune_browser` (accounted in `event_pruned`).
  Before 2026-12-12 an entry carried a JPEG of the page; the hub cannot tell the sealed entries apart, so the class
  removes the text-only entries after that day too.
- `terminal`: every stored `session.terminal` event, through `hub.prune_terminal` (rule E-46).
- `event-contents-2026-12`: the stored `session.tool`, `operation.result`, `workvm.run` and `session.file` events of
  before 2026-12-14 above 8192 sealed bytes (the reading of today's cap), of every task, through
  `hub.prune_event_contents`, each with its placeholder in `hub.event_removed` (the owner's decision of 2026-12-15,
  `agent_hub.storage.contents`). Its dry run adds the rows and the sealed bytes per kind (`kinds`), the bytes its apply
  reports.

**The classes of the stored legacy follow the owner's decision of 2026-12-15** („mach es selbst“, an exception to E-66
for what the hub stored before its bounds; ADR-111, second addendum 2026-12-15). They remove what readers still load
from the live table `hub.context_object` and what its archive keeps of it, never an event or an audit row:

- `checkpoint-oversized`: a live complete context checkpoint larger than `OVERSIZED` (the default bound
  `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB, decided on 2026-12-08, the production hub's limit from that day and the
  hub's default since the release of 2026-12-10, #797) and sealed (`completed_at`) before `OVERSIZED_SEALED_BEFORE`,
  2026-12-11T00:00Z, of a task that is closed or failed. Such a checkpoint was sealed up to 2026-12-10, with Claude
  Code's `file-history` or a workspace (ADR-111 addenda 2026-12-08 and 2026-12-12; the measurement of the second
  addendum 2026-12-15); the seal time keeps every later checkpoint, also on a hub with a higher configured bound or
  after a change of the default. A reopened task then starts from its messages (`context_missing`, ADR-072 section 7),
  as after the 30 days of `AGENT_HUB_CONTEXT_CLOSED_DAYS`.
- `checkpoint-oversized-idle`: the same for a task that is idle (no session works on it): its next prompt starts from
  the task's messages instead of the conversation. A class of its own, so that the owner decides it apart.
- `log-stored`: a live log (`kind = 'log'`) of a task that no session works on (closed, failed or idle), taken
  (`created_at`) before `LOG_CREATED_BEFORE`, 2026-12-13T00:00Z. The hub takes no log since 2026-12-12 (ADR-080
  addendum), so every stored one is from before and the cutoff is only a safety net; the full output of a test run or
  a work VM job is then no longer readable, its event (`test.run`, `workvm.run`) stays. A `workvm.run` event stored
  before 2026-12-14 above 8192 sealed bytes goes with the class `event-contents-2026-12`, which leaves its placeholder
  in `hub.event_removed`; a `test.run` event stays.
- `checkpoint-oversized-archive` and `log-archive`: the archived chunks (`context_chunk_removed`) of such a checkpoint
  (archived complete context object larger than `OVERSIZED`, sealed before the same cutoff) or of a log (taken before
  the same cutoff); the object's row in `context_object_removed` stays. The live classes move what they remove into
  the archives like every removal of the hub (the copy triggers of `20261214164822_narrow_archives`: a log's chunks
  and those of the last checkpoint of a session are copied), so the owner names the archive class with its live class;
  a run takes the live classes first (`CLASSES`).

A live class removes one object per transaction, like the job `storage.context_retention`
(`agent_hub.storage.contexts`): its chunks follow by cascade, the condition is repeated in the delete, and the task's
row is locked for share in it, so a task reopened meanwhile keeps its object. No lock on a table is taken; the archive
classes hold the lock of `context_chunk_removed` for at most `CHUNK_BATCH` chunks, like `checkpoint-superseded`.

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
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_hub.capacity.room import _readable_time
from agent_hub.config import DEFAULT_CONTEXT_MAX_OBJECT_BYTES
from agent_hub.monitoring.rollup import BUCKET_SECONDS, LATE_COMMIT_SECONDS, ran
from agent_hub.outbox.handlers_metrics import SINCE_JITTER
from agent_hub.storage import contents, terminal
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
DEFAULT_LOCK_TIMEOUT_MS = 2000
UNROLLED_KEEP = timedelta(days=90)
"""How long an archived raw sample no rollup took in is kept (the owner's decision of 2026-12-14, read as a
retention)."""
CHUNK_BATCH = 20
"""Chunk rows per batch at most, whatever `--batch` says: 20 rows of up to 2 MB, about 20,000 TOAST rows deleted while
the archive is locked."""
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


def exists(connection: Connection, table: str) -> bool:
    """Whether `hub.<table>` exists (an archive may be dropped, `20261214104832_drop_unneeded_archives`)."""
    row = connection.execute("SELECT pg_catalog.to_regclass(%s) IS NOT NULL", (f"hub.{table}",)).fetchone()
    assert row is not None  # one row always
    return bool(row[0])


def guarded(connection: Connection, table: str) -> bool:
    """Whether `hub.<table>` has its refuse-change trigger `<table>_no_change`."""
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger WHERE tgrelid = %s::regclass AND tgname = %s)",
        (f"hub.{table}", guard(table)),
    ).fetchone()
    assert row is not None  # one row always
    return bool(row[0])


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
    refused: bool = True,
) -> list[tuple[Any, ...]]:
    """One batch on an append-only keep table (module docstring): the rows `delete` returns. `refused` False: the
    table has no refuse-change trigger, the delete needs no lifting."""
    hub_table = sql.Identifier("hub", table)
    trigger = sql.Identifier(guard(table))
    try:
        with connection.transaction():
            timeout = f"{batches.lock_timeout_ms}ms"
            connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (timeout,))
            started = time.monotonic()
            if refused:
                connection.execute(sql.SQL(DISABLE).format(hub_table, trigger))
            rows: list[tuple[Any, ...]] = list(connection.execute(delete, params).fetchall())
            batches.fault(name)
            if refused:
                connection.execute(sql.SQL(ENABLE).format(hub_table, trigger))
        batches.timings.append(time.monotonic() - started)
        batches.sizes.append(len(rows))
    finally:
        if refused:
            restore(connection, table)
        elif connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            connection.rollback()
    return rows


@dataclass(frozen=True)
class Class(ABC):
    """One class of rows that are no real data (module docstring); each kind of class says how it finds and
    removes."""

    name: str
    table: str
    reason: str

    def blocked(self, connection: Connection) -> str | None:
        """Why the class cannot run on this schema (it then finds and removes nothing), None when it can."""
        return None

    def by_kind(self, connection: Connection) -> dict[str, Pruned] | None:
        """What the class would remove now per event kind, for a class that names several (the dry run's `kinds`);
        None for the others."""
        return None

    @abstractmethod
    def found(self, connection: Connection, now: datetime) -> Pruned:
        """What the class would remove now: rows and bytes (the dry run, read only)."""

    @abstractmethod
    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        """Remove what the class names, batch by batch (owner role); rows and bytes removed."""


@dataclass(frozen=True)
class ArchiveClass(Class):
    """Rows of an archive `hub.<table>_removed` that match `where` (an SQL condition on the row `t`; `%(now)s` is the
    hub clock). `variants` gives conditions for schemas with more tables: `(table, condition)`, the first whose table
    exists wins (the archive of the rollups, when it exists, also counts as a rollup)."""

    where: str = "true"
    reads: tuple[str, ...] = ()
    """Further tables the condition reads, besides `table`: missing ones block the class."""
    variants: tuple[tuple[str, str], ...] = ()
    max_batch: int = 100_000
    """At most this many rows per batch whatever `--batch` says (`CHUNK_BATCH` for the chunk rows)."""

    def blocked(self, connection: Connection) -> str | None:
        missing = [f"hub.{table}" for table in (self.table, *self.reads) if not exists(connection, table)]
        if not missing:
            return None
        return (
            f"finds nothing: {', '.join(missing)} does not exist on this hub (dropped by"
            " 20261214104832_drop_unneeded_archives; #1182 restores it with 20261214151831_restore_archives)"
        )

    def condition(self, connection: Connection) -> sql.SQL:
        for table, where in self.variants:
            if exists(connection, table):
                return sql.SQL(where)
        return sql.SQL(self.where)

    def found(self, connection: Connection, now: datetime) -> Pruned:
        if self.blocked(connection):
            return Pruned()
        query = sql.SQL("SELECT count(*), COALESCE(sum({}), 0) FROM {} t WHERE {}").format(
            size_of(connection, self.table, "t"), sql.Identifier("hub", self.table), self.condition(connection)
        )
        row = connection.execute(query, {"now": now}).fetchone()
        assert row is not None  # an aggregate returns one row
        return Pruned(int(row[0]), int(row[1]))

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        """The keys of the class are read once, in one snapshot and one set-based scan (as the dry run counts them),
        through a server-side cursor on one connection; the other connection deletes them batch by batch, in the order
        of removal (`removed_seq`), each batch only by its keys. The rows of an archive never change and what a class
        names does not depend on the rows any class removes, so a key found stays one to remove; a key gone meanwhile is
        simply not counted. (Searching each batch anew under its lock cost about 10 s a batch on 50,000 chunks.)"""
        batch = min(batches.batch, self.max_batch)
        total = Pruned()
        table = sql.Identifier("hub", self.table)
        with pool.connection() as reader, pool.connection() as writer:
            if self.blocked(writer):
                writer.commit()
                return total
            size = size_of(writer, self.table, "t")
            refused = guarded(writer, self.table)
            search = sql.SQL("SELECT t.removed_seq FROM {} t WHERE {} ORDER BY t.removed_seq").format(
                table, self.condition(writer)
            )
            writer.commit()
            delete = sql.SQL("DELETE FROM {} t WHERE t.removed_seq = ANY(%(keys)s) RETURNING {}").format(table, size)

            def remove_keys(keys: list[int]) -> Pruned:
                rows = delete_batch(
                    writer, self.table, delete, {"keys": keys}, batches=batches, name=self.name, refused=refused
                )
                return Pruned(len(rows), sum(int(row[0]) for row in rows))

            with reader.transaction(), reader.cursor(name=f"storage_cleanup_{self.table}") as cursor:
                reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.itersize = 10_000
                cursor.execute(search, {"now": now})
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
"""`vm_slots_free` stands only in versions kept from before contracts/changes/VM-SLOTS.md; the hub stores it no more."""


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


@dataclass(frozen=True)
class LiveObjectClass(Class):
    """Live objects of `hub.context_object` (the row `o`) that match `where`, a condition with a placeholder `{lock}`
    for the share lock on the task's row in the delete (module docstring, the legacy classes). `rows` counts objects,
    `bytes` the stored bytes of each object's row and its chunks."""

    where: str = "false"

    def condition(self, *, lock: bool) -> sql.Composable:
        """`where`, with the share lock on the task's row for the delete."""
        return sql.SQL(self.where.format(lock=" FOR SHARE" if lock else ""))

    def stored(self, connection: Connection) -> sql.Composed:
        """The stored bytes of the object `o` and its chunks (read without fetching TOAST)."""
        return sql.SQL("({} + COALESCE((SELECT sum({}) FROM hub.context_chunk c WHERE c.object_id = o.id), 0))").format(
            size_of(connection, "context_object", "o"), size_of(connection, "context_chunk", "c")
        )

    def found(self, connection: Connection, now: datetime) -> Pruned:
        query = sql.SQL("SELECT count(*), COALESCE(sum({}), 0)::bigint FROM hub.context_object o WHERE {}").format(
            self.stored(connection), self.condition(lock=False)
        )
        row = connection.execute(query).fetchone()
        assert row is not None  # an aggregate returns one row
        return Pruned(int(row[0]), int(row[1]))

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        """The objects found in one read, then one transaction each (no table lock; the row locks of the object, its
        chunks and its task's row), the condition repeated; a pause after every `batches.batch` objects."""
        total = Pruned()
        with pool.connection() as connection:
            search = sql.SQL("SELECT o.id FROM hub.context_object o WHERE {} ORDER BY o.id").format(
                self.condition(lock=False)
            )
            found = [row[0] for row in connection.execute(search).fetchall()]
            delete = sql.SQL(
                "WITH stored AS (SELECT {} AS bytes FROM hub.context_object o WHERE o.id = %(id)s)"
                " DELETE FROM hub.context_object o WHERE o.id = %(id)s AND {} RETURNING (SELECT bytes FROM stored)"
            ).format(self.stored(connection), self.condition(lock=True))
            connection.commit()
            for index, object_id in enumerate(found):
                if index and index % batches.batch == 0:
                    batches.pause()
                started = time.monotonic()
                with connection.transaction():
                    timeout = f"{batches.lock_timeout_ms}ms"
                    connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (timeout,))
                    row = connection.execute(delete, {"id": object_id}).fetchone()
                    batches.fault(self.name)
                batches.timings.append(time.monotonic() - started)
                batches.sizes.append(0 if row is None else 1)
                if row is not None:
                    total += Pruned(1, int(row[0]))
        return total


OVERSIZED = DEFAULT_CONTEXT_MAX_OBJECT_BYTES
"""The size above which a stored checkpoint is legacy: the bound of a checkpoint decided on 2026-12-08, the production
hub's limit from that day and the hub's default since the release of 2026-12-10 (#797)."""
OVERSIZED_SEALED_BEFORE = "2026-12-11T00:00:00+00:00"
"""A checkpoint is legacy only when it was sealed (`completed_at`) before this moment: the measured oversized
checkpoints were sealed up to 2026-12-10, so a later one - on a hub with a higher configured bound, or after a change
of the default - is never taken."""
LOG_CREATED_BEFORE = "2026-12-13T00:00:00+00:00"
"""A log is legacy only when the hub took it (`created_at`) before this moment, the day after the hub stopped taking
logs (2026-12-12): a safety net, since no later log can exist."""
_TASK_IN = "EXISTS (SELECT 1 FROM hub.task k WHERE k.id = o.task_id AND k.state IN ({states}){{lock}})"
_LIVE_OVERSIZED = (
    f"o.kind = 'context' AND o.state = 'complete' AND o.size > {OVERSIZED}"
    f" AND o.completed_at < '{OVERSIZED_SEALED_BEFORE}'::timestamptz AND "
)
_LIVE_LOG = f"o.kind = 'log' AND o.state = 'complete' AND o.created_at < '{LOG_CREATED_BEFORE}'::timestamptz AND "
_ARCHIVED = (
    "EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = t.object_id AND {which}"
    " AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = r.id))"
)
OVERSIZED_ARCHIVED = _ARCHIVED.format(
    which=f"r.kind = 'context' AND r.state = 'complete' AND r.size > {OVERSIZED}"
    f" AND r.completed_at < '{OVERSIZED_SEALED_BEFORE}'::timestamptz"
)
"""The archived chunk `t` belongs to an archived complete checkpoint larger than `OVERSIZED`, sealed before
`OVERSIZED_SEALED_BEFORE`, that is not live again."""
LOG_ARCHIVED = _ARCHIVED.format(which=f"r.kind = 'log' AND r.created_at < '{LOG_CREATED_BEFORE}'::timestamptz")
"""The archived chunk `t` belongs to an archived log taken before `LOG_CREATED_BEFORE` that is not live again."""
_SAME_SESSION = " n.session_id = r.session_id AND n.kind = 'context' AND n.state = 'complete' AND n.id > r.id"
SUPERSEDED = (
    "EXISTS (SELECT 1 FROM hub.context_object_removed r WHERE r.id = t.object_id AND r.kind = 'context'"
    " AND r.state = 'complete'"
    " AND NOT EXISTS (SELECT 1 FROM hub.context_object o WHERE o.id = r.id)"
    f" AND (EXISTS (SELECT 1 FROM hub.context_object n WHERE n.task_id = r.task_id AND{_SAME_SESSION})"
    f" OR EXISTS (SELECT 1 FROM hub.context_object_removed n WHERE{_SAME_SESSION})))"
)
"""The archived chunk `t` belongs to a checkpoint superseded within its session (module docstring); the same predicate
as the chunk trigger of migration `20261214164822_narrow_archives`, there inverted. A live successor is looked up by
task, session and ID (index `context_object_task`): a session's objects all carry the session's one task."""
BUCKET = f"to_timestamp(floor(extract(epoch FROM t.ts) / {BUCKET_SECONDS}) * {BUCKET_SECONDS})"


_SAME_BUCKET = f"r.entity_kind = t.entity_kind AND r.entity_id = t.entity_id AND r.ts = {BUCKET}"
_BUILT_BEFORE = f"r.received_through <= t.removed_at - make_interval(secs => {LATE_COMMIT_SECONDS})"
"""The rollup `r` ends at or below the sample `t`'s `removed_at` less the late-commit bound. A rollup a later pass
writes is built from the samples live then and never took `t` in; its `received_through` is the earlier of that pass's
start (`rollup.STARTED`) minus `LATE_COMMIT_SECONDS` and the newest `received_at` of the counted samples it took in.
That start is read once the pass holds the cursor's lock, so it is later than the cursor the pass before it left,
whatever order PostgreSQL handed the lock in, and that cursor is the pruning pass's start or later, which is later than
`t.removed_at` (unless the database's clock stepped back). Only a counted
sample (`rollup.ran`) received since that cursor less `LATE_COMMIT_SECONDS` touches a bucket (`rollup.TOUCHED`), so
both terms are later than the bound (#1279). A rollup a pass committed before the pruning pass's transaction began
ends at that pass's start minus `LATE_COMMIT_SECONDS` at the latest, below the bound; one the pruning pass writes
itself (or a pass that committed while the pruning pass waited for the cursor's lock) may end above it, but the
trigger judged the sample against that rollup at its delete and copied it only when the rollup did not take it in."""
_LIVE_TOOK_IN = (
    f"EXISTS (SELECT 1 FROM hub.metric_rollup r WHERE {_SAME_BUCKET}"
    f" AND r.received_through IS NOT NULL AND t.received_at <= r.received_through AND {_BUILT_BEFORE})"
)
_PRUNED_WITH = (
    f"(SELECT COALESCE(t.received_at <= r.received_through AND {_BUILT_BEFORE}, false)"
    f" FROM hub.metric_rollup_removed r WHERE {_SAME_BUCKET} AND r.removed_at >= t.removed_at"
    " ORDER BY r.removed_at, r.removed_seq LIMIT 1)"
)
"""Whether the rollup that was live when the archived sample `t` was pruned took it in: the first rollup of its bucket
removed at or after the sample (NULL when none is archived yet); False for a rollup without `received_through` and for
one that ends above the bound of `_BUILT_BEFORE`."""


def folded(rollups: tuple[str, ...]) -> str:
    """The archived raw sample `t` was taken into the rollup of its bucket: it counts for a rollup (`rollup.ran`), and
    a rollup `r` of its bucket has `t.received_at <= r.received_through <= t.removed_at - LATE_COMMIT_SECONDS`
    (`_BUILT_BEFORE`), where `r` is the first rollup of the bucket archived at or after `t` (`_PRUNED_WITH`, with the
    archive of rollups in `rollups`) and, when none is archived, the live one (`_LIVE_TOOK_IN`).
    A bucket can have a second rollup over its life (the pass prunes rollups after 90 days, and builds a rollup for a
    later sample of a bucket that had none or whose rollup was pruned, whose `ts` the device chooses); such a rollup was
    built after `t` was pruned and fails the upper bound, because only a counted sample received after the prune makes
    the pass build it (`_BUILT_BEFORE`).
    The trigger of migration `20261214164822_narrow_archives` judges the same sample at its delete against the rollup
    live then. A rollup without `received_through` (written before that column) counts as not known: its samples are
    not taken here, `unrolled_expired` takes them."""
    if "metric_rollup_removed" not in rollups:
        return f"({ran('t')} AND {_LIVE_TOOK_IN})"
    return f"({ran('t')} AND COALESCE({_PRUNED_WITH}, {_LIVE_TOOK_IN}))"


def unrolled_expired(rollups: tuple[str, ...]) -> str:
    """The raw sample `t` was taken into no rollup as `folded` knows it (also: its rollup has no `received_through`) and
    was taken more than `UNROLLED_KEEP` before the hub clock."""
    days = UNROLLED_KEEP.days
    return f"t.ts < %(now)s - make_interval(days => {days}) AND NOT COALESCE({folded(rollups)}, false)"


# --- the event contents of before 2026-12-14 (the owner's decision of 2026-12-15, `agent_hub.storage.contents`) ---


@dataclass(frozen=True)
class ContentClass(Class):
    """The stored events of `contents.KINDS` of before `contents.CUTOFF` above `contents.CAP_BYTES`, removed through
    `hub.prune_event_contents` with a placeholder each; rows and sealed bytes, in the dry run per kind too."""

    def by_kind(self, connection: Connection) -> dict[str, Pruned]:
        return contents.by_kind(connection)

    def found(self, connection: Connection, now: datetime) -> Pruned:
        """Rows and stored bytes of every column (`size_of`, as the other event classes); `by_kind` gives the sealed
        bytes the apply accounts."""
        query = sql.SQL("SELECT count(*), COALESCE(sum({}), 0) ").format(size_of(connection, "event", "e")) + sql.SQL(
            contents.FROM + contents.RULE
        )
        row = connection.execute(query, contents.params()).fetchone()
        assert row is not None  # an aggregate returns one row
        return Pruned(int(row[0]), int(row[1]))

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        return contents.prune_all(pool, now, batches.batch, pause=batches.pause)


CONTENT_CLASSES: tuple[Class, ...] = (
    ContentClass(
        contents.NAME,
        "event",
        "the stored tool, operation result, run and file events (session.tool, operation.result, workvm.run,"
        " session.file) of before 2026-12-14 whose sealed content is above 8192 bytes (the reading of today's cap), of"
        " every task; each leaves a placeholder in event_removed, accounted in event_pruned (owner's decision of"
        " 2026-12-15)",
    ),
)


LIVE_ROLLUPS = ("metric_rollup",)
ALL_ROLLUPS = ("metric_rollup", "metric_rollup_removed")

CLASSES: tuple[Class, ...] = (
    ArchiveClass(
        "checkpoint-superseded",
        "context_chunk_removed",
        "the chunks of a checkpoint superseded within the same session (a newer complete checkpoint of that session"
        " exists, live or archived); the newest checkpoint of each session always stays, the object's row stays",
        SUPERSEDED,
        reads=("context_object_removed",),
        max_batch=CHUNK_BATCH,
    ),
    ArchiveClass(
        "receipt-archive",
        "outbox_receipt_removed",
        "an archived outbox receipt, dfx_key_state included; the resend check reads the live table only",
    ),
    ArchiveClass(
        "nonce-archive",
        "request_nonce_removed",
        "an archived request nonce; the replay check reads the live table only",
    ),
    ArchiveClass(
        "sample-archive",
        "metric_sample_removed",
        "an archived raw sample that the rollup of its 5-minute bucket took in; the rollup stays",
        folded(LIVE_ROLLUPS),
        variants=(("metric_rollup_removed", folded(ALL_ROLLUPS)),),
    ),
    ArchiveClass(
        "sample-unrolled-expired",
        "metric_sample_removed",
        "an archived raw sample no rollup took in, older than 90 days (the owner's 'without a rollup for 90 days' read"
        " as a retention)",
        unrolled_expired(LIVE_ROLLUPS),
        variants=(("metric_rollup_removed", unrolled_expired(ALL_ROLLUPS)),),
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
    *CONTENT_CLASSES,
    LiveObjectClass(
        "checkpoint-oversized",
        "context_object",
        "a live context checkpoint above 32 MiB, sealed before 2026-12-11, of a closed or failed task; a reopened task"
        " starts from its messages (context_missing); its chunks move to the archive (checkpoint-oversized-archive)",
        _LIVE_OVERSIZED + _TASK_IN.format(states="'closed', 'failed'"),
    ),
    LiveObjectClass(
        "checkpoint-oversized-idle",
        "context_object",
        "a live context checkpoint above 32 MiB, sealed before 2026-12-11, of an idle task; its next prompt starts from"
        " the task's messages (context_missing); its chunks move to the archive (checkpoint-oversized-archive)",
        _LIVE_OVERSIZED + _TASK_IN.format(states="'idle'"),
    ),
    LiveObjectClass(
        "log-stored",
        "context_object",
        "a stored log of a test run or work VM job, taken before 2026-12-13 (the hub takes none since 2026-12-12), of a"
        " task no session works on; the run's event stays; its chunks move to the archive (log-archive). A workvm.run"
        " event of before 2026-12-14 above 8192 sealed bytes goes with event-contents-2026-12, which leaves a"
        " placeholder",
        _LIVE_LOG + _TASK_IN.format(states="'closed', 'failed', 'idle'"),
    ),
    ArchiveClass(
        "checkpoint-oversized-archive",
        "context_chunk_removed",
        "the archived chunks of a context checkpoint above 32 MiB, sealed before 2026-12-11; the object's row stays",
        OVERSIZED_ARCHIVED,
        reads=("context_object_removed",),
        max_batch=CHUNK_BATCH,
    ),
    ArchiveClass(
        "log-archive",
        "context_chunk_removed",
        "the archived chunks of a log of a test run or work VM job, taken before 2026-12-13 (the hub takes none since"
        " 2026-12-12); the object's row stays",
        LOG_ARCHIVED,
        reads=("context_object_removed",),
        max_batch=CHUNK_BATCH,
    ),
)
NAMES = tuple(found.name for found in CLASSES)
BY_NAME = {found.name: found for found in CLASSES}
