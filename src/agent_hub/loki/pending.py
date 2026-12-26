"""The log queries that run after their request answered (ADR-1191 section 4, accept and return; ADR-775 section 4).

A device that announced `loki.pending` gets `{outcome: "pending"}` as soon as its attempt is admitted: a task of this
process sends the query to the log store and records its outcome, and the device asks again with the same body until
the answer is there. So no request waits for the log store.

The answer lies only in this process's memory (ADR-775 section 5, "Pass-through"): until the device took it, at most
`KEEP_SECONDS` after the query ended. An attempt another hub process or an ended one accepted is unknown here: the
admission then refuses it as one that ran already, retryable, and the operation goes on with its next attempt."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub.http import timing

OWNER = "loki.query"
"""The owner of the statements of an accepted query (`task loki.query`, `agent_hub.http.timing`)."""
KEEP_SECONDS = 60.0
Answer = dict[str, Any]


class Key(NamedTuple):
    """One attempt of an operation of a session of a device."""

    device: UUID
    operation: UUID
    session: UUID
    attempt: int


class Accepted(NamedTuple):
    """An accepted attempt: the task of the workgroup it belongs to and the running query."""

    task_id: UUID
    query: asyncio.Task[Answer]


_ACCEPTED: dict[Key, Accepted] = {}
"""The accepted attempts of this process (event-loop thread only); the bounds of the admission bound their number."""


def accept(key: Key, task_id: UUID, work: Coroutine[Any, Any, Answer]) -> None:
    """Run `work`, the admitted query with the record of its outcome, after the request that admitted it."""
    loop = asyncio.get_running_loop()
    query = loop.create_task(work, context=timing.owned_context("task", OWNER))
    _ACCEPTED[key] = Accepted(task_id, query)
    query.add_done_callback(lambda _query: loop.call_later(KEEP_SECONDS, _ACCEPTED.pop, key, None))


def find(key: Key) -> Accepted | None:
    """The accepted attempt, when this process still holds it."""
    return _ACCEPTED.get(key)


def take(key: Key) -> Answer:
    """The answer of an ended attempt, handed out once; a query that failed unexpectedly raises its failure here."""
    return _ACCEPTED.pop(key).query.result()
