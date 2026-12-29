"""One thread opens every connection of the served hub's pools (ADR-2721 decision 9, ADR-1191).

psycopg_pool opens connections in worker threads of each pool, several at once, and after an attempt that failed it
waits one second, then twice as long each time; it finds a broken idle connection only when a borrower meets it. So
after a restart of the database the first requests waited for the connections: for the warm-up of each, for that of the
others, and after an outage of eight seconds for up to seven seconds more. `Opener` replaces the opening alone:

- It watches the sockets of the connections. When the server closes one, it has the pool check its idle connections at
  once (`ConnectionPool.check`), before a borrower meets a broken one.
- It opens one connection at a time. While the database does not answer it tries again every `RETRY_SECONDS`; then it
  opens the others one after the other, with a pause of `PAUSE_SECONDS` in which the requests get the processor, or
  without one while a borrower waits.
- A connection that replaces a broken one, or that a borrower waits for, is lent without the warm-up. While nobody waits
  it gets eight small reads of the system catalogs first (`agent_hub.db.pool.configure_cold`), which end at the first
  borrower that waits. When one waits already as the first connection after a restart opens, a thread reads them on a
  connection of its own beside it (`agent_hub.db.pool.read_beside`), and the pools' last connection waits for the end
  of that one, so the hub never holds more than before.
- The connections opened before the hub serves, and later those that replace one that reached its age, are warmed.
  The latter also get the preparation their lane was given (`Lane.prepare`, `agent_hub.device.rehearsal`), so no
  request does it.

The pools stay psycopg_pool's: they decide how many connections there are and ask for each one. They ask through the
connection class (`ServedConnection.connect`), which waits here for its turn. All of it is the public interface of
psycopg and psycopg_pool; what it relies on beyond the documentation - a worker may wait in `connect`, and an error of
`connect` alone starts the library's own pauses - is why the version of psycopg_pool is pinned
(`tests/platform/hub/db/test_opener.py`)."""

from __future__ import annotations

import logging
import select
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, InvalidStateError
from contextlib import suppress
from functools import partial
from typing import Any, Self, cast

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.http.timing import TimedConnection

LOG = logging.getLogger("agent_hub.db")
Connection = psycopg.Connection[Any]

RETRY_SECONDS = 0.02
"""The time between two attempts while the database does not answer."""

PAUSE_SECONDS = 0.03
"""The pause after an opened connection while no borrower waits: ten connections opened without one took the processor
from the first requests (measured on one core, ADR-2721)."""

STEP_SECONDS = 0.002
"""How often the pause looks for a borrower that waits; also the time the pool gets to lend the connection just
opened before the next look."""

EVENTS = select.POLLHUP | select.POLLERR | getattr(select, "POLLRDHUP", 0)
"""The signs of a connection the server closed. `POLLRDHUP` (Linux) comes with the end of the stream; answers a
borrower has not read yet are no sign."""


class Stopped(psycopg.OperationalError):
    """The hub closes its pools: no connection is opened any more."""


class Lane:
    """One pool of the served hub, with what `Opener` knows of it; only the opener's thread reads and writes it, except
    `asked` (a deque, safe between threads), `pool` (set once, before the pool opens) and `prepare` (set once, before
    the hub serves: `agent_hub.db.pool.HubPool.prepare_later`)."""

    def __init__(self, opener: Opener) -> None:
        self.opener = opener
        self.pool: ConnectionPool[Connection] | None = None
        self.prepare: Callable[[Connection], None] | None = None
        """What a warmed connection of the lane gets as well before it is lent; None at the start of the hub."""
        self.asked: deque[tuple[Callable[[], Connection], Future[Connection]]] = deque()
        self.connections: list[Connection] = []
        self.broken = 0
        """The connections that broke and are not replaced yet: as many of the next ones are lent cold."""

    def stat(self, name: str) -> int:
        """One of the pool's own figures (`ConnectionPool.get_stats`)."""
        return 0 if self.pool is None else self.pool.get_stats().get(name, 0)

    @property
    def waiting(self) -> int:
        return self.stat("requests_waiting")


