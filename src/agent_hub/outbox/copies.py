"""A copy of a push that still runs waits in the process (ADR-050, ADR-1191 section 7).

A runner sends a push whose answer is late once more with the same items on another connection. While the first request
still ran, its copy borrowed a second connection of the device pool and held it until the first one's commit, waiting
for the `device_stream` row. `run_push` lets the copy wait for the end of the first push's transaction before it hands
over any work, so it holds neither a connection nor a worker thread nor a lock request meanwhile.

The wait decides nothing: after it the copy runs the push like every other request, so its answer is always read from
the database. When the first push committed, the copy finds its receipts and is `replayed` without a lock
(`agent_hub.outbox.process`, rule 0); when it failed, the copy stores the items itself. A push with other items never
waits here, and a copy that reaches another process of the hub finds no running push: the `device_stream` row serialises
them as before.

A push whose items may take the audit lock (`agent_hub.outbox.process.audits`) waits for its turn here as well
(`agent_hub.audit.turns`), for the same reason, and so does one that came to a refused item while another transaction
held that lock (`_in_turn`). A copy whose first push answered every item waits for no turn: its items are acknowledged,
so it reads their receipts and takes no lock. It waited for a second turn before, behind the pushes that store
something, and held one of the two while it answered (production, 2027-01-02: one push in nine was such a copy, about
three seconds each).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from agent_hub.audit import turns
from agent_hub.outbox.base import TurnFirst
from agent_hub.outbox.bodies import RawItem
from agent_hub.outbox.process import Outcome, audits


@dataclass(frozen=True, eq=False)
class _Push:
    """One push whose transaction runs now, or waits for its worker thread."""

    items: Sequence[RawItem]
    work: asyncio.Task[Outcome]


_RUNNING: dict[tuple[int, UUID], list[_Push]] = {}
"""The running pushes of this process by event loop and device; an entry lives only while a push of the device runs."""


async def run_push(device: UUID, items: Sequence[RawItem], work: Callable[[], Outcome]) -> Outcome:
    """`work()` - the push's transaction - in a worker thread, once no push of the same items of the device runs.

    The transaction is a task of its own: a request that is cancelled leaves it running, so its copy still waits for
    the transaction's real end. `asyncio.wait` neither cancels that task with the copy nor raises its failure here."""
    loop = asyncio.get_running_loop()
    key = (id(loop), device)
    acknowledged = False
    while (original := _same(key, items)) is not None:
        await asyncio.wait({original.work})
        acknowledged = _answers(original)
    push = _Push(items, loop.create_task(asyncio.to_thread(work) if acknowledged else _in_turn(items, work)))
    _RUNNING.setdefault(key, []).append(push)
    push.work.add_done_callback(lambda _done: _ended(key, push))  # the first callback: before any waiting copy goes on
    return await asyncio.shield(push.work)


def _answers(push: _Push) -> bool:
    """The push ended with an answer for every one of its items, each committed with its receipt. One that failed, that
    stopped at its limit of parts or that asks for a reseal leaves items its copy may have to store."""
    if push.work.cancelled() or push.work.exception() is not None:
        return False
    return len(push.work.result().results) == len(push.items)


def announced(items: Sequence[RawItem]) -> bool:
    """The push may take the audit lock, as its items say before it runs: it waits for its turn first."""
    return any(audits(item) for item in items)


async def _in_turn(items: Sequence[RawItem], work: Callable[[], Outcome]) -> Outcome:
    """`work()` in a worker thread; while it waits for the audit lock it has a turn (`agent_hub.audit.turns`): from the
    start when its items say that it may take the lock, else once it came to a refused item while another transaction
    held the lock (`TurnFirst`): then `work` goes on with the part that was rolled back."""
    if not announced(items):
        try:
            return await asyncio.to_thread(work)
        except TurnFirst:
            pass
    return await turns.PUSHES.run(work)


def _same(key: tuple[int, UUID], items: Sequence[RawItem]) -> _Push | None:
    """The running push of the device with the same items, if there is one."""
    return next((push for push in _RUNNING.get(key, ()) if push.items == items), None)


def _ended(key: tuple[int, UUID], push: _Push) -> None:
    """Forget a push whose transaction ended, with the device's entry when it was the last one."""
    running = _RUNNING[key]
    running.remove(push)
    if not running:
        del _RUNNING[key]
