"""The read log (03-api.md section 1, 02-data-model.md section 2.9, ADR-063 section 3): every authenticated `GET`
with a `read_resource` is recorded before its answer leaves the hub, and repeats are counted instead of listed. The
rows the request pipeline writes for writes (`agent_hub.http.writelog`) go through the same windows.

A **read key** is everything an audit row of a read says except its time - action, result, actor kind and ID, agent,
device, organization, workgroup, task, session, target and detail - plus a fingerprint of the query (`query_key`), so
reading many pages or filters is many rows. A polled feed's position parameters (the route's `read_cursor`: `after`,
`cursor`; never `before`, which pages back through history) are left out of the fingerprint: a reader polling one feed
with a moving position repeats one key (ADR-063 section 3, addendum of 2026-12-14). `GET /v1/device/pull` leaves out
every parameter but `task`: the row never names a query, so its pulls of one window were rows that said the same
(ADR-3022). The first read of a key opens a
window and is stored at once (`ReadLog.admit`, a worker thread of the request;
the request pipeline answers `503 unavailable` when that fails, so no read leaves without its committed row). The
window of a read (`read.*`) with the result `ok` lasts `read_window` seconds, in the hub one hour
(`READ_COUNT_SECONDS`), so a page that polls leaves one row and one count per hour; the window of every other row, of a
refused read, and of a read whose first row commits
without waiting for the disk, lasts `window` seconds (300, `READ_WINDOW_SECONDS`; `ReadLog._length`). A read's
first row is appended to the chain at once when the global audit lock is free; while another transaction holds it, the
row waits in `hub.audit_read_wait` for its place (`agent_hub.audit.readwait`, ADR-063 section 3 amendment of
2026-12-18), so a read never waits for a writer of the chain (ADR-1191). The write log's rows are appended at once as
before, except those of the routes of `readwait.ROUTES`, which wait like a read's (ADR-1191 V51, ML-20). Every further
read of the key inside the window waits until the first row is stored and only counts. When the window ends - the
sweeper runs every `sweep` seconds, `flush` and `stop` end all windows - a key with repeats gets one row
`audit.repeat` with the IDs of the first row and the detail `{action, repeats, first_seq, window_s}`. At most
`max_keys` windows are open: beyond that the oldest are ended early.

Nothing of the read log's background work waits for the audit lock (ADR-063 section 3 amendment of 2026-12-19,
ADR-1191 sections 2 and 3): it takes the lock only with `pg_try_advisory_xact_lock`, which answers at once, and holds
it for at most `readwait.BATCH` rows in one insert, so it holds up a writer of the chain by no more than that. A sweep
appends the waiting rows first (`readwait.chain_all`: pass after pass while the lock is free) and so learns the
`first_seq` of a waiting window. Then it writes the repeat rows of the ended windows (`_write_repeats`): appended to
the chain while the lock is free, else stored in `hub.audit_read_wait` to wait for their place like the first rows
(`readwait.store_repeats`; a repeat of a window whose first row waits names that row's waiting `id`). So a window ends
once its first row is recorded, no ended window stays in memory after a sweep, and the windows in memory stay bounded
by `max_keys` whatever the lock's queue does. A stop's final flush (`flush(final=True)`) does the same for every
window: every repeat count is committed before the stop ends, in the chain or waiting for its place. While writers
keep the lock's queue from ever being empty, the waiting rows reach the chain only once it empties; they are never
lost and counted in `GET /v1/orgs/{org}/audit/verify` (`reads_waiting`).

A sweep also writes the rows of the accepted pieces of uploads whose window is over (`agent_hub.audit.pieces`,
`_write_pieces`); their positions are committed with each piece and never only in a process's memory. While a sweep
fails, `reads_waiting` counts these windows too (`agent_hub.audit.pieces.unwritten`).

Nothing is dropped; a process that is killed (not stopped) loses the repeat counts of its open windows, never the
first row of a key, and a stop loses only those of a window whose first row was still being written, which it names
in the log (`unplaced`). The reads a runner reports through its outbox count in a window whose first row waits like
in any other (`_recorded`).

**A read whose answer holds no figure** (ADR-063 section 3 as amended on 2026-12-28, PR-3672): a route may say so for
its request (`Deferred` in the scope under `DEFERRED_KEY`) - the first answer of an order of the summary or of the
hours, which names the order and no figure, and an answer of an order whose own reads are on the disk already. For an
answer with one of its statuses the first row of the key commits without waiting for the disk (`synchronous_commit`
off for that transaction only, as `agent_hub.http.nonces` does), and the request learns what only that row is
(`Stored`: in the chain its `seq` and `hash`, while it waits its waiting `id`, time and actor; a repeat learns the one
of its window's first row). A crash of the database before the log is on the disk loses such a row, and the database
then gives its `seq` or its `id` to another row; the identity tells the two apart. The order hands out its figures only
once a thread outside every request found every such row of it and committed that finding with a commit that waits for
the disk (`agent_hub.subscriptions.orders`), so no figure leaves before its read is durable, and no request waits for
the disk. The same thread confirms the rows of such reads that order nothing (`orders.unordered`: a fetch, a page told
to repeat its read, a request that takes a failure). Where it finds a row missing, it drops the windows of that row
(`forget`): the next read of the key stores a row of its own instead of counting as a repeat of the lost one, and no
`audit.repeat` row names a position another row took; the transaction that writes the repeat rows checks that too, so
it holds also before the thread looked, on every path (`ReadLog._lost`, PR-3797). The `429` that tells a client which
names no order to repeat its read records the result `ok` (`Deferred.accepted`). Such reads have windows of their own
(`_key`): a read of
the same key that holds figures never counts as a repeat of a row that may not be on the disk yet. Every other read
commits as before.

The reads a runner reports through its outbox (`read.session.<tool>`, `agent_hub.outbox.handlers_audit`) go through
the same windows: the push appends the first row of a key in its own transaction, and after its commit opens the
window (`opened`) or counts the read in the window that was open (`repeat_window`, `count`).

Placement: most reads name only a task, a session, an operation or an event scope (`/v1/tasks/{task}/operations`,
`/v1/operations/{id}`, `/v1/scopes/{scope}/events?task=`), but the organization's audit view lists rows by `org_id`
(03-api.md section 4.11). Before a successful read (`ok`: the reader holds the right, so the resource is one of an
organization it may read) is written, its missing organization, workgroup, task and session are taken from the hub's
row of the most specific ID it names (session, else task, else workgroup, else the operation or the event scope of
the target: a workgroup or an organization). A row is left as it is when it was refused, when the hub does not know
the ID, or when an ID the request named contradicts the hub's row (e.g. an audit filter of one organization naming
another organization's session), so a read never carries another organization's IDs it did not name itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.audit import pieces, readwait
from agent_hub.audit.chain import (
    AuditRow,
    StoredAudit,
    append_audit,
    prepare,
    try_append_audits,
    validate_row,
)
from agent_hub.audit.placement import named_ids, place, target
from agent_hub.auth.keys import Principal
from agent_hub.clock import Clock, system_clock
from agent_hub.db.pool import transaction
from agent_hub.http import timing

DEFERRED_KEY = "agent_hub.read_deferred"
"""The scope key of a request's `Deferred`, set by its route."""
NO_WAIT = "SELECT pg_catalog.set_config('synchronous_commit', 'off', true)"
"""The commit of this transaction alone does not wait for the disk (module docstring, "A read whose answer holds no
figure")."""


