"""Which reconciliations a reader has under way now, said at the database (ADR-4716 section 4).

A reconciliation that a later one overtook is dropped, and its reader has to know whether the later one still works: it
may run in another process, and its mark comes only after every pull request it queued is written, however long that
takes (`agent_hub.pulls.reader.Reconciling`). No time decides that. Each reader says it itself (`UnderWay`): while a
reconciliation is under way it holds a session-level advisory lock of that read, shared, since two readers may begin at
one time. Who wants to know asks for the same lock exclusively (`abandoned`).

- **The lock names the read** (`Read`): the repository and the time the read began, which is the `read_at` its first
  page writes into `hub.core_repo`. So the row names the lock of the read that overtook a dropped one, and an older
  read of a third reader, which covers nothing, never answers for it.
- **One connection per reader**, borrowed from the reader's own pool while it holds at least one lock and given back
  with the last one; one session holds the locks of every repository.
- **It ends with the work**: `keep` brings the locks to exactly the reads the reader names, so no path of the
  reader has to remember an unlock. A process that ends, however it ends, loses its session and every lock with it.
- **It never stops a reader**: a connection that is not there within `BORROW_SECONDS`, a lock not granted within
  `LOCK_TIMEOUT` and a session that broke are logged, and the reader reads without. The next `keep` takes them again.
  Without its lock a reconciliation looks abandoned, so a dropped one is repeated: one request more, never a silence.
- **Only the newest first page is asked for.** A read that has not written its first page yet is not seen, since the
  row does not name it, and neither is one whose row a still later read has taken and given up: a repeat may then run
  beside it. A process of a release before this key holds the repository's lock without a time and looks abandoned to
  one that asks for the read, while both run. Each costs one request per dropped reconciliation, never a silence.
- No `idle_session_timeout` is set on the session: it is idle while its reader waits for GitHub, and that is no sign of
  an end. A process that stands still without ending therefore keeps its locks; the other reader's own next
  reconciliation, one period later, does not ask for them.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import advisory

LOG = logging.getLogger("agent_hub.pulls")
Read = tuple[UUID, datetime]
"""A reconciliation: its repository and when it began."""
HOLD = "SELECT pg_advisory_lock_shared(hashtextextended('core_repo_reconcile:' || %s::text, 0))"
RELEASE = "SELECT pg_advisory_unlock_shared(hashtextextended('core_repo_reconcile:' || %s::text, 0))"
PROBE = "SELECT pg_try_advisory_xact_lock(hashtextextended('core_repo_reconcile:' || %s::text, 0))"
LOCK_TIMEOUT = "80ms"
"""The longest wait for one lock. Only a probe stands in its way, for the few statements left of its transaction; a mere
try would fail beside one and leave the reconciliation without its lock."""
BORROW_SECONDS = 1.0
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _name(read: Read) -> str:
    """The lock's name of a read: the repository and the whole microseconds from 1970 to its begin. They are counted
    without a float, and PostgreSQL keeps a time to the microsecond, so the begin read back from `hub.core_repo.read_at`
    gives the same name in every process, whatever time zone its session shows."""
    repo_id, began = read
    return f"{repo_id}:{(began - _EPOCH) // timedelta(microseconds=1)}"


def abandoned(connection: Any, repo_id: UUID, began: datetime) -> bool:
    """Whether no reader works on the reconciliation of the repository begun at `began` any more. A reader writes its
    mark before it gives its lock back, so what the caller reads after a True holds the mark of that reconciliation if
    it completed. The lock the question takes ends with the transaction of `connection`; of two questions at once one
    may hear False and asks again in its next pass."""
    return bool(connection.execute(PROBE, (_name((repo_id, began)),)).fetchone()[0])


class UnderWay:
    """The locks of one reader (module docstring). `held` are the reads it holds one for."""

    def __init__(self) -> None:
        self.held: set[Read] = set()
        self.session: Any = None
        """The borrowed connection that holds the locks; None while there is none."""
        self._pool: Any = None
        self._lock = threading.Lock()  # a stop releases beside a running pass

    def keep(self, pool: Any, wanted: AbstractSet[Read]) -> None:
        """Hold the locks of exactly the reads `wanted`, with a connection of `pool` where there is none yet; it
        never raises. A session that broke since is noticed here, and its locks are taken again."""
        with self._lock:
            if self.session is not None and not self._alive():
                self._end()
            for read in sorted(self.held - wanted):
                name = _name(read)
                if not advisory.unlock(self.session, RELEASE, (name,), key=name, owner="pulls.reconcile"):
                    self._end()  # every lock of the session went with its connection
                    break
                self.held.discard(read)
            if wanted - self.held:
                self._take(pool, wanted - self.held)
            if self.session is not None and not self.held:
                self._give_back()

    def release(self) -> None:
        """Give every lock and the connection back: the reader reconciles nothing any more."""
        self.keep(None, frozenset())

    def _alive(self) -> bool:
        try:
            with self.session.transaction():
                self.session.execute("SELECT 1")
        except Exception:
            LOG.warning("pulls.reconcile: the session of the reconciliations under way broke", exc_info=True)
            return False
        return True

    def _take(self, pool: Any, reads: AbstractSet[Read]) -> None:
        try:
            if self.session is None:
                self.session, self._pool = pool.getconn(timeout=BORROW_SECONDS), pool
            for read in sorted(reads):
                try:
                    with self.session.transaction():
                        self.session.execute("SELECT set_config('lock_timeout', %s, true)", (LOCK_TIMEOUT,))
                        self.session.execute(HOLD, (_name(read),))
                except psycopg.errors.LockNotAvailable:
                    LOG.warning("pulls.reconcile repo=%s is read without its lock: not granted in time", read[0])
                else:
                    self.held.add(read)
        except Exception:
            LOG.warning("pulls.reconcile: repositories are read without their locks", exc_info=True)
            self._end()

    def _end(self) -> None:
        """The session is broken, or what it holds is not known: close it, so the server frees its locks."""
        self.held.clear()
        if self.session is not None:
            self.session.close()
            self._give_back()

    def _give_back(self) -> None:
        session, pool = self.session, self._pool
        self.session = self._pool = None
        pool.putconn(session)
