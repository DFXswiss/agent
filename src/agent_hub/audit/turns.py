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

`kept` holds a call together that a cancelled request must not end half way: the transaction runs on, and what follows
its commit - frames, signals, notifications - goes out with it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from agent_hub.http import timing

T = TypeVar("T")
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


class Turns:
    """At most `most` works of one kind at a time per event loop (module docstring)."""

    def __init__(self, most: int) -> None:
        self.most = most
        self._loops: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}

    async def run(self, work: Callable[[], T]) -> T:
        """`work()` in a worker thread once it is its turn. The work is a task of its own: a request that is cancelled
        leaves it running, so the turn ends with the transaction, not with the request."""
        turns = self._of(asyncio.get_running_loop())

        # a part of its own in the line `hub.slow`: begun under the request, so a request cancelled meanwhile names it
        waiting = timing.turn_waiting()

        async def held() -> T:
            try:
                await turns.acquire()
            finally:
                waiting.ended()  # also of a wait that ends without a turn
            try:
                return await asyncio.to_thread(work)
            finally:
                turns.release()

        # the wait ends with the task at the latest: one cancelled before it ran never reaches the `finally` above, and
        # the owner went on counting its wait; a wait that ended there is not counted again (`TurnWait.ended`)
        return await kept(held(), waiting.ended)

    def _of(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        """The turns of the loop. A semaphore a call waited for holds its loop, so the closed ones are dropped here."""
        found = self._loops.get(loop)
        if found is None:
            for closed in [one for one in list(self._loops) if one.is_closed()]:
                self._loops.pop(closed, None)
            found = self._loops.setdefault(loop, asyncio.Semaphore(self.most))
        return found


PUSHES = Turns(2)
REGISTRATIONS = Turns(6)
WRITERS = Turns(2)