@dataclass(frozen=True)
class Stored:
    """What only one stored first row is (module docstring, "A read whose answer holds no figure"): appended to the
    chain, its `seq` and its `hash`, which names its content and the row before it; waiting for its place, its `id` in
    `hub.audit_read_wait` with its time and its actor, which rows are never deleted from and which a pass only marks as
    appended (`agent_hub.audit.readwait`)."""

    seq: int | None = None
    hash: str | None = None
    waiting: int | None = None
    at: datetime | None = None
    actor: UUID | None = None


PRESENT = (
    "SELECT true, r.n FROM unnest(%s::bigint[], %s::text[]) WITH ORDINALITY AS r(seq, hash, n)"
    " JOIN hub.audit a ON a.seq = r.seq AND a.hash = r.hash"
    " UNION ALL SELECT false, r.n FROM unnest(%s::bigint[], %s::timestamptz[], %s::uuid[]) WITH ORDINALITY"
    " AS r(id, at, actor, n) JOIN hub.audit_read_wait w"
    " ON w.id = r.id AND w.at = r.at AND w.actor_id IS NOT DISTINCT FROM r.actor"
)
"""The rows of a list of `Stored` that are there, each by its place in its list (`present`): one statement by the
primary keys of both tables, which matches the whole identity of each row."""


