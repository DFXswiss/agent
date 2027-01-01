"""The device calls that take the audit lock wait for their turn in the process (ADR-1191, task 01a2cba7).

The lock of the audit chain is one for the whole hub and held to the commit, so its writers run one after the other
however many of them wait. A device call that waited for it in the database held a worker thread and one of the ten
connections of the device pool (`agent_hub.db.pool.DEVICE_POOL_MAX`) meanwhile. With more devices reporting at once
than connections, every other device call - the state, a work start, a pull - waited for a thread or a connection
behind writers it has nothing to do with (production, 2026-12-31: 13 s of thread wait beside 47 ms of database time).

`Turns.run` hands the work over only when it is its turn: the wait before it holds no thread, no connection and no lock
request. The order is that of the calls. It is no limit of what the hub stores: only one of these transactions
runs behind the lock at a time, and the turns keep the next ones ready.

The two kinds have turns of their own, so a registration, whose session waits for the answer, never waits behind the
pushes of all devices: `PUSHES` for the outbox pushes that carry reports (`agent_hub.outbox.process.REPORTS`),
`REGISTRATIONS` for `POST /v1/device/operations` and for the steps of a start that come ahead of the outbox, whose
session waits as well (`agent_hub.outbox.ahead`). Together they hold at most half of the device pool.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TypeVar
from weakref import WeakKeyDictionary

T = TypeVar("T")


class Turns:
    """At most `most` works of one kind at a time per event loop (module docstring)."""

    def __init__(self, most: int) -> None:
        self.most = most
        self._loops: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()
        self._works: set[asyncio.Task[object]] = set()

    async def run(self, work: Callable[[], T]) -> T:
        """`work()` in a worker thread once it is its turn. The work is a task of its own: a request that is cancelled
        leaves it running, so the turn ends with the transaction, not with the request."""
        turns = self._loops.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(self.most))

        async def held() -> T:
            async with turns:
                return await asyncio.to_thread(work)

        task = asyncio.get_running_loop().create_task(held())
        self._works.add(task)
        task.add_done_callback(self._works.discard)
        return await asyncio.shield(task)


PUSHES = Turns(2)
REGISTRATIONS = Turns(3)
