"""The read log (03-api.md section 1, 02-data-model.md section 2.9, ADR-063 section 3): every authenticated `GET`
with a `read_resource` is recorded before its answer leaves the hub, and repeats are counted instead of listed. The
rows the request pipeline writes for writes (`agent_hub.http.writelog`) go through the same windows.

A **read key** is everything an audit row of a read says except its time - action, result, actor kind and ID, agent,
device, organization, workgroup, task, session, target and detail - plus a fingerprint of the query (`query_key`), so
reading many pages or filters is many rows. A polled feed's position parameters (the route's `read_cursor`: `after`,
`cursor`; never `before`, which pages back through history) are left out of the fingerprint: a reader polling one feed
with a moving position repeats one key (ADR-063 section 3, addendum of 2026-12-14). The first read of a key opens a
window of `window` seconds (300 by default) and is stored at once (`ReadLog.admit`, a worker thread of the request;
the request pipeline answers `503 unavailable` when that fails, so no read leaves without its committed row). A read's
first row is appended to the chain at once when the global audit lock is free; while another transaction holds it, the
row waits in `hub.audit_read_wait` for its place (`agent_hub.audit.readwait`, ADR-063 section 3 amendment of
2026-12-18), so a read never waits for a writer of the chain (ADR-1191). The sweeper appends the waiting rows first
(`readwait.chain_all`; its passes take the lock only when it is free, apart from the two cases below) and so learns
the `first_seq` of a waiting window; a window ends only once its first row has its `seq`. The write log's rows are
appended at once as before. A regular sweep appends its `audit.repeat` rows only when the lock is free
(`try_append_audits`), at most `readwait.BATCH` rows in one insert (`_write_repeats`): it never waits for the lock and
holds it only for one short insert, so it never holds up a request that writes to the chain (ADR-1191 sections 2 and
3); rows it could not append wait in their order for the next sweep. Every further read of the key
inside the window waits until the first row is stored and only counts. When the window ends - the sweeper runs every
`sweep` seconds, `flush` and `stop` end all windows - a key with repeats gets one row `audit.repeat` with the IDs of
the first row and the detail `{action, repeats, first_seq, window_s}`. At most `max_keys` windows are open: beyond
that the oldest are ended early. Nothing is dropped; a process that is killed (not stopped) loses the repeat
counts of its open windows, never the first row of a key, and a stop loses those of a window whose first row began to
wait after its final passes began, which it names in the log (`unplaced`). A stop chains the waiting first rows
first: its final flush (`flush(final=True)`) goes on until it got the lock for every first row that waited when it
began and for every repeat row (`readwait.Attempts`): it tries again after short pauses, and after
`readwait.QUEUE_AFTER_MISSES` misses each attempt waits at most `readwait.QUEUE_LOCK_TIMEOUT_MS` in the lock's queue,
so it gets its turn also while writers queue for the lock back to back, and no statement of it waits longer. A sweep
while more windows wait than `max_keys`, or while more ended windows than `max_keys` wait for their repeat row, goes
on the same way, so the windows that wait stay bounded as long as the lock's queue lets an attempt through within
that wait. The reads a runner reports through its
outbox count in a window whose first row waits like in any other (`_recorded`).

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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.chain import (
    AuditRow,
    StoredAudit,
    append_audit,
    append_audits,
    prepare,
    try_append_audits,
    validate_row,
)
from agent_hub.audit.placement import named_ids, place, target
from agent_hub.auth.keys import Principal
from agent_hub.clock import Clock, system_clock
from agent_hub.db.pool import transaction
from agent_hub.http import timing

LOG = logging.getLogger("agent_hub.readlog")
READ_WINDOW_SECONDS = 300.0
SWEEP_SECONDS = 5.0
MAX_KEYS = 50_000
FIRST_WAIT_SECONDS = 30.0
REPEAT_ACTION = "audit.repeat"
DEFERRABLE = "read."
"""The actions whose first row waits in `hub.audit_read_wait` instead of waiting for the audit lock (the reads; the
write log's `request.write` and `request.refused` are appended as before)."""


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
) -> AuditRow:
    """The audit row of one authenticated read.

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
        result=_result(status),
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
    first_seq: int | None = None
    waiting: int | None = None
    """The `id` of the first row in `hub.audit_read_wait` while it waits for its place in the chain
    (`agent_hub.audit.readwait`); `first_seq` is set once a pass appended it."""
    repeats: int = 0
    failed: bool = False
    stored: threading.Event = field(default_factory=threading.Event)


def _settled(window: _Window) -> bool:
    """The first row of the window is stored and failed, or has its place in the chain (`first_seq`)."""
    return window.stored.is_set() and (window.failed or window.first_seq is not None)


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
        sweep: float = SWEEP_SECONDS,
        max_keys: int = MAX_KEYS,
        first_wait: float = FIRST_WAIT_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Clock = system_clock,
    ) -> None:
        self._pool = pool
        self.window = window
        self.sweep = sweep
        self._max_keys = max_keys
        self._first_wait = first_wait
        self._monotonic = monotonic
        self._clock = clock
        self._lock = threading.Lock()
        # One flush at a time: the final flush of `stop` waits for a write of the sweeper that is still running (its
        # task is cancelled, its thread is not), and writes what that write gave back on failure (HOT-15).
        self._flushing = threading.Lock()
        self._open: dict[Key, _Window] = {}
        self._ended: list[_Window] = []  # windows with repeats whose row is not written yet
        self._task: asyncio.Task[None] | None = None

    def pending(self) -> int:
        """The number of windows whose repeats are not written yet (open or ended)."""
        with self._lock:
            return sum(1 for item in self._open.values() if item.repeats) + len(self._ended)

    def admit(self, row: AuditRow, query: str = "") -> None:
        """Record one read (validated now; `query` is its `query_key`): append the first row of its key, or count a
        repeat once that row is stored. Raises when the read is not recorded (the answer must not leave the hub)."""
        validate_row(row)
        key = read_key(row, query)
        now = self._monotonic()
        with self._lock:
            found = self._open.get(key)
            if found is not None and now - found.opened >= self.window:
                self._end(key, found)
                found = None
            if found is None:
                mine = self._open[key] = _Window(opened=now, first=row)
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
            return
        try:
            first, first_seq, waiting = self._store_first(row)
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
        mine.stored.set()

    def _store_first(self, row: AuditRow) -> tuple[AuditRow, int | None, int | None]:
        """Store the first row of a key in a transaction of its own, committed before the read's answer leaves: a read
        (`read.*`) is appended to the chain at once when the audit lock is free, else stored to wait for its place
        (`agent_hub.audit.readwait`), so it never waits for a writer of the chain (ADR-1191); every other row (the
        write log's) is appended as before. The stored row, its `seq` when appended, its waiting `id` when not."""
        with transaction(self._pool) as connection:
            placed = place(connection, row)
            if not placed.action.startswith(DEFERRABLE):
                stored = append_audit(connection, placed)
                return stored.row, stored.seq, None
            appended = try_append_audits(connection, [placed])
            if appended is not None:
                return appended[0].row, appended[0].seq, None
            prepared = prepare(placed)  # in the request's context: its acting agent (`chain.ACTING_AGENT`)
            return prepared, None, readwait.store(connection, prepared)

    def repeat_window(self, row: AuditRow, query: str = "") -> _Window | None:
        """For a read whose row the caller appends inside a transaction of its own (the reads a runner reports through
        its outbox, `agent_hub.outbox.handlers_audit`): the open window of its key whose first row is recorded - in
        the chain or waiting for its place in it (`_recorded`) -, else None. With a window the caller appends nothing
        and counts the read with `count` after its commit; without one it appends the row and opens the window with
        `opened` after its commit. Counting only after the commit keeps a rolled-back read out of the counts, as
        appending the row in the caller's transaction keeps it out of the chain."""
        validate_row(row)
        key = read_key(row, query)
        now = self._monotonic()
        with self._lock:
            found = self._open.get(key)
            if found is None or not _recorded(found) or now - found.opened >= self.window:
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

    def opened(self, stored: StoredAudit, query: str = "") -> None:
        """Open the window of a read whose first row the caller appended and committed (`repeat_window`); a window of
        the same key that another writer opened meanwhile stays."""
        key = read_key(stored.row, query)
        now = self._monotonic()
        with self._lock:
            found = self._open.get(key)
            if found is not None and now - found.opened < self.window:
                return
            if found is not None:
                self._end(key, found)
            window = self._open[key] = _Window(opened=now, first=stored.row, first_seq=stored.seq)
            window.stored.set()
            self._trim()

    def _end(self, key: Key, window: _Window) -> None:
        """End an open window (under the lock); one with repeats waits for its row in `_ended`."""
        del self._open[key]
        if window.repeats:
            self._ended.append(window)

    def _trim(self) -> None:
        while len(self._open) > self._max_keys:
            oldest = min(self._open, key=lambda key: self._open[key].opened)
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
                "window_s": int(self.window),
            },
        )

    def flush(self, *, all_windows: bool = True, final: bool = False) -> int:
        """End the windows (all, or only the expired ones) and write the `audit.repeat` rows of those with repeats
        (`_write_repeats`); the number written. On failure, and in a regular sweep while the audit lock is held, the
        rows wait for the next call. `final` (the flush of `stop`) goes on until it got the audit lock to chain the
        first rows that wait when it begins and to write every repeat row, so a stop places their repeat counts; `stop`
        names the repeats of a later one as lost (`unplaced`)."""
        with self._flushing:
            return self._flush(all_windows=all_windows, final=final)

    def _chain_waiting(self, *, final: bool) -> None:
        """Append the first rows that wait for their place (any process's) and give this process's waiting windows
        their `first_seq`, also where another process's pass appended the row. A sweep runs passes that never wait
        for the audit lock (`readwait.chain_all` without `wait`): pass after pass while the lock is free, so the
        waiting rows do not pile up while it is free, and the sweep ends at the first pass that finds it held; the
        final flush, and a sweep while more windows wait than `max_keys`, run passes that try again
        (`readwait.Attempts`, a wait in the lock's queue bounded by `readwait.QUEUE_LOCK_TIMEOUT_MS` after
        `readwait.QUEUE_AFTER_MISSES` misses) until every row that waited when they began is appended, so the windows
        that wait
        stay bounded and a stop places every repeat count of those rows (background work, never a request). The
        windows are taken after the passes, so a window whose row began to wait while they ran and that they appended
        gets its `first_seq` too. A failure is logged;
        the rows and windows wait for the next sweep, and at a stop `stop` names the repeats that are lost
        (`unplaced`), also those of a read whose row began to wait after the passes began."""
        with self._lock:
            backlog = len(self._waiting_windows())
        try:
            seqs = readwait.chain_all(self._pool, wait=final or backlog > self._max_keys)
            with self._lock:
                mine = self._waiting_windows()
            missing = [waiting for waiting in mine if waiting not in seqs]
            if missing:
                seqs = {**seqs, **readwait.chained(self._pool, missing)}
        except Exception:
            LOG.error("read log: appending the waiting first rows failed; %d windows wait for the next sweep", backlog)
            return
        with self._lock:
            for waiting, window in mine.items():
                if waiting in seqs:
                    window.first_seq = seqs[waiting]

    def _waiting_windows(self) -> dict[int, _Window]:
        """This process's windows whose first row waits for its place, by the row's `id` (the caller holds `_lock`)."""
        return {
            window.waiting: window
            for window in (*self._open.values(), *self._ended)
            if window.waiting is not None and window.first_seq is None
        }

    def _flush(self, *, all_windows: bool, final: bool = False) -> int:
        self._chain_waiting(final=final)
        now = self._monotonic()
        with self._lock:
            for key, window in list(self._open.items()):
                if window.first_seq is not None and (all_windows or now - window.opened >= self.window):
                    self._end(key, window)
            # a window ended (beyond `max_keys`) while its first row was still being written waits for that write, and
            # one whose first row waits for its place in the chain waits for its `first_seq`; one whose first row
            # failed has nothing to repeat (its repeats were refused)
            settled = [window for window in self._ended if _settled(window)]
            self._ended = [window for window in self._ended if not _settled(window)]
            batch = [window for window in settled if not window.failed and window.repeats]
        if not batch:
            return 0
        return self._write_repeats(batch, wait=final or len(batch) > self._max_keys)

    def _write_repeats(self, batch: list[_Window], *, wait: bool) -> int:
        """Append the `audit.repeat` rows of `batch` in its order, at most `readwait.BATCH` in one transaction with one
        insert (`try_append_audits`), each only while no other transaction holds the audit lock; the number appended.
        Without `wait` the rows not appended when the lock is held, and with or without it those of a failed
        transaction, go back to the front of `_ended` in their order for the next call (a failure raises). With `wait`
        a missed lock is followed by another attempt (`readwait.Attempts`: tries after pauses, then waits of at most
        `readwait.QUEUE_LOCK_TIMEOUT_MS` in the lock's queue), so the batch gets its turn also while writers queue back
        to back (ADR-1191)."""
        written = 0
        attempts = readwait.Attempts()
        while written < len(batch):
            chunk = batch[written : written + readwait.BATCH]
            try:
                appended = self._append_repeats(chunk, queue=wait and attempts.queue)
            except readwait.LockNotAvailable:
                appended = None
            except BaseException:
                with self._lock:
                    self._ended = batch[written:] + self._ended
                raise
            if appended is None:
                if not wait:
                    with self._lock:
                        self._ended = batch[written:] + self._ended
                    return written
                attempts.missed()
                continue
            written += len(chunk)
            attempts = readwait.Attempts()
        return written

    def _append_repeats(self, chunk: list[_Window], *, queue: bool) -> list[StoredAudit] | None:
        """The `audit.repeat` rows of `chunk` in one transaction and one insert: only while the lock is free at once
        (None otherwise), or with `queue` after a bounded wait in its queue (`readwait.lock`)."""
        rows = [self._repeat_row(window) for window in chunk]
        with transaction(self._pool) as connection:
            if not queue:
                return try_append_audits(connection, rows)
            readwait.lock(connection, queue=True)
            return append_audits(connection, rows)  # the lock is held: no wait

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
        """Stop the sweeper and write the repeats of every window whose first row has its place in the chain; name in
        the log the repeats of the windows whose first row still waits (`unplaced`), which are lost."""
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
        if lost:  # the final pass failed, or a read stored its row to wait after the pass began
            LOG.error("read log: at the stop the repeats of %d windows whose first row still waits are lost", lost)

    def unplaced(self) -> int:
        """The windows with repeats whose first row waits for its place in the chain: their repeats cannot be
        written."""
        with self._lock:
            return sum(
                1
                for window in (*self._open.values(), *self._ended)
                if window.repeats and window.waiting is not None and window.first_seq is None
            )
