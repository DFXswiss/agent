"""The log queries that run after their request answered (ADR-1191 section 4, accept and return; ADR-775 section 4).

A device that announced `loki.pending` gets `{outcome: "pending"}` as soon as its attempt is admitted: a task of this
process sends the query to the log store and records its outcome, and the device asks again with the same body until
the answer is there. So no request waits for the log store.

The answer lies only in this process's memory (ADR-775 section 5, "Pass-through"): until the device took it, at most
`KEEP_SECONDS` after the query ended. The process holds at most `MAX_KEPT` accepted attempts, running or ended: an
admission reserves its place first (`place`) and is refused, retryable, when none is free, so no kept answer is ever
dropped for a newer one. An attempt another hub process or an ended one accepted is unknown here: the admission then
refuses it as one that ran already, retryable, and the operation goes on with its next attempt.

A hub that stops in order ends its running queries first (`stop`): each one still records its outcome."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub.http import timing

OWNER = "loki.query"
"""The owner of the statements of an accepted query (`task loki.query`, `agent_hub.http.timing`)."""
KEEP_SECONDS = 60.0
MAX_KEPT = 64
"""The accepted attempts this process holds at once. One answer has at most `answer.MAX_ANSWER_BYTES` (200 KiB), so all
of them have at most 12.5 MiB. A device takes an answer within a fraction of a second after the query ended and
`service.MAX_OPEN` bounds the running ones: only answers nobody takes come near this number."""
Answer = dict[str, Any]


class Key(NamedTuple):
    """One attempt of an operation of a session of a device."""

    device: UUID
    operation: UUID
    session: UUID
    attempt: int


_ACCEPTED: dict[Key, asyncio.Task[Answer]] = {}
"""The accepted attempts of this process (event-loop thread only), at most `MAX_KEPT` with the reserved places."""
_RESERVED: set[object] = set()
"""The places of admissions that are being decided (event-loop thread only)."""


@contextmanager
def place() -> Iterator[bool]:
    """Hold a place for the attempt that is being admitted; whether one was free. `accept` inside the block takes it."""
    mark = object()
    free = len(_ACCEPTED) + len(_RESERVED) < MAX_KEPT
    if free:
        _RESERVED.add(mark)
    try:
        yield free
    finally:
        _RESERVED.discard(mark)


def accept(key: Key, work: Coroutine[Any, Any, Answer]) -> None:
    """Run `work`, the admitted query with the record of its outcome, after the request that admitted it."""
    loop = asyncio.get_running_loop()
    query = loop.create_task(work, context=timing.owned_context("task", OWNER))
    _ACCEPTED[key] = query
    query.add_done_callback(lambda _query: loop.call_later(KEEP_SECONDS, _ACCEPTED.pop, key, None))


def find(key: Key) -> asyncio.Task[Answer] | None:
    """The running or ended query of the accepted attempt, when this process still holds it."""
    return _ACCEPTED.get(key)


def take(key: Key) -> Answer:
    """The answer of an ended attempt, handed out once; a query that failed unexpectedly raises its failure here."""
    return _ACCEPTED.pop(key).result()


async def stop() -> None:
    """End the running queries of this event loop and wait until each recorded its outcome; drop every kept answer. The
    hub calls it in its orderly stop, before its pool closes."""
    await asyncio.sleep(0)  # a query accepted just now starts, so that it can record its outcome
    loop = asyncio.get_running_loop()
    held = {key: query for key, query in _ACCEPTED.items() if query.get_loop() is loop}
    for query in held.values():
        query.cancel()
    await asyncio.gather(*held.values(), return_exceptions=True)
    for key in held:
        _ACCEPTED.pop(key, None)
