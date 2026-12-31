"""The watch of what the hub's own work waits for in the database (#4724; 08-monitoring.md section 3): a thread of its
own with a connection of its own, so it sees a standstill in which every worker and every connection of the pools waits.

A statement that waits writes its line only when it ends, and the log of the process reaches back a few minutes under
load. So the watch keeps what it sees in `hub.hub_wait` (migration `20261231143000_hub_wait`), a ring of `SLOTS` rows,
one per minute, kind, subject and holder, which every look of that minute raises. Every `TICK_SECONDS` it looks for

- `lock`: an advisory lock or a transaction (a row it changed or locked) somebody has waited for longer than
  `WAIT_SECONDS`, or waits for while the holder's transaction has run for longer than that - the queue and many jobs
  give up a wait after a moment, so a holder that stops only them is named as well: how many wait, the longest wait,
  the work of this process that holds it (`agent_hub.db.holders`), how long its transaction has run, its state (`idle
  in transaction`: the work computes or waits elsewhere while it holds the lock) and where its thread is;
- `queue`: rows of `hub.access_pending` are due and none has been closed for longer than `STILL_SECONDS`
  (`agent_hub.models.pending_figures`): how many are due, and which thread works on the queue and where it is, else
  where the notification worker is, which should.

Code locations, names of routes and jobs, counts and times only. A failure is counted
(`agent_hub.http.timing.Timings.failures`), the connection opened anew at the next look, and none stops the hub. The
hub's textfile names the longest waits of the last minutes from the same rows (`lines`).
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import FrameType
from typing import Any, LiteralString

import psycopg

from agent_hub.db import holders
from agent_hub.http import timing
from agent_hub.models import pending_figures

Connection = psycopg.Connection[Any]
TICK_SECONDS = 2.0
WAIT_SECONDS = 3.0
"""How long a wait for a lock, or the transaction that holds one somebody waits for, runs before the watch keeps it."""
STILL_SECONDS = 30.0
"""How long the queue closes nothing before the watch keeps it."""
SLOTS = 2000
"""The rows of the ring (`hub_wait_slot_check`)."""
RECENT_SECONDS = 120.0
"""The rows the textfile names: two of its writes."""
OWNER = "lock_watch"
LOCK, QUEUE = "lock", "queue"
QUEUE_SUBJECT = "access_pending"
QUEUE_MODULE = "agent_hub.models.pending"
WORKER_THREAD = "access-decisions"
"""The name the thread of these decisions begins with (`agent_hub.notifications.signals.DECISIONS`)."""
PLACE_FRAMES = 8
"""The innermost frames of the hub's own code that name the place of a thread."""
PLACE_BYTES = 1024
ELSEWHERE = "another process"
"""The holder when this process lent no connection for it: a command of the operator, another hub process."""

