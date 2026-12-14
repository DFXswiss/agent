"""Guest journal: SQLite, append-only records for the runner (02-data-model.md section 5, 03-api.md section 7.2).

Only the control process opens the database (root, 0600); the API process sends its records over ``api.sock``.
One connection, one lock: every write is a short ``BEGIN IMMEDIATE`` transaction; a commit that appended records
wakes the long polls of ``GET /v1/journal``.

Interface:

* ``Journal.open(path, clock, schemas=None)`` - creates the file 0600 (parent 0700), applies ``schema.sql`` when
  ``PRAGMA user_version`` is 0, refuses any other version than ``SCHEMA_VERSION`` (``journal_schema_mismatch``) and
  deletes the records of ``REMOVED_KINDS`` an older guest image left behind (E-46: text only)
* ``Journal.transaction()`` - context manager yielding the connection inside ``BEGIN IMMEDIATE`` (other guest
  modules keep their writes and the matching journal record in one transaction)
* ``Journal.after_commit(callback)`` - inside a transaction: run ``callback`` once it committed (cache updates)
* ``Journal.insert(db, kind, body, session_id=None) -> int`` - append inside a transaction; ``append(...)`` is the
  same in its own transaction. Bodies are validated against ``guest/journal/<kind>.json`` when a ``SchemaSet`` is
  given (``body_invalid`` with pointers); kinds other than ``metrics``/``guest.error`` need a ``session_id``. A
  ``session.tool`` or ``session.file`` body is reduced first (``contentfree.record_body``): whatever a producer hands
  in, no file content, command output or patch is ever written (owner decision of 2026-12-12, ADR-025 addendum)
* routine hook records (``PreToolUse`` allow, ``PostToolUse`` none) are counted by ``Journal.summaries``
  (``hook_summary.HookSummaries``) instead of appended, and written as one ``session.hook`` summary per session at
  most every 10 s and before any other hook or state record of the session; ``insert`` returns the head for a counted
  record. ``flush_summaries(every=False)`` writes the due summaries (all with ``every``); ``wait_closed(timeout)``
  waits for ``close()`` (the ticker of ``control_routes/hook_summary.py``)
* with ``Journal.sealer`` the body of a session's record of a kind with content is stored sealed under the session's
  journal key (``journalseal``, ADR-776 section 4: ``{"sealed": text}``; ``Journal.body`` opens it where the guest
  reads it back); a session whose encrypted folder is locked writes no such record (``folder_locked``)
* ``Journal.read(after, limit, wait) -> (records, head)`` - records with ``seq > after`` ascending; waits up to
  ``wait`` seconds for the first record (long poll), returns early on ``close()``
* ``Journal.ack(through)`` - marks records ``seq <= through`` acknowledged (``state_conflict`` if beyond the head);
  only the records after the highest acknowledged one are touched (HOT-55)
* ``Journal.prune() -> int`` - deletes records acknowledged more than ``RETENTION_SECONDS`` ago
* ``Journal.prune_pending() -> list[str]`` - pending MCP calls (``pending``) older than ``PENDING_SECONDS``: an
  unanswered one is expired - removed, with ``guest.error pending_expired`` of its session in the same transaction (its
  MCP call returned long ago; a later answer of the runner is refused ``not_found``, which the runner counts as
  delivered and reports to the session as ``operation.finished``) - and an answered one is removed (KOR-02, AUD-01
  B-15); returns the expired IDs
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent_guest import contentfree, journalseal
from agent_guest.clock import Clock, iso_ms
from agent_guest.hook_summary import FLUSHING_KINDS, HookSummaries, counted
from agent_guest.schema import SchemaSet, pointers

SCHEMA_VERSION = 1
SCHEMA_FILE = Path(__file__).with_name("schema.sql")
RETENTION_SECONDS = 24 * 3600
PENDING_SECONDS = 3600
"""Age of a pending MCP call after which it is expired (unanswered) or removed (answered); every call waits at most
30 s (03-api.md section 12)."""
MAX_WAIT_SECONDS = 25
MAX_LIMIT = 1000
KINDS = (
    "session.state",
    "session.output",
    "session.tool",
    "session.hook",
    "session.file",
    "session.tools_ready",
    "session.pr_missing",
    "usage",
    "operation.request",
    "platform.query",
    "workvm.call",
    "hub.relay",
    "ping.delivered",
    "platform.read",
    "platform.refused",
    "metrics",
    "guest.error",
)
VM_LEVEL_KINDS = frozenset({"metrics", "guest.error"})
REMOVED_KINDS = ("session.terminal",)
"""Kinds a guest no longer writes because they recorded screen or terminal content (E-46). A journal written by an
older guest image may still hold such records: ``open`` deletes them before the runner can read them."""


class JournalError(Exception):
    def __init__(self, code: str, detail: list[str] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail or []


def canonical(value: object) -> str:
    """Compact JSON text with sorted keys (the stored form of bodies and answers)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


