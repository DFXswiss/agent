"""A repeated registration joins the one that still runs (ADR-1191, `POST /v1/device/operations`).

A runner that gets no answer to a registration within its 30 s sends the same body again (`agent_runner.operations.
register`), while the first request's registration goes on: it waits for its turn (`agent_hub.audit.turns`) or runs, and
a request that is cancelled does not end it. Each repeat was one more registration behind the same turns. Once the wait
was longer than the runner's 30 s, every operation stood in the queue several times, so the queue grew by itself and no
registration was answered in time (production, 2027-01-01: 800 requests in flight, the oldest for 165 s).

`joined` lets the repeat wait for the registration of the same device and operation with the same body, and both get its
answer or its failure. The repeat takes no turn and waits without a thread and a connection, and the operation keeps its
place in the queue.

Between two requests the runner pauses for up to 36 s (`agent_runner.sync.backoff`). A registration that ended in such a
pause had nobody to answer, and its repeat stood at the end of the queue once more. So the answer of one that took
longer than a runner waits (`WAITED_SECONDS`) is kept for the repeat for `KEPT_SECONDS`; it is what the first request
was answered. A body that differs, a repeat after the end of any other registration, one after a failure and one that
reaches another process of the hub are registered as before: the database decides them (`agent_hub.operations.
register`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.operations import later
from agent_hub.operations.register import RegistrationRequest

Answer = dict[str, Any]
WAITED_SECONDS = 25.0
"""A registration that took this long may have lost its requests: a runner gives one up after 30 s without an answer
(`agent_runner.sync.http.REQUEST_TIMEOUT_S`)."""
KEPT_SECONDS = 60.0
"""How long the answer of such a registration waits for the repeat: longer than the runner's longest pause."""


@dataclass(frozen=True, eq=False)
class _Registration:
    """One registration that waits for its turn or runs, or whose answer is kept for the repeat."""

    body: RegistrationRequest
    work: asyncio.Task[Answer]


_RUNNING: dict[tuple[int, UUID, str], _Registration] = {}
"""The registrations of this process by event loop, device and operation; an entry lives while its work does, and for
`KEPT_SECONDS` more when its answer is kept."""
_OTHERS: set[asyncio.Task[Answer]] = set()
"""The running registrations of an operation another body of which runs already: an event loop holds its tasks only
weakly."""


async def joined(
    device: UUID, body: RegistrationRequest, registered: Callable[[], Coroutine[Any, Any, Answer]]
) -> Answer:
    """The answer of `registered()`, or of the registration with the same body that still runs or whose answer is kept.
    The work is a task of its own: a request that is cancelled leaves it running, with its frames and notices. A device
    that takes the answer later gets `queued` when it is not there at once (`agent_hub.operations.later`); whether it
    does makes no other registration of the same content."""
    work = _work(device, body.model_copy(update={"later": None}), registered)
    if body.later:
        return await later.answered(device, str(body.operation_id), work)
    return await asyncio.shield(work)


def _work(
    device: UUID, body: RegistrationRequest, registered: Callable[[], Coroutine[Any, Any, Answer]]
) -> asyncio.Task[Answer]:
    """The task of the registration that gives the answer: the running or kept one of the same body, else a new one."""
    loop = asyncio.get_running_loop()
    key = (id(loop), device, str(body.operation_id))
    running = _RUNNING.get(key)
    if running is not None:
        if running.body == body:
            unchanged()  # the registration it joins is audited with the request that began it (ADR-063)
            return running.work
        other = loop.create_task(registered())
        _OTHERS.add(other)
        other.add_done_callback(_OTHERS.discard)
        return other
    found = _RUNNING[key] = _Registration(body.model_copy(deep=True), loop.create_task(registered()))
    begun = loop.time()

    def ended(work: asyncio.Task[Answer]) -> None:
        answered = not work.cancelled() and work.exception() is None
        if answered and loop.time() - begun >= WAITED_SECONDS:
            loop.call_later(KEPT_SECONDS, _RUNNING.pop, key, None)
        else:
            _RUNNING.pop(key, None)

    found.work.add_done_callback(ended)
    return found.work
