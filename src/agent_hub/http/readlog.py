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

Nothing is dropped; a process that is killed (not stopped) loses the repeat counts of its open windows, never the
first row of a key, and a stop loses only those of a window whose first row was still being written, which it names
in the log (`unplaced`). The reads a runner reports through its outbox count in a window whose first row waits like
in any other (`_recorded`).

The first row of a write that committed without waiting for the disk (`agent_hub.db.flush`) commits so as well; a
crash of the database may lose it, and the next row appended then takes its `seq`. When such a window ends, with
repeats or without, the sweep reads the row at its `seq` by the primary key and compares its hash; a first row not
found is appended again, and a repeat row names the new `seq` (`ReadLog._confirmed`). What no sweep of the process
covers: a crash of the hub process together with the database within the log writer's interval (about 600 ms) loses
the windows in memory, and with them the check of a first row that the crash lost (`agent_hub.db.flush`).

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
    prepare,
    try_append_audits,
    validate_row,
)
from agent_hub.audit.placement import named_ids, place, target
from agent_hub.audit.recorder import Noted, committed
from agent_hub.auth.keys import Principal
from agent_hub.clock import Clock, system_clock
from agent_hub.db.flush import LATER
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
    first_hash: str | None = None
    """The chain hash of the first row at `first_seq`, kept while `unsure`."""
    unsure: bool = False
    """The first row committed without waiting for the disk (`flush_later`): a crash of the database may have lost it,
    and the next row appended took its `seq`; checked before a repeat row names it (`_confirmed`)."""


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
        self._stored_last: int | None = None
        """The `id` of the newest repeat row this process stored to wait (`_store_repeats`) while it is not known to be
        in the chain: the passes append in `id` order, so once it is, every earlier one is (or is left out for good,
        `readwait._skipped`). While it waits, the sweeps store their repeat rows behind it (`_write_repeats`)."""
        self._task: asyncio.Task[None] | None = None

    def pending(self) -> int:
        """The number of windows whose repeats are not written yet (open or ended), and of ended ones whose first row is
        not confirmed yet (`_confirmed`)."""
        with self._lock:
            return sum(1 for item in self._open.values() if item.repeats) + len(self._ended)

    def sizes(self) -> tuple[int, int]:
        """The open windows and the ended ones that wait for their repeat rows, for the line `hub.memory` (two
        lengths, read without the lock and without a walk; a figure may be one window behind)."""
        return len(self._open), len(self._ended)

    def admit(self, row: AuditRow, query: str = "", *, flush_later: bool = False) -> None:
        """Record one read (validated now; `query` is its `query_key`): append the first row of its key, or count a
        repeat once that row is stored. Raises when the read is not recorded (the answer must not leave the hub).
        `flush_later`: the first row commits without waiting for the disk, as the write it records did
        (`agent_hub.db.flush`)."""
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
            first, first_seq, waiting, first_hash = self._store_first(row, flush_later=flush_later)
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
            if flush_later and first_seq is not None:
                mine.first_hash, mine.unsure = first_hash, True
        mine.stored.set()

    def _store_first(
        self, row: AuditRow, *, flush_later: bool = False
    ) -> tuple[AuditRow, int | None, int | None, str | None]:
        """Store the first row of a key in a transaction of its own, committed before the read's answer leaves: a read
        (`read.*`) is appended to the chain at once when the audit lock is free, else stored to wait for its place
        (`agent_hub.audit.readwait`), so it never waits for a writer of the chain (ADR-1191); so is a write log row of
        a route of `readwait.ROUTES` (`readwait.deferrable_write`, ADR-1191 V51, ML-20); every other row (the write
        log's of every other route) is appended as before. With `flush_later` a row appended to the chain commits
        without waiting for the disk (`agent_hub.db.flush.LATER`, the row of a write that committed so; `_confirmed`
        checks it before a repeat row names it); a row stored to wait commits with the wait, since nothing checks it
        later. The stored row, its `seq` when appended, its waiting `id` when not, and its chain hash when appended."""
        with transaction(self._pool) as connection:
            placed = place(connection, row)
            if not (placed.action.startswith(DEFERRABLE) or readwait.deferrable_write(placed)):
                if flush_later:
                    connection.execute(LATER)
                stored = append_audit(connection, placed)
                return stored.row, stored.seq, None, stored.hash
            appended = try_append_audits(connection, [placed])
            if appended is not None:
                if flush_later:
                    connection.execute(LATER)
                return appended[0].row, appended[0].seq, None, appended[0].hash
            prepared = prepare(placed)  # in the request's context: its acting agent (`chain.ACTING_AGENT`)
            return prepared, None, readwait.store(connection, prepared), None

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
        """End an open window (under the lock); one with repeats waits for its row in `_ended`, and so does one whose
        first row is not confirmed yet (`unsure`), so the sweep confirms it also without a repeat (`_confirmed`)."""
        del self._open[key]
        if window.repeats or window.unsure:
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
        """End the windows (all, or only the expired ones) whose first row is recorded and write the `audit.repeat`
        rows of those with repeats (`_write_repeats`): appended to the chain while the audit lock is free, else stored
        to wait for their place (`readwait.store_repeats`); the number written. Nothing here waits for the lock. On
        failure the rows wait for the next call. `final` is the flush of `stop`: it ends every window, as
        `all_windows` does."""
        with self._flushing:
            return self._flush(all_windows=all_windows or final)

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
                if _recorded(window) and (all_windows or now - window.opened >= self.window):
                    self._end(key, window)
            # a window ended (beyond `max_keys`) while its first row was still being written waits for that write; one
            # whose first row failed has nothing to repeat (its repeats were refused)
            settled = [window for window in self._ended if window.stored.is_set()]
            self._ended = [window for window in self._ended if not window.stored.is_set()]
            batch = [window for window in settled if not window.failed and (window.repeats or window.unsure)]
        if not batch:
            return 0
        # every unsure first row is confirmed, with repeats or without; only the windows with repeats get a row (a
        # window whose lost first row waits for the lock goes back to `_ended` in `_confirmed`)
        written = [window for window in self._confirmed(batch) if window.repeats]
        if not written:
            return 0
        return self._write_repeats(written)

    def _confirmed(self, batch: list[_Window]) -> list[_Window]:
        """`batch` with every first row that committed without waiting for the disk (`unsure`) confirmed before a repeat
        row names it: one read by the chain's primary key per `readwait.BATCH` windows (`recorder.committed`) finds
        whether the row at `first_seq` still carries the first row's hash. A crash of the database may have lost that
        row, and the next row appended took its `seq`; such a first row is appended again (`try_append_audits`, which
        never waits for the lock) and its window takes the new `seq`. While another transaction holds the audit lock
        those windows wait for the next call in `_ended`; the windows written now in their order. A failure puts the
        whole batch back and raises (ADR-1191: nothing here waits for the lock)."""
        unsure = [window for window in batch if window.unsure]
        if not unsure:
            return batch
        noted = [Noted(seq=int(window.first_seq or 0), hash=str(window.first_hash), result="ok") for window in unsure]
        step = readwait.BATCH
        try:
            with transaction(self._pool) as connection:
                kept = {
                    (item.seq, item.hash)
                    for start in range(0, len(noted), step)
                    for item in committed(connection, noted[start : start + step])
                }
                lost = [window for window in unsure if (window.first_seq, window.first_hash) not in kept]
                again: list[StoredAudit] | None = []
                for start in range(0, len(lost), step):
                    # the first call takes the audit lock without waiting or finds it held; the later ones hold it
                    appended = try_append_audits(connection, [window.first for window in lost[start : start + step]])
                    if appended is None:
                        again = None
                        break
                    assert again is not None
                    again.extend(appended)
        except BaseException:
            with self._lock:
                self._ended = batch + self._ended
            raise
        held = {id(window) for window in lost} if again is None else set()
        with self._lock:
            for window, stored in zip(lost, again or [], strict=again is not None):
                window.first_seq = stored.seq
            for window in unsure:
                if id(window) not in held:
                    window.unsure, window.first_hash = False, None
            # the lock is held: the lost first rows wait for the next call, the other windows are written now
            self._ended = [window for window in lost if id(window) in held] + self._ended
        if lost and again is not None:
            LOG.warning("read log: %d first rows were lost from the chain and appended again", len(lost))
        return [window for window in batch if id(window) not in held]

    def _write_repeats(self, batch: list[_Window]) -> int:
        """Write the `audit.repeat` rows of `batch` in its order, at most `readwait.BATCH` per transaction: a batch
        whose first rows all have their place is appended in one insert while the audit lock is free
        (`try_append_audits`, which answers at once); once the lock is found held, or a batch has a first row that
        waits, that batch and every later one are stored to wait for their place instead (`_store_repeats`, no lock),
        and so is every batch while a repeat row an earlier sweep of this process stored still waits (`_stored_last`):
        the rows of this process reach the chain in the order its windows ended, every row is written now and none
        waits in memory. The number written. A failed transaction puts its rows and the rest back to the front of
        `_ended` in their order for the next call, and raises (ADR-1191: nothing here waits for the lock)."""
        written = 0
        with self._lock:
            # a repeat row was stored to wait: every later one waits behind it, in its order
            deferred = self._stored_last is not None
        while written < len(batch):
            chunk = batch[written : written + readwait.BATCH]
            try:
                done = False
                if not deferred and all(window.first_seq is not None for window in chunk):
                    done = self._append_repeats(chunk)
                if not done:
                    self._store_repeats(chunk)
                    deferred = True
            except BaseException:
                with self._lock:
                    self._ended = batch[written:] + self._ended
                raise
            written += len(chunk)
        return written

    def _append_repeats(self, chunk: list[_Window]) -> bool:
        """The `audit.repeat` rows of `chunk` appended in one transaction and one insert while the audit lock is free;
        False, with nothing appended, while another transaction holds it."""
        rows = [self._repeat_row(window) for window in chunk]
        with transaction(self._pool) as connection:
            return try_append_audits(connection, rows) is not None

    def _store_repeats(self, chunk: list[_Window]) -> None:
        """The `audit.repeat` rows of `chunk` stored in one transaction to wait for their place in the chain
        (`readwait.store_repeats`, one `executemany`): with `first_seq`, or with the waiting `id` of a first row that
        waits too."""
        rows = [(self._repeat_row(window), window.waiting if window.first_seq is None else None) for window in chunk]
        with transaction(self._pool) as connection:
            ids = readwait.store_repeats(connection, rows)
        with self._lock:
            self._stored_last = max(ids)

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