BOOT_GAP = 1_000_000
"""How far the record numbers jump after a new boot of the VM (`_new_boot`): far more than the records of the few
seconds since the last checkpoint that a crash of the kernel can take with it."""
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"


def _boot_id() -> str | None:
    try:
        with open(BOOT_ID_FILE, encoding="ascii") as handle:
            return handle.read().strip() or None
    except OSError:
        return None


BOOT_ID: Callable[[], str | None] = _boot_id


def _new_boot(connection: sqlite3.Connection, boot: str | None) -> bool:
    """After a new boot of the VM the record numbers continue `BOOT_GAP` higher (HOT-51 stage 2, ADR-022 addendum).
    With `synchronous = NORMAL` a crash of the VM's kernel may take the last commits with it; a VM started again on its
    own disk would then hand out those numbers once more, and the runner, whose cursor already passed them, would skip
    the new records. Above the gap every new record lies beyond its cursor (the runner tolerates gaps). True when the
    stored boot changed (also the first one stored): the caller puts it on the disk at once, so a crash before the
    first checkpoint cannot lose it."""
    if boot is None:
        return False
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute("SELECT value FROM guest_meta WHERE key = 'boot_id'").fetchone()
        if row is not None and row[0] == boot:
            connection.execute("ROLLBACK")
            return False  # the control process started again in the same boot: nothing to do
        if row is not None:
            connection.execute("UPDATE sqlite_sequence SET seq = seq + ? WHERE name = 'journal'", (BOOT_GAP,))
        connection.execute("INSERT OR REPLACE INTO guest_meta (key, value) VALUES ('boot_id', ?)", (boot,))
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")
    return True