SESSION: LiteralString = (
    "SET statement_timeout = '2s'; SET lock_timeout = '100ms'; SET synchronous_commit = off;"
    " SET application_name = 'agent-hub-watch'"
)
WAITS: LiteralString = (
    "WITH l AS MATERIALIZED (SELECT pid, granted, waitstart, CASE WHEN locktype = 'transactionid' THEN 'row'"
    " WHEN objsubid = 1 THEN 'advisory:' || ((classid::bigint << 32) | objid::bigint)"
    " ELSE 'advisory:' || classid || ':' || objid END AS subject, transactionid::text AS changed"
    " FROM pg_catalog.pg_locks WHERE locktype = 'transactionid' OR (locktype = 'advisory' AND database ="
    " (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database()))),"
    " w AS (SELECT subject, changed, count(*) AS waiting,"
    " COALESCE(max(EXTRACT(epoch FROM clock_timestamp() - waitstart)), 0)::float8 AS waited"
    " FROM l WHERE NOT granted GROUP BY subject, changed)"
    " SELECT DISTINCT ON (w.subject, w.changed) w.subject, w.waiting, w.waited, a.pid, COALESCE(a.state, ''),"
    " COALESCE(EXTRACT(epoch FROM clock_timestamp() - a.xact_start), 0)::float8"
    " FROM w LEFT JOIN l AS h ON h.granted AND h.subject = w.subject AND h.changed IS NOT DISTINCT FROM w.changed"
    " LEFT JOIN pg_catalog.pg_stat_activity a ON a.pid = h.pid"
    " WHERE w.waited >= %(bound)s OR EXTRACT(epoch FROM clock_timestamp() - a.xact_start) >= %(bound)s"
    " ORDER BY w.subject, w.changed, a.xact_start"
)
"""Every lock waited for longer than a bound, or waited for at all while its holder's transaction has run for longer,
with that holder, the oldest one of a shared lock: the advisory locks of the hub's database, and the transactions the
waiters of a row wait for."""
RAISE: LiteralString = (
    "UPDATE hub.hub_wait SET samples = samples + 1, waiting = GREATEST(waiting, %(waiting)s), seen_at = %(now)s,"
    " waited_seconds = GREATEST(waited_seconds, %(waited)s), held_seconds = GREATEST(held_seconds, %(held)s),"
    " holder_state = %(state)s, place = %(place)s WHERE minute = date_trunc('minute', %(now)s::timestamptz)"
    " AND kind = %(kind)s AND subject = %(subject)s AND holder = %(holder)s"
)
ADD: LiteralString = (
    "INSERT INTO hub.hub_wait (slot, minute, kind, subject, holder, holder_state, place, samples, waiting,"
    " waited_seconds, held_seconds, seen_at) VALUES (%(slot)s, date_trunc('minute', %(now)s::timestamptz), %(kind)s,"
    " %(subject)s, %(holder)s, %(state)s, %(place)s, 1, %(waiting)s, %(waited)s, %(held)s, %(now)s)"
    " ON CONFLICT (slot) DO UPDATE SET minute = EXCLUDED.minute, kind = EXCLUDED.kind, subject = EXCLUDED.subject,"
    " holder = EXCLUDED.holder, holder_state = EXCLUDED.holder_state, place = EXCLUDED.place,"
    " samples = EXCLUDED.samples, waiting = EXCLUDED.waiting, waited_seconds = EXCLUDED.waited_seconds,"
    " held_seconds = EXCLUDED.held_seconds, seen_at = EXCLUDED.seen_at"
)
"""Take the next place of the ring, which holds the oldest row once the ring is full."""
LAST: LiteralString = "SELECT slot FROM hub.hub_wait ORDER BY seen_at DESC, slot DESC LIMIT 1"
RECENT: LiteralString = "SELECT kind, max(waited_seconds)::float8 FROM hub.hub_wait WHERE seen_at > %s GROUP BY kind"


@dataclass(frozen=True)
class Seen:
    """One find of a look."""

    kind: str
    subject: str
    holder: str
    state: str
    place: str
    waiting: int
    waited: float
    held: float


def place(thread: int | None) -> str:
    """Where `thread` is now in the hub's own code: `module.function:line` of its innermost `PLACE_FRAMES` frames there,
    innermost first; empty for a thread that does not run."""
    frame: FrameType | None = None if thread is None else sys._current_frames().get(thread)
    found: list[str] = []
    while frame is not None and len(found) < PLACE_FRAMES:
        module = str(frame.f_globals.get("__name__", ""))
        if module.startswith("agent_hub.") and not module.startswith(("agent_hub.http.timing", "agent_hub.db.pool")):
            found.append(f"{module}.{frame.f_code.co_name}:{frame.f_lineno}")
        frame = frame.f_back
    return " < ".join(found)[:PLACE_BYTES]


def held(connection: Connection) -> list[Seen]:
    """The locks somebody waits for of which the wait or the holder's transaction is longer than `WAIT_SECONDS`."""
    found = []
    for subject, waiting, waited, pid, state, ran in connection.execute(WAITS, {"bound": WAIT_SECONDS}).fetchall():
        holder = None if pid is None else holders.holding(int(pid))
        name = ELSEWHERE if holder is None else holder.name[:256]
        where = place(None if holder is None else holder.thread)
        found.append(Seen(LOCK, subject, name, state, where, int(waiting), float(waited), float(ran)))
    return found


