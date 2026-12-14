"""The named classes of `agent-hub storage-cleanup`: rows that are no real data, each with its reason (task 01a2699c).

Rule E-66 (KONZEPT): the hub does not delete; E-67 allows the operator to clean up by hand. Every class here is such a
manual step, and each one is the owner's decision: the command only measures a class (the dry run) unless the owner
names it with `--apply --class <name>`. A class names its table, its reason and a predicate that a second run finds
empty (idempotent), and it never touches a row outside its predicate.

The archives of the chunks, receipts, samples, rollups and nonces have no class: the owner's decision of 2026-12-14
dropped them (migration `20261214104832_drop_unneeded_archives`, `agent_hub.storage.history.DELETED`), and their
retention jobs delete without a copy again.

The history classes delete from `hub.row_history` (migration `20261210092540_row_history`), an append-only table whose
trigger `row_history_no_change` refuses every UPDATE and DELETE, for every role (ENABLE ALWAYS). Each batch runs as the
owner in one transaction: `ALTER TABLE ... DISABLE TRIGGER row_history_no_change`, the delete, `ALTER TABLE ... ENABLE
ALWAYS TRIGGER row_history_no_change`, commit. DDL is transactional in PostgreSQL, so a batch that fails anywhere rolls
the disabling back with the delete; after every batch, failed or not, the trigger's state is read from `pg_trigger` and
must be `A` (enabled always) - otherwise it is enabled again and the run stops (`TriggerNotRestored`). `ALTER TABLE ...
TRIGGER` holds a SHARE ROW EXCLUSIVE lock on the table until the commit: every kept update of a table with a
`hub.keep_row()` trigger waits for the batch. The lock is awaited at most `lock_timeout_ms`; a busy table is skipped and
reported (`LockNotAvailable`), never queued behind.

`bytes` of a class is the sum of `pg_column_size` of every column of the rows it removes: the stored bytes (compressed
and TOASTed values at their stored size, without the tuple headers), read without fetching TOAST. The two event
classes report the dry run that way too; their apply reports the sealed bytes the database functions account for in
`hub.event_pruned` (`agent_hub.storage.terminal`).

The classes, in the order a run takes them:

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
from datetime import datetime
from typing import Any

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_hub.capacity.room import _readable_time
from agent_hub.outbox.handlers_metrics import SINCE_JITTER
from agent_hub.storage import terminal
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
DEFAULT_LOCK_TIMEOUT_MS = 2000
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

    def found(self, connection: Connection, now: datetime) -> Pruned:
        """What the class would remove now: rows and bytes (the dry run, read only)."""
        raise NotImplementedError

    def remove(self, pool: Pool, now: datetime, batches: Batches) -> Pruned:
        """Remove what the class names, batch by batch (owner role); rows and bytes removed."""
        raise NotImplementedError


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


CLASSES: tuple[Class, ...] = (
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
