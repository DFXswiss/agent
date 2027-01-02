"""The device calls that take the audit lock wait for their turn in the process (ADR-1191, task 01a2cba7).

The lock of the audit chain is one for the whole hub and held to the commit, so its writers run one after the other
however many of them wait. A device call that waited for it in the database held a worker thread and one of the
connections of the device pool (`agent_hub.db.pool.DEVICE_POOL_MAX`) meanwhile. With more devices reporting at once
than connections, every other device call - the state, a work start, a pull - waited for a thread or a connection
behind writers it has nothing to do with (production, 2026-12-31: 13 s of thread wait beside 47 ms of database time).

`Turns.run` hands the work over only when it is its turn: the wait before it holds no thread, no connection and no lock
request. The order is that of the calls. It is no limit of what the hub stores: only one of these transactions
runs behind the lock at a time, and the turns keep the next ones ready.

The kinds have turns of their own, so a registration, whose session waits for the answer, never waits behind the
pushes of all devices: `PUSHES` for the outbox pushes whose items may take the lock
(`agent_hub.outbox.process.audits`), `REGISTRATIONS` for `POST /v1/device/operations` and for the steps of a start
that come ahead of the outbox, whose session waits as well (`agent_hub.outbox.ahead`). Together they hold at most half
of the device pool. The registrations have the most turns: with three of them each held its turn for about two seconds
and waited for the lock in nearly all of them, so they let no more than about 86 a minute through, as many as arrive,
and a queue never ended (production, 2027-01-02: 50 s before the turn). `WRITERS` is for the other device calls that
take the lock on their way (`agent_hub.http.timing.WRITER_ROUTES`: the involvement in a pull request, its link, its
watch, its outcome and the commit of a context): without turns they held the other half while they waited, and every
read of a device waited behind them. With them connections stay free for the calls that never wait for the lock. That
an item of any other push is refused, which leaves an audit row too, shows only while the push runs: it takes the lock
without waiting, and while another transaction holds it the push gives its thread and its connection back and goes on
in its turn (`agent_hub.outbox.copies`). So no push waits for the lock without a turn.

**The line** (ADR-5802). The turns bound how many connections wait, not how long: with all of them taken ten writers
stood in the database for the one lock, and the statement of the last waited for the nine transactions ahead of it. So every
work of the three kinds also takes a place in `LINE` before it has a thread and a connection, of which there are
`IN_LINE` in the whole process. The second of them does what comes before the lock and then waits in the process until
the first has committed (`next_writer`), so the statement for the lock waits for no other writer of the line. The jobs that wait
for the lock in short rounds take their last rounds in the same line (`agent_hub.jobs.turns.in_line`), so they come to
their turn without a long wait in the database. A writer outside the line - a browser's request, the other container of
a hub that is being replaced - still stands in the database's own queue.

`kept` holds a call together that a cancelled request must not end half way: the transaction runs on, and what follows
its commit - frames, signals, notifications - goes out with it.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager, suppress
from typing import Any, TypeVar

from agent_hub.audit.chain import BEFORE_LOCK
from agent_hub.http import timing

T = TypeVar("T")
IN_LINE = 2
"""How many works of all kinds together go to the audit lock at a time (`Line`): one that holds it and the next one,
which has done what comes before the lock by the time it is free."""
FIRST_IN_A_ROW = 3
"""After so many places for works that go first, one that waits behind them gets the next place."""
_KEPT: set[asyncio.Task[Any]] = set()
"""The running calls of `kept`: an event loop holds its tasks only weakly."""


async def kept[T](call: Coroutine[Any, Any, T], ended: Callable[[], None] | None = None) -> T:
    """The answer of `call`, which runs as a task of its own to its end, also when the request that waits for it is
    cancelled. `ended` is called once that task is done, however it ended: also a task cancelled before it ever ran,
    whose own code, a `finally` included, never runs."""
    task = asyncio.get_running_loop().create_task(call)
    _KEPT.add(task)
    task.add_done_callback(_KEPT.discard)
    if ended is not None:
        task.add_done_callback(lambda _done: ended())
    return await asyncio.shield(task)


class Place:
    """A place in a `Line`, asked for and not given yet, or given."""

    def __init__(self, given: Callable[[], bool | None]) -> None:
        self.given = given
        """Called once when the place is given, under the lock of the line, so it must return at once; False when
        nobody is there to take it, and the next one gets it."""
        self.taken = False


class Line:
    """The one line to the audit lock for the whole process, across its event loops and its job threads: at most `most`
    works have a place at a time, so a statement that waits for the lock waits for the few writers ahead of it and not
    for all that want it. Who asks with `first` gets the next free place before the others, but after `FIRST_IN_A_ROW`
    such places one of the others has it. Within each of the two the order is that of the asks."""

    def __init__(self, most: int) -> None:
        self.most = most
        self._lock = threading.Lock()
        self._busy = 0
        self._row = 0
        """The places given to `first` in a row while another one waited."""
        self._first: deque[Place] = deque()
        self._others: deque[Place] = deque()

    def ask(self, given: Callable[[], bool | None], *, first: bool = False) -> Place:
        """A place, which `given` is told of once it is there, at once when one is free. It is handed back with `leave`,
        also one that was never given."""
        place = Place(given)
        with self._lock:
            (self._first if first else self._others).append(place)
            self._give()
        return place

    def leave(self, place: Place) -> None:
        """Hand a given place back, or stop waiting for one; a second call does nothing."""
        with self._lock:
            if place.taken:
                place.taken = False
                self._busy -= 1
                self._give()
                return
            for waiting in (self._first, self._others):
                with suppress(ValueError):
                    waiting.remove(place)

    @contextmanager
    def within(self, seconds: float) -> Iterator[bool]:
        """A place for the block of a job's thread, waited for at most `seconds` without a connection; whether it was
        given. A block without one decides itself what it still does."""
        ready = threading.Event()
        place = self.ask(ready.set)
        try:
            yield ready.wait(seconds)
        finally:
            self.leave(place)

    def _give(self) -> None:
        while self._busy < self.most and (self._first or self._others):
            if self._first and (not self._others or self._row < FIRST_IN_A_ROW):
                place = self._first.popleft()
                self._row = self._row + 1 if self._others else 0
            else:
                place = self._others.popleft()
                self._row = 0
            if place.given() is not False:
                self._busy += 1
                place.taken = True


LINE = Line(IN_LINE)


class Turns:
    """At most `most` works of one kind at a time per event loop (module docstring), each of them with a place in
    `line` while it runs."""

    def __init__(self, most: int, *, line: Line | None = None, first: bool = False) -> None:
        self.most = most
        self.line = line
        self.first = first
        self._loops: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}

    async def run(self, work: Callable[[], T]) -> T:
        """`work()` in a worker thread once it is its turn. The work is a task of its own: a request that is cancelled
        leaves it running, so the turn ends with the transaction, not with the request."""
        turns = self._of(asyncio.get_running_loop())

        # a part of its own in the line `hub.slow`: begun under the request, so a request cancelled meanwhile names it
        waiting = timing.turn_waiting()

        async def held() -> T:
            place: Place | None = None
            try:
                await turns.acquire()
                try:
                    place = await self._place()
                except BaseException:
                    turns.release()
                    raise
            finally:
                waiting.ended()  # also of a wait that ends without a turn
            try:
                return await asyncio.to_thread(work)
            finally:
                if place is not None and self.line is not None:
                    self.line.leave(place)
                turns.release()

        # the wait ends with the task at the latest: one cancelled before it ran never reaches the `finally` above, and
        # the owner went on counting its wait; a wait that ended there is not counted again (`TurnWait.ended`)
        return await kept(held(), waiting.ended)

    async def _place(self) -> Place | None:
        """A place in the line once it is given, None without a line. A wait that is cancelled gives it back."""
        if self.line is None:
            return None
        loop = asyncio.get_running_loop()
        given = asyncio.Event()

        def tell() -> bool:
            try:
                loop.call_soon_threadsafe(given.set)
            except RuntimeError:  # the loop is closed, and its work with it
                return False
            return True

        place = self.line.ask(tell, first=self.first)
        try:
            await given.wait()
        except BaseException:
            self.line.leave(place)
            raise
        return place

    def _of(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        """The turns of the loop. A semaphore a call waited for holds its loop, so the closed ones are dropped here."""
        found = self._loops.get(loop)
        if found is None:
            for closed in [one for one in list(self._loops) if one.is_closed()]:
                self._loops.pop(closed, None)
            found = self._loops.setdefault(loop, asyncio.Semaphore(self.most))
        return found


NEXT = Line(1)
"""The writer of the process that holds the lock, or waits for it in the database (`next_writer`)."""
NEXT_SECONDS = 1.0
"""How long a transaction waits for its predecessor in the process. Both hold rows: should the one ahead wait for a row
of this one, only the database finds that circle, so after this time the transaction asks there."""


@contextmanager
def next_writer() -> Iterator[None]:
    """A block of one transaction, entered before it begins, in the thread that runs it: right before it waits for the
    audit lock the first time (`agent_hub.audit.chain.BEFORE_LOCK`) it waits for the writer ahead of it in this process
    to end its own. So of the works in the line at most one stands in the database's queue, and a writer from outside
    the line waits there for one hold and not for two. One that got the lock with a try has nobody to wait for."""
    place: Place | None = None

    def before_lock(waits: bool) -> None:
        nonlocal place
        if place is None:
            ready = threading.Event()
            place = NEXT.ask(ready.set)
            if waits:
                ready.wait(NEXT_SECONDS)

    token = BEFORE_LOCK.set(before_lock)
    try:
        yield
    finally:
        BEFORE_LOCK.reset(token)
        if place is not None:
            NEXT.leave(place)


PUSHES = Turns(2, line=LINE)
REGISTRATIONS = Turns(6, line=LINE, first=True)
WRITERS = Turns(2, line=LINE)