def present(connection: Any, rows: Iterable[Stored]) -> set[Stored]:
    """The rows of `rows` the caller's transaction sees (`PRESENT`)."""
    chained = [row for row in rows if row.seq is not None]
    waiting = [row for row in rows if row.seq is None and row.waiting is not None]
    if not chained and not waiting:
        return set()
    found = connection.execute(
        PRESENT,
        (
            [row.seq for row in chained],
            [row.hash for row in chained],
            [row.waiting for row in waiting],
            [row.at for row in waiting],
            [row.actor for row in waiting],
        ),
    ).fetchall()
    return {(chained if in_chain else waiting)[place - 1] for in_chain, place in found}


@dataclass(eq=False)
class Deferred:
    """What a route says of its request's read (module docstring, "A read whose answer holds no figure"): with an answer
    of one of `statuses` it holds no figure, or only figures whose read is on the disk already, so its row may commit
    without waiting for the disk. The pipeline calls `recorded` with the identity of the row once the read is recorded
    so (`Stored`), and else `settle`: `abandoned` runs then, once. `accepted`: the ones of `statuses` whose read the hub
    accepted, so its row records the result `ok` whatever the status: the `429 rate_limited` that tells a client which
    names no order to repeat its request is the answer of a read the hub took and ordered figures for, and its row is
    what makes that order durable (`agent_hub.subscriptions.orders`, PR-3797 finding A). Every other status keeps its
    result (`_result`)."""

    statuses: frozenset[int]
    on_recorded: Callable[[Stored | None], None] | None = None
    on_abandoned: Callable[[], None] | None = None
    settled: bool = False
    accepted: frozenset[int] = frozenset()

    def recorded(self, row: Stored | None) -> None:
        if not self.settled:
            self.settled = True
            if self.on_recorded is not None:
                self.on_recorded(row)

    def settle(self) -> None:
        if not self.settled:
            self.settled = True
            if self.on_abandoned is not None:
                self.on_abandoned()


@dataclass(frozen=True)
class Recorded:
    """A read that is recorded: `row` is what the first row of its window is when that row committed without waiting
    for the disk, else None."""

    row: Stored | None = None


LOG = logging.getLogger("agent_hub.readlog")
READ_WINDOW_SECONDS = 300.0
"""The window of the write log's rows, of the accepted pieces of an upload, of a refused read and of a read whose first
row commits without waiting for the disk (`agent_hub.subscriptions.orders.PENDING_SECONDS` confirms such a row at most
that long)."""
READ_COUNT_SECONDS = 3600.0
"""The window of every other read in the hub: its repeats are counted per hour (ADR-063 section 3, amendment of
2027-01-01)."""
SWEEP_SECONDS = 5.0
MAX_KEYS = 50_000
FIRST_WAIT_SECONDS = 30.0
REPEAT_ACTION = "audit.repeat"
DEFERRABLE = "read."
"""The actions whose first row waits in `hub.audit_read_wait` instead of waiting for the audit lock (the reads; the
write log's `request.write` and `request.refused` are appended as before, except those of the routes of
`agent_hub.audit.readwait.ROUTES`, ADR-1191 V51, ML-20)."""


def _result(status: int) -> str:
    if status < 300:
        return "ok"
    if status in (401, 403, 404):
        return "denied"
    if status >= 500:
        return "failed"
    return "rejected"


def read_row(
    principal: Principal,
    *,
    resource: str,
    status: int,
    path_params: Mapping[str, Any],
    query: Mapping[str, str],
    at: datetime,
    accepted: bool = False,
) -> AuditRow:
    """The audit row of one authenticated read; `accepted`: the result `ok` whatever the status (`Deferred.accepted`).

    The IDs of the organization, workgroup, task and session come from path parameters of those names, else from
    single query parameters of those names, when they are UUIDv7 text. The target is the last path parameter (kind =
    its name, or the resource for `{id}`); the detail is empty (`contracts/audit/read.*.json`).
    """
    ids = named_ids(path_params, query)
    target_kind, target_id = target(path_params, resource)
    device_id = principal.principal_id if principal.kind == "device" else None
    agent_id = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    return AuditRow(
        at=at,
        actor_kind=principal.actor_kind,
        actor_id=principal.principal_id,
        action=f"read.{resource}",
        result="ok" if accepted else _result(status),
        device_id=device_id,
        target_kind=target_kind,
        target_id=target_id,
        org_id=ids["org"],
        wg_id=ids["wg"],
        task_id=ids["task"],
        session_id=ids["session"],
        agent_id=agent_id if isinstance(agent_id, UUID) else None,
    )


Key = tuple[Any, ...]