class Journal:
    def __init__(self, connection: sqlite3.Connection, clock: Clock, schemas: SchemaSet | None, *, path: str) -> None:
        self._db = connection
        self._clock = clock
        self._schemas = schemas
        self._path = path
        self._checkpointer: sqlite3.Connection | None = None
        self._checkpoint_lock = threading.Lock()
        self._closing = threading.Event()
        self._cond = threading.Condition(threading.RLock())
        self._closed = False
        self._appended = False
        self._after_commit: list[Callable[[], None]] = []
        self.summaries = HookSummaries()
        self.sealer: journalseal.Sealer | None = None
        """The journal keys of the sessions (set by the session machinery, ``sessions.SessionManager``): with it the
        records of a session with a key are written sealed (``journalseal``, ADR-776 section 4)."""
        row = self._db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'journal'").fetchone()
        self._head = int(row[0]) if row else 0
        # The highest seq acknowledged by this process (0 after a start: the first ack reads from the oldest record
        # once). Raised only after the ack's commit (``after_commit``): a failed commit leaves it, so the runner's
        # repeated ack covers the same range again.
        self._acked = 0

    @classmethod
    def open(cls, path: str, clock: Clock, schemas: SchemaSet | None = None) -> Journal:
        parent = os.path.dirname(path)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        os.chmod(path, 0o600)
        connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        try:
            connection.execute("PRAGMA busy_timeout = 5000")
            # a deletion overwrites the freed content with zeros (ADR-776: a purged session's text leaves the file)
            connection.execute("PRAGMA secure_delete = ON")
            # NORMAL is safe against corruption only in WAL mode: a journal that cannot run in it is not opened
            if str(connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower() != "wal":
                raise JournalError("journal_mode_invalid")
            # NORMAL, not FULL (HOT-51 stage 2, ADR-022 addendum): in WAL mode a commit no longer waits for the disk.
            # Every hook decision and every record of every session on the VM commits under the one lock of this
            # connection; with FULL each commit waited for a flush, and under IO pressure of the host (2026-12-01,
            # HOT-61) for seconds, so decisions missed their deadline. A crash of the control process or of the guest
            # loses nothing (the operating system still holds the pages); only a crash of the VM's kernel may lose the
            # last commits (`_new_boot`).
            connection.execute("PRAGMA synchronous = NORMAL")
            # no checkpoint inside a commit (it would flush to the disk under the lock): `checkpoint` runs them on a
            # connection of its own (`control_routes/journal_checkpoint.py`)
            connection.execute("PRAGMA wal_autocheckpoint = 0")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA_FILE.read_text(encoding="utf-8") + "\nCOMMIT;")
            elif version != SCHEMA_VERSION:
                raise JournalError("journal_schema_mismatch")
            marks = ", ".join("?" for _ in REMOVED_KINDS)
            connection.execute(f"DELETE FROM journal WHERE kind IN ({marks})", REMOVED_KINDS)
            if _new_boot(connection, BOOT_ID()):
                # the gap must survive a second crash of the kernel before the first checkpoint: on the disk at once
                connection.execute("PRAGMA wal_checkpoint(FULL)")
        except BaseException:
            connection.close()
            raise
        return cls(connection, clock, schemas, path=path)

    def wait_closing(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for ``close()``, without the journal's lock and without waking on commits
        (the checkpoint ticker); True once the journal is closed."""
        return self._closing.wait(timeout)

    @property
    def head(self) -> int:
        with self._cond:
            return self._head

    @property
    def clock(self) -> Clock:
        return self._clock

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._cond:
            if self._closed:
                raise JournalError("unavailable")
            self._db.execute("BEGIN IMMEDIATE")
            self._appended = False
            self._after_commit = []
            self.summaries.begin()
            head = self._head
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                self._head = head
                self.summaries.rollback()
                raise
            try:
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                self._head = head
                self.summaries.rollback()
                raise
            self.summaries.commit()
            if self._appended:
                self._cond.notify_all()
            callbacks, self._after_commit = self._after_commit, []
        # Outside the journal lock: callbacks take other locks (session cache, pending waiters).
        for callback in callbacks:
            callback()

    def after_commit(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` after the current transaction committed (never after a rollback)."""
        self._after_commit.append(callback)

    def insert(self, db: sqlite3.Connection, kind: str, body: dict[str, Any], session_id: str | None = None) -> int:
        """Append one record inside ``transaction()``; returns its ``seq`` (the head for a counted hook record)."""
        if kind not in KINDS:
            raise JournalError("kind_invalid")
        if session_id is None and kind not in VM_LEVEL_KINDS:
            raise JournalError("session_required")
        if kind in contentfree.KINDS:
            body = dict(contentfree.record_body(kind, body))
        self._check(kind, body)
        if session_id is not None:
            if self.summaries.enabled and counted(kind, body):
                summary = self.summaries.count(session_id, body, self._clock.now())
                return self._head if summary is None else self._summary(db, session_id, summary)
            if kind in FLUSHING_KINDS:
                summary = self.summaries.take(session_id)
                if summary is not None:
                    self._summary(db, session_id, summary)
        return self._write(db, kind, body, session_id)

    def _check(self, kind: str, body: dict[str, Any]) -> None:
        if self._schemas is not None:
            found = self._schemas.errors(f"guest/journal/{kind}.json", body)
            if found:
                raise JournalError("body_invalid", pointers(found))

    def _summary(self, db: sqlite3.Connection, session_id: str, body: dict[str, Any]) -> int:
        self._check("session.hook", body)
        return self._write(db, "session.hook", body, session_id)

    def _write(self, db: sqlite3.Connection, kind: str, body: dict[str, Any], session_id: str | None) -> int:
        text = canonical(body)
        if session_id is not None and self.sealer is not None:
            try:
                text = self.sealer.record(session_id, kind, text)
            except journalseal.Locked:
                raise JournalError("folder_locked") from None
        cursor = db.execute(
            "INSERT INTO journal (ts, session_id, kind, body) VALUES (?, ?, ?, ?)",
            (iso_ms(self._clock.now()), session_id, kind, text),
        )
        seq = int(cursor.lastrowid or 0)
        self._head = seq
        self._appended = True
        return seq

    def body(self, session_id: str | None, kind: str, stored: str) -> Any:
        """A stored body as the guest reads it back: a sealed one opened with the session's key (``journalseal``; an
        empty object when it does not open), any other parsed."""
        if session_id is None or self.sealer is None:
            return json.loads(stored)
        return self.sealer.body(session_id, kind, stored)

    def append(self, kind: str, body: dict[str, Any], session_id: str | None = None) -> int:
        with self.transaction() as db:
            return self.insert(db, kind, body, session_id)

    def flush_summaries(self, every: bool = False) -> int:
        """Write the hook summaries that are due (``every``: all of them); returns their number."""
        with self._cond:
            if not (self.summaries.sessions if every else self.summaries.due(self._clock.now())):
                return 0
            with self.transaction() as db:
                sessions = self.summaries.sessions if every else self.summaries.due(self._clock.now())
                for session_id in sessions:
                    body = self.summaries.take(session_id)
                    assert body is not None
                    self._summary(db, session_id, body)
            return len(sessions)

    def wait_closed(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds (or until a commit appended records); True once the journal is closed."""
        with self._cond:
            if not self._closed:
                self._cond.wait(timeout)
            return self._closed

    def read(self, after: int, limit: int, wait: float = 0) -> tuple[list[dict[str, Any]], int]:
        limit = max(1, min(limit, MAX_LIMIT))
        deadline = time.monotonic() + max(0.0, min(wait, MAX_WAIT_SECONDS))
        with self._cond:
            while True:
                if self._closed:
                    rows = []
                    break
                rows = self._db.execute(
                    "SELECT seq, ts, session_id, kind, body FROM journal WHERE seq > ? ORDER BY seq LIMIT ?",
                    (after, limit),
                ).fetchall()
                remaining = deadline - time.monotonic()
                if rows or remaining <= 0:
                    break
                self._cond.wait(remaining)
            records = [
                {"seq": seq, "ts": ts, "session_id": session, "kind": kind, "body": json.loads(body)}
                for seq, ts, session, kind, body in rows
            ]
            return records, self._head

    def ack(self, through: int) -> None:
        """Acknowledge everything up to ``through``. Acknowledgements are cumulative: only the records after the
        highest one acknowledged so far are touched, so an ack costs what it acknowledges, not the length of the
        journal (HOT-55: the records stay 24 h and every ack used to read all of them). An ack at or behind the last one
        opens no write transaction."""
        with self._cond:  # the lock of every transaction (re-entrant): the check and the update see the same _acked
            if through <= self._acked:
                return
            with self.transaction() as db:
                if through > self._head:
                    raise JournalError("state_conflict")
                db.execute(
                    "UPDATE journal SET acked_at = ? WHERE seq > ? AND seq <= ? AND acked_at IS NULL",
                    (self._clock.now(), self._acked, through),
                )
                self.after_commit(lambda: self._acked_through(through))

    def _acked_through(self, through: int) -> None:
        with self._cond:
            self._acked = max(self._acked, through)

    def prune(self) -> int:
        with self.transaction() as db:
            cursor = db.execute(
                "DELETE FROM journal WHERE acked_at IS NOT NULL AND acked_at <= ?",
                (self._clock.now() - RETENTION_SECONDS,),
            )
            return cursor.rowcount

    def prune_pending(self) -> list[str]:
        cutoff = iso_ms(self._clock.now() - PENDING_SECONDS)
        with self.transaction() as db:
            expired = db.execute(
                "SELECT id, session_id FROM pending WHERE state = 'waiting' AND created_at <= ? ORDER BY id", (cutoff,)
            ).fetchall()
            for pending_id, session_id in expired:
                db.execute("DELETE FROM pending WHERE id = ?", (pending_id,))
                self.insert(db, "guest.error", {"code": "pending_expired"}, session_id)
            db.execute("DELETE FROM pending WHERE state = 'answered' AND answered_at <= ?", (cutoff,))
        return [pending_id for pending_id, _ in expired]

    def close(self, flush: bool = False) -> None:
        """Close the journal; ``flush`` first writes every counted hook record under the journal lock, so no hook
        counted by another thread can fall between the flush and the close (it is closed also when that fails)."""
        with self._cond:
            if self._closed:
                return
            try:
                if flush:
                    self.flush_summaries(every=True)
            finally:
                self._closed = True
                self._closing.set()
                self._cond.notify_all()
                self._db.close()
                with self._checkpoint_lock:  # never while a checkpoint runs on it
                    if self._checkpointer is not None:
                        self._checkpointer.close()
                        self._checkpointer = None

    def checkpoint(self) -> None:
        """Copy the WAL into the database on a connection of its own (`PRAGMA wal_checkpoint(PASSIVE)`), never under
        the journal's lock: the flush to the disk a checkpoint needs does not hold up a commit (HOT-51 stage 2); a
        passive checkpoint does not wait for the writers either. Its own lock keeps `close` from closing the
        connection while it runs, and a closed journal opens none."""
        with self._checkpoint_lock:
            if self._closed:
                return
            if self._checkpointer is None:
                self._checkpointer = sqlite3.connect(self._path, isolation_level=None, check_same_thread=False)
                self._checkpointer.execute("PRAGMA synchronous = NORMAL")
            self._checkpointer.execute("PRAGMA wal_checkpoint(PASSIVE)")

    def truncate(self) -> None:
        """Copy the whole WAL into the database and empty it (`PRAGMA wal_checkpoint(TRUNCATE)`) on the journal's own
        connection under its lock, after a purge (ADR-776): the WAL's frames still hold the deleted rows. Rare, so the
        flush under the lock is acceptable; a closed journal does nothing."""
        with self._cond:
            if self._closed:
                return
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