class ServedConnection(TimedConnection):
    """The connection class of the served hub's pools: `connect` waits until the opener of `lane` opened it. The pool
    passes `lane` with the parameters of the connection (`kwargs` of `ConnectionPool`)."""

    @classmethod
    def connect(cls, conninfo: str = "", *, lane: Lane, **kwargs: Any) -> Self:  # type: ignore[override]
        return cast(Self, lane.opener.ask(lane, partial(super().connect, conninfo, **kwargs)))


class Opener:
    """The thread of the module docstring. `warm` and `cold` set up a new connection with and without the warm-up;
    `cold` also gets a function that says whether a borrower waits. `beside` reads the catalogs on a connection that is
    closed afterwards (`_read_beside`). The hub calls `serve` once its pools are open and `stop` before it closes
    them."""

    def __init__(
        self,
        *,
        warm: Callable[[Connection], None],
        cold: Callable[[Connection, Callable[[], bool]], None],
        beside: Callable[[Connection], None] | None = None,
    ) -> None:
        self.warm = warm
        self.cold = cold
        self.beside = beside
        self._helper: threading.Thread | None = None
        self.lanes: list[Lane] = []
        self.serving = False
        self.stopped = threading.Event()
        self.down_since: float | None = None
        self._due = 0.0
        self._look = 0.0
        self._wake, self._woken = socket.socketpair()
        self._wake.setblocking(False)
        self._woken.setblocking(False)
        self.thread = threading.Thread(target=self._run, name="agent-hub-opener", daemon=True)

    def lane(self) -> Lane:
        """A lane for one pool; the pool is set before it opens."""
        lane = Lane(self)
        self.lanes = [*self.lanes, lane]
        return lane

    def start(self) -> None:
        self.thread.start()

    def serve(self) -> None:
        """The hub serves from now on: the openings leave room for its requests."""
        self.serving = True

    def ask(self, lane: Lane, connect: Callable[[], Connection]) -> Connection:
        """A new connection for `lane`, set up and idle; called in a worker of its pool, which waits for it."""
        answer: Future[Connection] = Future()
        lane.asked.append((connect, answer))
        if self.stopped.is_set():
            self._refuse()
        self._notify()
        return answer.result()

    def stop(self, timeout: float = 5.0) -> None:
        """End the thread and refuse what is still asked for, so that no worker of a pool waits any longer."""
        if self.stopped.is_set():
            return
        self.stopped.set()
        self._refuse()
        self._notify()
        if self.thread.is_alive():
            self.thread.join(timeout)
        if self._helper is not None:
            self._helper.join(timeout)

    def _notify(self) -> None:
        with suppress(OSError):  # full: the thread wakes anyway; closed: it has ended
            self._wake.send(b"\0")

    def _refuse(self) -> None:
        for lane in self.lanes:
            for _, answer in list(lane.asked):
                with suppress(InvalidStateError):  # answered meanwhile
                    answer.set_exception(Stopped("the hub closes its connections"))

    def _run(self) -> None:
        try:
            while not self.stopped.is_set():
                try:
                    self._turn()
                except Exception:  # the hub gets no connection without this thread
                    LOG.exception("opening the hub's connections failed; trying again")
                    self.stopped.wait(RETRY_SECONDS)
        finally:
            self._wake.close()
            self._woken.close()

    def _turn(self) -> None:
        for known in self.lanes:
            self._forget_closed(known)
        lane = self._next()
        now = time.monotonic()
        if lane is None:
            self._watch(None)
        elif self._full():
            self._watch(STEP_SECONDS)
        elif now >= self._due or (now >= self._look and lane.waiting):
            self._open(lane)
        elif now < self._look:
            self._watch(self._look - now)
        else:
            self._watch(min(self._due - now, STEP_SECONDS))

    def _next(self) -> Lane | None:
        """The lane the next connection is for: where most borrowers wait, then where the fewest connections are idle,
        then the lane added last (the browser's calls)."""
        asking = [lane for lane in reversed(self.lanes) if lane.asked]
        if len(asking) < 2:
            return asking[0] if asking else None
        return min(asking, key=lambda lane: (-lane.waiting, lane.stat("pool_available")))

    def _wanted(self) -> bool:
        """Whether a borrower of any lane waits: this one thread opens the connections of all of them."""
        return any(lane.waiting for lane in self.lanes)

    def _full(self) -> bool:
        """Whether one more connection beside that of `_read_beside` would exceed what the pools hold together."""
        if self._helper is None or not self._helper.is_alive():
            return False
        most = sum(lane.pool.max_size for lane in self.lanes if lane.pool is not None)
        return sum(len(lane.connections) for lane in self.lanes) + 1 >= most

    def _read_beside(self, connect: Callable[[], Connection]) -> None:
        """Run `beside` in a thread on a connection of its own, which `connect` opens and which is closed at the end: a
        borrower that waits gets the first connection at once, and its first statement finds in the memory of the
        database what this one has read by then. An error of it costs that gain alone."""
        beside = self.beside
        if beside is None or (self._helper is not None and self._helper.is_alive()):
            return

        def read() -> None:
            try:
                connection = connect()
                try:
                    beside(connection)
                finally:
                    connection.close()
            except Exception as error:
                LOG.info("reading the catalogs beside the first connection ended: %s", error)

        self._helper = threading.Thread(target=read, name="agent-hub-catalogs", daemon=True)
        self._helper.start()

    def _open(self, lane: Lane) -> None:
        connect, answer = lane.asked[0]
        cold = self.serving and (lane.broken > 0 or lane.waiting > 0)
        connection: Connection | None = None
        try:
            connection = connect()
            if cold:
                if not any(known.connections for known in self.lanes) and self._wanted():
                    self._read_beside(connect)
                self.cold(connection, self._wanted)
            else:
                self.warm(connection)
            if lane.prepare is not None and not cold:
                lane.prepare(connection)
        except Exception as error:
            lost = isinstance(error, psycopg.OperationalError) or (connection is not None and connection.closed)
            if connection is not None:
                connection.close()
            if lost:
                self._failed(error)
                return
            lane.asked.popleft()
            self._answer(answer, error)
            return
        lane.asked.popleft()
        if cold and lane.broken:
            lane.broken -= 1
        now = time.monotonic()
        if self.down_since is not None:
            LOG.info("the database answers again after %.0f ms", (now - self.down_since) * 1000)
            self.down_since = None
        self._look = now + STEP_SECONDS if self.serving else now
        self._due = now + PAUSE_SECONDS if self.serving else now
        if self._answer(answer, connection):
            lane.connections.append(connection)
        else:  # refused meanwhile
            connection.close()

    def _failed(self, error: Exception) -> None:
        now = time.monotonic()
        if self.down_since is None:
            self.down_since = now
            LOG.warning("the database does not answer, trying again every %.0f ms: %s", RETRY_SECONDS * 1000, error)
        self._look = self._due = now + RETRY_SECONDS

    @staticmethod
    def _answer(answer: Future[Connection], result: Connection | Exception) -> bool:
        try:
            if isinstance(result, Exception):
                answer.set_exception(result)
            else:
                answer.set_result(result)
        except InvalidStateError:
            return False
        return True

    @staticmethod
    def _forget_closed(lane: Lane) -> None:
        """Drop the connections closed since the last turn, and count those the server closed."""
        lane.broken += sum(connection.broken for connection in lane.connections)
        lane.connections = [connection for connection in lane.connections if not connection.closed]

    def _watch(self, seconds: float | None) -> None:
        """Wait at most `seconds` (None: until something happens) for a new request for a connection or for the end of
        one, and have the pool of an ended one check its idle connections."""
        poller = select.poll()
        poller.register(self._woken, select.POLLIN)
        found: dict[int, tuple[Lane, Connection]] = {}
        for lane in self.lanes:
            for connection in lane.connections:
                try:
                    number = connection.fileno()
                except psycopg.OperationalError:  # closed since `_forget_closed`, which finds it in the next turn
                    continue
                found[number] = (lane, connection)
                poller.register(number, EVENTS)
        events = poller.poll(None if seconds is None else max(seconds * 1000, 1))
        # a socket closed on this side since then reports POLLNVAL alone
        ended = {number for number, event in events if event & (EVENTS | select.POLLIN)}
        if self._woken.fileno() in ended:
            with suppress(BlockingIOError):
                self._woken.recv(4096)
        hit = [found[number] for number in ended if number in found]
        for lane, connection in hit:
            # no longer watched: a borrower may still hold it, and its socket would report the same end again
            lane.connections.remove(connection)
            lane.broken += 1
        for lane in self.lanes:
            if lane.pool is not None and any(item is lane for item, _ in hit):
                lane.pool.check()