def query_key(query_string: bytes, positions: Iterable[str] = ()) -> str:
    """A fingerprint of the query (order of the parameters ignored): pages and filters are different reads. The
    parameters in `positions` (the route's `read_cursor`: where a reader stands in a feed) are left out, so the polls
    of one feed by one reader with a moving position are one key (ADR-063 section 3, addendum of 2026-12-14)."""
    if not query_string:
        return ""
    left_out = frozenset(positions)
    pairs = sorted(
        (name, value)
        for name, value in parse_qsl(query_string.decode("latin-1"), keep_blank_values=True)
        if name not in left_out
    )
    if not pairs:
        return ""
    return hashlib.sha256(urlencode(pairs).encode("latin-1")).hexdigest()[:32]


def read_key(row: AuditRow, query: str = "") -> Key:
    """Everything a row says except its time, and the fingerprint of its query (the detail of a read is empty; the one
    of a pipeline row names route, status and code, so different requests never count as repeats of each other)."""
    return (
        query,
        tuple(sorted(row.detail.items())),
        row.action,
        row.result,
        row.actor_kind,
        row.actor_id,
        row.agent_id,
        row.device_id,
        row.org_id,
        row.wg_id,
        row.task_id,
        row.session_id,
        row.target_kind,
        row.target_id,
    )


class ReadNotStored(RuntimeError):
    """The first row of the read's key is not stored (its write failed or did not finish in time)."""


@dataclass
class _Window:
    """The open window of one read key."""

    opened: float
    first: AuditRow
    length: float = READ_WINDOW_SECONDS
    """How long the window lasts, in seconds (`ReadLog._length`)."""
    first_seq: int | None = None
    waiting: int | None = None
    """The `id` of the first row in `hub.audit_read_wait` while it waits for its place in the chain
    (`agent_hub.audit.readwait`); `first_seq` is set once a pass appended it."""
    repeats: int = 0
    failed: bool = False
    stored: threading.Event = field(default_factory=threading.Event)
    lazy: Stored | None = None
    """What the first row is when it committed without waiting for the disk (`Stored`)."""

    def over(self, now: float) -> bool:
        """The window has lasted its length at `now`."""
        return now - self.opened >= self.length


LAZY = "lazy"
"""Marks the key of a read whose row commits without waiting for the disk (`_key`)."""


def _key(row: AuditRow, query: str, lazy: bool) -> Key:
    """The key of a read's window: `read_key`, and for a read whose first row commits without waiting for the disk a key
    of its own (module docstring)."""
    key = read_key(row, query)
    return (LAZY, *key) if lazy else key


def _kept(chunk: list[_Window], gone: list[_Window]) -> list[_Window]:
    """The windows of `chunk` that are not in `gone`, by identity, in their order."""
    dropped = {id(window) for window in gone}
    return [window for window in chunk if id(window) not in dropped]


def _recorded(window: _Window) -> bool:
    """The first row of the window is committed: in the chain (`first_seq`) or waiting for its place (`waiting`)."""
    return window.stored.is_set() and not window.failed and (window.first_seq is not None or window.waiting is not None)