def _at_work() -> tuple[str, str]:
    """The thread that works on the queue and its place, else the notification worker and what it does instead."""
    threads = {thread.ident: thread.name for thread in threading.enumerate() if thread.ident is not None}
    places = {ident: place(ident) for ident in threads}
    for ident, where in places.items():
        if f"{QUEUE_MODULE}." in where:
            return threads[ident], where
    for ident, name in threads.items():
        if name.startswith(WORKER_THREAD):
            return name, places[ident]
    return "nobody", ""


def still(connection: Connection, progress: pending_figures.Progress, now: datetime) -> list[Seen]:
    """The queue of the access decisions while it has closed nothing for longer than `STILL_SECONDS`."""
    row = connection.execute(pending_figures.DUE_SQL, (now,)).fetchone()
    due = 0 if row is None else int(row[0])
    waited = progress.still(due, now)
    if waited < STILL_SECONDS:
        return []
    name, where = _at_work()
    return [Seen(QUEUE, QUEUE_SUBJECT, name, "idle" if not where else "active", where, due, waited, waited)]


def recent(connection: Connection, now: datetime) -> dict[str, float]:
    """Per kind the longest wait the watch kept within the last `RECENT_SECONDS`, 0 without one."""
    since = now - timedelta(seconds=RECENT_SECONDS)
    found = {str(kind): float(waited) for kind, waited in connection.execute(RECENT, (since,)).fetchall()}
    return {kind: found.get(kind, 0.0) for kind in (QUEUE, LOCK)}


def lines(connection: Connection, now: datetime) -> list[str]:
    """The series of the hub's textfile: both kinds always, 0 while nothing waits."""
    return [
        "# HELP agent_hub_wait_seconds Longest wait of the hub's own work in the database, last 2 minutes.",
        "# TYPE agent_hub_wait_seconds gauge",
        *(
            f'agent_hub_wait_seconds{{kind="{kind}"}} {round(waited, 3)}'
            for kind, waited in recent(connection, now).items()
        ),
    ]


class LockWatch:
    """The watch of one served hub (module docstring). `connect` opens its connection, None while the hub has no
    database yet."""

    def __init__(
        self,
        connect: Callable[[], Connection | None],
        *,
        progress: pending_figures.Progress | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._connect = connect
        self._progress = progress if progress is not None else pending_figures.Progress(pending_figures.PROGRESS)
        self._clock = clock
        self._connection: Connection | None = None
        self._slot = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Run the watch in a thread of its own until `stop`."""
        self._thread = threading.Thread(target=self._run, name="agent-hub-lock-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End the watch's thread and its connection."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._close()

    def _run(self) -> None:
        while not self._stop.wait(TICK_SECONDS):
            self.tick()

    def _close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    def _opened(self) -> Connection | None:
        if self._connection is None and (connection := self._connect()) is not None:
            connection.execute(SESSION, prepare=False)
            last = connection.execute(LAST).fetchone()
            self._slot = 0 if last is None else (int(last[0]) + 1) % SLOTS
            self._connection = connection
        return self._connection

    def tick(self) -> None:
        """One look (module docstring); never raises."""
        try:
            with timing.attributed(OWNER, "thread"):
                connection = self._opened()
                if connection is None:
                    return
                now = self._clock()
                for seen in [*held(connection), *still(connection, self._progress, now)]:
                    self._keep(connection, seen, now)
        except Exception:
            timing.TIMINGS.failed()
            self._close()

    def _keep(self, connection: Connection, seen: Seen, now: datetime) -> None:
        values: Mapping[str, Any] = {**seen.__dict__, "now": now, "slot": self._slot}
        if connection.execute(RAISE, values).rowcount == 0:
            connection.execute(ADD, values)
            self._slot = (self._slot + 1) % SLOTS
