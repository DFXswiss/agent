"""A repeated registration joins the one that still runs (ADR-1191, `POST /v1/device/operations`).

A runner that gets no answer to a registration within its 30 s sends the same body again (`agent_runner.operations.
register`), while the first request's registration goes on: it waits for its turn (`agent_hub.audit.turns`) or runs, and
a request that is cancelled does not end it. Each repeat was one more registration behind the same turns. Once the wait
was longer than the runner's 30 s, every operation stood in the queue several times, so the queue grew by itself and no
registration was answered in time (production, 2027-01-01: 800 requests in flight, the oldest for 165 s).

`joined` lets the repeat wait for the registration of the same device and operation with the same body, and both get its
answer or its failure. The repeat takes no turn and waits without a thread and a connection, and the operation keeps its
place in the queue. A body that differs, a repeat after the end and one that reaches another process of the hub are
registered as before: the database decides them (`agent_hub.operations.register`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent_hub.audit import turns
from agent_hub.audit.recorder import unchanged
from agent_hub.operations.register import RegistrationRequest

Answer = dict[str, Any]


@dataclass(frozen=True, eq=False)
class _Registration:
    """One registration that waits for its turn or runs."""

    body: RegistrationRequest
    work: asyncio.Task[Answer]


_RUNNING: dict[tuple[int, UUID, str], _Registration] = {}
"""The registrations of this process by event loop, device and operation; an entry lives only while its work does."""


async def joined(
    device: UUID, body: RegistrationRequest, registered: Callable[[], Coroutine[Any, Any, Answer]]
) -> Answer:
    """The answer of `registered()`, or of the registration with the same body that still runs. The work is a task of
    its own: a request that is cancelled leaves it running, with its frames and notices."""
    loop = asyncio.get_running_loop()
    key = (id(loop), device, str(body.operation_id))
    running = _RUNNING.get(key)
    if running is not None:
        if running.body == body:
            unchanged()  # the registration it joins is audited with the request that began it (ADR-063)
            return await asyncio.shield(running.work)
        return await turns.kept(registered())
    found = _RUNNING[key] = _Registration(body.model_copy(deep=True), loop.create_task(registered()))
    found.work.add_done_callback(lambda _done: _RUNNING.pop(key, None))
    return await asyncio.shield(found.work)