class ReadLog:
    """The read log of one hub process (module docstring)."""

    def __init__(
        self,
        pool: ConnectionPool[psycopg.Connection[Any]],
        *,
        window: float = READ_WINDOW_SECONDS,
        read_window: float | None = None,
        sweep: float = SWEEP_SECONDS,
        max_keys: int = MAX_KEYS,
        first_wait: float = FIRST_WAIT_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Clock = system_clock,
    ) -> None:
        """`read_window`: the length of a read's window (`_length`), `window` when it is not given."""
        self._pool = pool
        self.window = window
        self.read_window = window if read_window is None else read_window
        self.sweep = sweep
        self._max_keys = max_keys
        self._first_wait = first_wait
        self._monotonic = monotonic
        self._clock = clock
        self._lock = threading.Lock()
        # One flush at a time: the final flush of `stop` waits for a write of the sweeper that is still running (its
        # task is cancelled, its thread is not), and writes what that write gave back on failure (HOT-15).
        self._flushing = threading.Lock()
        self._open: OrderedDict[Key, _Window] = OrderedDict()  # in the order the windows opened (`_trim`)
        self._ended: list[_Window] = []  # windows with repeats whose row is not written yet
        self._stored_last: int | None = None
        """The `id` of the newest repeat row this process stored to wait (`_store_repeats`) while it is not known to be
        in the chain: the passes append in `id` order, so once it is, every earlier one is (or is left out for good,
        `readwait._skipped`). While it waits, the sweeps store their repeat rows behind it (`_write_repeats`)."""
        self._task: asyncio.Task[None] | None = None

    def pending(self) -> int:
        """The number of windows whose repeats are not written yet (open or ended)."""
        with self._lock:
            return sum(1 for item in self._open.values() if item.repeats) + len(self._ended)

    def sizes(self) -> tuple[int, int]:
        """The open windows and the ended ones that wait for their repeat rows, for the line `hub.memory` (two
        lengths, read without the lock and without a walk; a figure may be one window behind)."""
        return len(self._open), len(self._ended)

    def _length(self, row: AuditRow, *, lazy: bool = False) -> float:
        """How long the window `row` opens lasts: `read_window` for a read that was answered (`ok`), `window` for every
        other row, a refused read included, and for a read whose row commits without waiting for the disk (`lazy`)."""
        answered = row.action.startswith(DEFERRABLE) and row.result == "ok"
        return self.read_window if answered and not lazy else self.window

    def admit(self, row: AuditRow, query: str = "", *, lazy: bool = False) -> Recorded:
        """Record one read (validated now; `query` is its `query_key`): append the first row of its key, or count a
        repeat once that row is stored. Raises when the read is not recorded (the answer must not leave the hub).
        `lazy`: the first row commits without waiting for the disk (module docstring)."""
        validate_row(row)
        key = _key(row, query, lazy)
        with self._lock:
            now = self._monotonic()  # under the lock: `_open` keeps the order of these times (`_trim`)
            found = self._open.get(key)
            if found is not None and found.over(now):
                self._end(key, found)
                found = None
            if found is None:
                mine = self._open[key] = _Window(opened=now, first=row, length=self._length(row, lazy=lazy))
                self._trim()
            else:
                mine = None
                found.repeats += 1
        if mine is None:
            assert found is not None
            if not found.stored.wait(self._first_wait) or found.failed:
                with self._lock:
                    found.repeats -= 1
                raise ReadNotStored(row.action)
            return Recorded(found.lazy)
        try:
            first, first_seq, waiting, stored = self._store_first(row, lazy=lazy)
        except BaseException:
            with self._lock:
                mine.failed = True
                if self._open.get(key) is mine:
                    del self._open[key]
            mine.stored.set()
            raise
        with self._lock:
            mine.first = first  # placed: the repeats carry exactly the IDs of the first row (review M1)
            mine.first_seq = first_seq
            mine.waiting = waiting
            mine.lazy = stored
        mine.stored.set()
        return Recorded(stored)

    def repeated(self, row: AuditRow, query: str = "", *, lazy: bool = False) -> Recorded | None:
        """Count a read whose key has an open window with its first row stored, from memory alone: the event loop calls
        it, so the many polls of a device take no worker thread for it (ADR-1191). None, with nothing counted, for
        every other read: `admit` records it. `lazy` as for `admit`."""
        validate_row(row)
        key = _key(row, query, lazy)
        now = self._monotonic()
        with self._lock:
            found = self._open.get(key)
            if found is None or not _recorded(found) or found.over(now):
                return None
            found.repeats += 1
            return Recorded(found.lazy)

    def forget(self, lost: Iterable[Stored]) -> None:
        """Drop the windows whose first row committed without waiting for the disk and is not there (module docstring):
        a crash of the database lost it, so the next read of its key stores a row of its own, and no repeat row names
        the `seq` or the waiting `id` that another row has now. Their repeats are lost and named in the log."""
        gone = set(lost)
        with self._lock:
            keys = [key for key, window in self._open.items() if window.lazy in gone]
            ended = [window for window in self._ended if window.lazy in gone]
            repeats = sum(self._open[key].repeats for key in keys) + sum(window.repeats for window in ended)
            for key in keys:
                del self._open[key]
            self._ended = [window for window in self._ended if window.lazy not in gone]
        if keys or ended:
            LOG.error(
                "read log: %d first rows committed without waiting for the disk were lost; %d repeats with them",
                len(keys) + len(ended),
                repeats,
            )

    def _store_first(
        self, row: AuditRow, *, lazy: bool = False
    ) -> tuple[AuditRow, int | None, int | None, Stored | None]:
        """Store the first row of a key in a transaction of its own, committed before the read's answer leaves: a read
        (`read.*`) is appended to the chain at once when the audit lock is free, else stored to wait for its place
        (`agent_hub.audit.readwait`), so it never waits for a writer of the chain (ADR-1191); so is a write log row of
        a route of `readwait.ROUTES` (`readwait.deferrable_write`, ADR-1191 V51, ML-20); every other row (the write
        log's of every other route) is appended as before. The stored row, its `seq` when appended, its waiting `id`
        when not, and with `lazy`, whose commit does not wait for the disk (module docstring), what only this row is
        (`Stored`)."""
        with transaction(self._pool) as connection:
            if lazy:
                connection.execute(NO_WAIT)
            first, seq, waiting, stored = self._first_row(connection, row)
        return first, seq, waiting, stored if lazy else None

    @staticmethod
    def _first_row(connection: Any, row: AuditRow) -> tuple[AuditRow, int | None, int | None, Stored]:
        """The first row of a key placed and stored in the caller's transaction (`_store_first`)."""
        placed = place(connection, row)
        if not (placed.action.startswith(DEFERRABLE) or readwait.deferrable_write(placed)):
            appended = append_audit(connection, placed)
            return appended.row, appended.seq, None, Stored(seq=appended.seq, hash=appended.hash)
        found = try_append_audits(connection, [placed])
        if found is not None:
            return found[0].row, found[0].seq, None, Stored(seq=found[0].seq, hash=found[0].hash)
        prepared = prepare(placed)  # in the request's context: its acting agent (`chain.ACTING_AGENT`)
        waiting = readwait.store(connection, prepared)
        return prepared, None, waiting, Stored(waiting=waiting, at=prepared.at, actor=prepared.actor_id)

    def repeat_window(self, row: AuditRow, query: str = "") -> _Window | None:
        """For a read whose row the caller appends inside a transaction of its own (the reads a runner reports through
        its outbox, `agent_hub.outbox.handlers_audit`; the first row of an unchanged write,
        `agent_hub.http.writelog.append_first`): the open window of its key whose first row is recorded - in
        the chain or waiting for its place in it (`_recorded`) -, else None. With a window the caller appends nothing
        and counts the read with `count` after its commit; without one it appends the row and opens the window with
        `opened` after its commit. Counting only after the commit keeps a rolled-back read out of the counts, as
        appending the row in the caller's transaction keeps it out of the chain."""
        validate_row(row)
        key = read_key(row, query)
        now = self._monotonic()
        with self._lock:
            found = self._open.get(key)
            if found is None or not _recorded(found) or found.over(now):
                return None
            return found

    def count(self, row: AuditRow, query: str = "", *, window: _Window | None = None) -> None:
        """Count a repeated read after the caller's commit: in the open window of its key whose first row is recorded
        (`_recorded`), else in `window` (the one `repeat_window` found) while that window ended but its `audit.repeat`
        row is not written; else the read is admitted like a read over HTTP (its own row), so it is never lost."""
        with self._lock:
            found = self._open.get(read_key(row, query))
            if found is None or not _recorded(found):
                found = window if window is not None and any(item is window for item in self._ended) else None
            if found is not None:
                found.repeats += 1
                return
        self.admit(row, query)

    def opened(self, stored: StoredAudit | readwait.Waiting, query: str = "") -> None:
        """Open the window of a read whose first row the caller committed (`repeat_window`), appended to the chain or
        stored to wait for its place; a window of the same key that another writer opened meanwhile stays."""
        key = read_key(stored.row, query)
        with self._lock:
            now = self._monotonic()  # under the lock, as in `admit`
            found = self._open.get(key)
            if found is not None and not found.over(now):
                return
            if found is not None:
                self._end(key, found)
            window = self._open[key] = _Window(opened=now, first=stored.row, length=self._length(stored.row))
            if isinstance(stored, readwait.Waiting):
                window.waiting = stored.id
            else:
                window.first_seq = stored.seq
            window.stored.set()
            self._trim()

    def _end(self, key: Key, window: _Window) -> None:
        """End an open window (under the lock); one with repeats waits for its row in `_ended`."""
        del self._open[key]
        if window.repeats:
            self._ended.append(window)

    def _trim(self) -> None:
        """End the oldest windows beyond `max_keys` (under the lock). A window takes its time and its place at the end
        of `_open` under one hold of the lock and never moves, so the first one is the oldest: no walk over the windows
        of an hour per new key."""
        while len(self._open) > self._max_keys:
            oldest = next(iter(self._open))
            self._end(oldest, self._open[oldest])

    def _repeat_row(self, window: _Window) -> AuditRow:
        return replace(
            window.first,
            at=self._clock(),
            action=REPEAT_ACTION,
            detail={
                "action": window.first.action,
                "repeats": window.repeats,
                "first_seq": window.first_seq,
                "window_s": int(window.length),
            },
        )

    def flush(self, *, all_windows: bool = True, final: bool = False) -> int:
        """End the windows (all, or only the expired ones) whose first row is recorded and write the `audit.repeat`
        rows of those with repeats (`_write_repeats`): appended to the chain while the audit lock is free, else stored
        to wait for their place (`readwait.store_repeats`); the number written. Nothing here waits for the lock. On
        failure the rows wait for the next call. `final` is the flush of `stop`: it ends every window, as
        `all_windows` does."""
        with self._flushing:
            self._write_pieces(0 if all_windows and not final else self.window)
            return self._flush(all_windows=all_windows or final)

    def _write_pieces(self, window: float) -> None:
        """Write the rows of the accepted pieces whose window is over (`agent_hub.audit.pieces.write_ended`), of every
        process. Their positions are committed with each piece, so nothing of them is in this process's memory: a
        failure is logged and the next sweep of any process writes them, and a stop ends no window early."""
        try:
            pieces.write_ended(self._pool, now=self._clock(), window=window)
        except Exception:
            LOG.error("read log: writing the rows of accepted pieces failed; they wait, committed, for the next sweep")

    def _chain_waiting(self) -> None:
        """Append the rows that wait for their place (any process's) while the audit lock is free
        (`readwait.chain_all`: pass after pass, ended by the first pass that finds it held, never a wait), and give
        this process's waiting windows their `first_seq`, also where another process's pass appended the row. The
        windows are taken after the passes, so a window whose row began to wait while they ran and that they appended
        gets its `first_seq` too. A window that still waits keeps its waiting `id`: its repeat row names it
        (`readwait.FIRST_WAIT`). It also learns whether the newest repeat row this process stored to wait is in the
        chain now (`_stored_last`). A failure is logged; the rows wait for the next sweep."""
        with self._lock:
            backlog = len(self._waiting_windows())
        try:
            seqs = readwait.chain_all(self._pool)
            with self._lock:
                mine = self._waiting_windows()
                last = self._stored_last
            missing = [waiting for waiting in (*mine, *([] if last is None else [last])) if waiting not in seqs]
            if missing:
                seqs = {**seqs, **readwait.chained(self._pool, missing)}
        except Exception:
            LOG.error("read log: appending the waiting first rows failed; %d windows wait for the next sweep", backlog)
            return
        with self._lock:
            for waiting, window in mine.items():
                if waiting in seqs:
                    window.first_seq = seqs[waiting]
            if last is not None and self._stored_last == last and (last in seqs or readwait.skipped(last)):
                self._stored_last = None

    def _waiting_windows(self) -> dict[int, _Window]:
        """This process's windows whose first row waits for its place, by the row's `id` (the caller holds `_lock`)."""
        return {
            window.waiting: window
            for window in (*self._open.values(), *self._ended)
            if window.waiting is not None and window.first_seq is None
        }

    def _flush(self, *, all_windows: bool) -> int:
        self._chain_waiting()
        now = self._monotonic()
        with self._lock:
            for key, window in list(self._open.items()):
                if _recorded(window) and (all_windows or window.over(now)):
                    self._end(key, window)
            # a window ended (beyond `max_keys`) while its first row was still being written waits for that write; one
            # whose first row failed has nothing to repeat (its repeats were refused)
            settled = [window for window in self._ended if window.stored.is_set()]
            self._ended = [window for window in self._ended if not window.stored.is_set()]
            batch = [window for window in settled if not window.failed and window.repeats]
        if not batch:
            return 0
        return self._write_repeats(batch)

    def _write_repeats(self, batch: list[_Window]) -> int:
        """Write the `audit.repeat` rows of `batch` in its order, at most `readwait.BATCH` per transaction: a batch
        whose first rows all have their place is appended in one insert while the audit lock is free
        (`try_append_audits`, which answers at once); once the lock is found held, or a batch has a first row that
        waits, that batch and every later one are stored to wait for their place instead (`_store_repeats`, no lock),
        and so is every batch while a repeat row an earlier sweep of this process stored still waits (`_stored_last`):
        the rows of this process reach the chain in the order its windows ended, every row is written now and none
        waits in memory. The number written. A failed transaction puts its rows and the rest back to the front of
        `_ended` in their order for the next call, and raises (ADR-1191: nothing here waits for the lock).

        A window whose first row committed without waiting for the disk (`_Window.lazy`) gets its row only when that
        first row is there, which the transaction that writes the row checks itself (`_lost`): a crash of the database
        may have lost the first row and given its `seq` or waiting `id` to another row, and the flushing thread of the
        orders may not have found it yet (`ReadLog.forget`). Such a window's repeats are dropped, named in the log, on
        every path: the sweep, a window ended early beyond `max_keys`, and the final flush of a stop (PR-3797 finding
        B). The commit of that transaction waits for the disk, so a first row it found is on the disk with it."""
        written = lost = 0
        with self._lock:
            # a repeat row was stored to wait: every later one waits behind it, in its order
            deferred = self._stored_last is not None
        done_through = 0
        while done_through < len(batch):
            chunk = batch[done_through : done_through + readwait.BATCH]
            try:
                gone: list[_Window] | None = None
                if not deferred and all(window.first_seq is not None for window in chunk):
                    gone = self._append_repeats(chunk)
                if gone is None:
                    gone = self._store_repeats(chunk)
                    deferred = True
            except BaseException:
                with self._lock:
                    self._ended = batch[done_through:] + self._ended
                raise
            done_through += len(chunk)
            written += len(chunk) - len(gone)
            lost += len(gone)
        if lost:
            LOG.error(
                "read log: %d first rows committed without waiting for the disk are not there (a crash of the"
                " database); the repeats of their windows are dropped",
                lost,
            )
        return written

    def _lost(self, connection: Any, chunk: list[_Window]) -> list[_Window]:
        """The windows of `chunk` whose first row committed without waiting for the disk and is not there in the
        caller's transaction (`present`: one statement by the primary keys, at most `readwait.BATCH` rows)."""
        lazy = [window.lazy for window in chunk if window.lazy is not None]
        if not lazy:
            return []
        found = present(connection, lazy)
        return [window for window in chunk if window.lazy is not None and window.lazy not in found]

    def _append_repeats(self, chunk: list[_Window]) -> list[_Window] | None:
        """The `audit.repeat` rows of `chunk` appended in one transaction and one insert while the audit lock is free,
        but for the windows whose first row is lost (`_lost`), which it gives back; None, with nothing appended, while
        another transaction holds the lock."""
        with transaction(self._pool) as connection:
            gone = self._lost(connection, chunk)
            rows = [self._repeat_row(window) for window in _kept(chunk, gone)]
            if rows and try_append_audits(connection, rows) is None:
                return None
        return gone

    def _store_repeats(self, chunk: list[_Window]) -> list[_Window]:
        """The `audit.repeat` rows of `chunk` stored in one transaction to wait for their place in the chain
        (`readwait.store_repeats`, one `executemany`): with `first_seq`, or with the waiting `id` of a first row that
        waits too; but for the windows whose first row is lost (`_lost`), which it gives back."""
        with transaction(self._pool) as connection:
            gone = self._lost(connection, chunk)
            rows = [
                (self._repeat_row(window), window.waiting if window.first_seq is None else None)
                for window in _kept(chunk, gone)
            ]
            ids = readwait.store_repeats(connection, rows) if rows else []
        if ids:
            with self._lock:
                self._stored_last = max(ids)
        return gone

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.sweep)
            try:
                await asyncio.to_thread(self.flush, all_windows=False)
            except Exception:
                LOG.error("read log: writing the repeats failed; %d windows kept for the next attempt", self.pending())

    async def start(self) -> None:
        """Start the sweeper on the running loop."""
        # the sweeper's writes count under `task read_log` (agent_hub.http.timing), not under the lifespan
        self._task = asyncio.create_task(
            self._run(), name="agent-hub-read-log", context=timing.owned_context("task", "read_log")
        )

    async def stop(self) -> None:
        """Stop the sweeper and write the repeats of every window: appended to the chain while the audit lock is free,
        else stored to wait for their place, also for a window whose first row waits (nothing here waits for the
        lock). Name in the log the repeats of the windows whose first row was still being written (`unplaced`), which
        are lost."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        try:
            with timing.attributed("read_log", "task"):
                await asyncio.to_thread(self.flush, final=True)
        except Exception:
            LOG.error("read log: final write failed; the repeats of %d windows are lost", self.pending())
            return
        lost = self.unplaced()
        if lost:  # a read whose first row was still being written when the final flush ended its windows
            LOG.error("read log: at the stop the repeats of %d windows whose first row was not stored are lost", lost)

    def unplaced(self) -> int:
        """The windows with repeats whose first row is still being written (not stored yet): no flush can write their
        repeats."""
        with self._lock:
            return sum(
                1 for window in (*self._open.values(), *self._ended) if window.repeats and not window.stored.is_set()
            )
