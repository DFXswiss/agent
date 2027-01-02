"""The pushes whose request is answered before they are stored (ADR-048, amendment "a push that waits is answered at
once"; ADR-1191 section 4, accept and return).

A push may wait for its turn behind those of all other devices (`agent_hub.audit.turns`). A device that sends `later`
with it gets the answer within `ANSWER_SECONDS` all the same: the push's own one when it is stored by then, else
`{queued: <id>}`. The push goes on as a task of this process, and the device asks for its answer with that ID
(`POST /v1/device/outbox/answer`), each time for at most `HOLD_SECONDS`, until it is there. So no request waits for a
turn.

Nothing is acknowledged before it is stored: `queued` names no position, and the device keeps its items until the
push's own answer acknowledges them. That answer - also a refusal or a failure - lies only in this process's memory, at
most `KEEP_SECONDS` after the push ended. An ID this process does not hold (another process took the push, the hub
was restarted, the time is over) is `404 not_found`: the device sends the items again, and those that were stored are
`replayed` (`agent_hub.outbox.process`, rule 0).

A copy of a push that still runs (ADR-050, or a device that lost the answer with the ID) gets the ID of that push and
starts nothing. A push that ended is never answered from here to a copy: the copy reads the database as before, so an
old `ok` confirms no start the hub has ended since (`agent_hub.outbox.ahead`)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.outbox.bodies import OutboxRequest, RawItem

LOG = logging.getLogger("agent_hub.outbox")
ANSWER_SECONDS = 0.1
"""How long the request of a push waits for the push itself: most pushes of a hub without a queue end before, and their
device needs no second request."""
HOLD_SECONDS = 0.2
"""How long one request for the answer waits for it, well within the maximum of a request (ADR-4525)."""
KEEP_SECONDS = 60.0
MOST_KEPT = 32
"""The ended pushes of one device whose answer is kept: a device asks for one at a time, and for that of each start it
sends ahead. Beyond, the oldest one is dropped, whose items the device then sends again."""
STOP_SECONDS = 10.0
"""How long a hub that stops in order waits for the pushes that still run."""
Answer = dict[str, Any]


@dataclass(eq=False)
class _Push:
    """One push that was accepted with `later`."""

    id: UUID
    ahead: bool
    items: Sequence[RawItem]
    """Only while it runs, to know a copy: a push has up to 4 MiB of them."""
    work: asyncio.Task[Answer]


_PUSHES: dict[UUID, list[_Push]] = {}
"""The accepted pushes of this process by device, oldest first (event-loop thread only)."""


async def answer(device: UUID, body: OutboxRequest, work: Callable[[], Coroutine[Any, Any, Answer]]) -> Answer:
    """The answer of the push `work()` stores, or `{queued: <id>}` while it is not there yet (module docstring)."""
    push = _running(device, body) or _accept(device, body, work())
    await asyncio.wait({push.work}, timeout=ANSWER_SECONDS)
    if push.work.done():
        return push.work.result()
    return {"queued": str(push.id)}


async def result(device: UUID, push_id: UUID) -> Answer:
    """The answer of an accepted push of the device, `{queued: <id>}` while it is not there yet; `404 not_found` for one
    this process does not hold. An answer is kept after it was handed out: it may get lost on its way."""
    push = next((one for one in _PUSHES.get(device, ()) if one.id == push_id), None)
    if push is None:
        raise HubError("not_found")
    await asyncio.wait({push.work}, timeout=HOLD_SECONDS)
    if push.work.done():
        return push.work.result()
    return {"queued": str(push.id)}


def _running(device: UUID, body: OutboxRequest) -> _Push | None:
    """The push of the same items that still runs in this event loop, if there is one."""
    loop = asyncio.get_running_loop()
    for push in _PUSHES.get(device, ()):
        if push.work.done() or push.work.get_loop() is not loop or push.ahead != body.ahead:
            continue
        if push.items == body.items:
            return push
    return None


def _accept(device: UUID, body: OutboxRequest, work: Coroutine[Any, Any, Answer]) -> _Push:
    """Run the push as a task of its own, in the context of its request: its work stays on the lane of the reports
    (`agent_hub.http.timing.report_work`), and its statements are named `(late)` once the request is answered."""
    loop = asyncio.get_running_loop()
    begun = time.monotonic()
    push = _Push(UUID(uuid7()), body.ahead, body.items, loop.create_task(work))
    _PUSHES.setdefault(device, []).append(push)

    def ended(task: asyncio.Task[Answer]) -> None:
        push.items = ()
        failed = not task.cancelled() and task.exception() is not None  # read here: nobody may ask for it
        seconds = time.monotonic() - begun
        if seconds > ANSWER_SECONDS:  # the request's own line no longer shows how long the push took
            LOG.info("hub.outbox_later device_id=%s ms=%.1f failed=%s", device, seconds * 1000, failed)
        loop.call_later(KEEP_SECONDS, _drop, device, push)
        over = [one for one in _PUSHES.get(device, ()) if one.work.done()]
        for one in over[:-MOST_KEPT]:
            _drop(device, one)

    push.work.add_done_callback(ended)
    return push


def _drop(device: UUID, push: _Push) -> None:
    """Forget a push that ended, with the device's entry when it was the last one."""
    kept = _PUSHES.get(device, [])
    if push in kept:
        kept.remove(push)
    if not kept:
        _PUSHES.pop(device, None)


async def stop() -> None:
    """Wait for the pushes of this event loop that still run, at most `STOP_SECONDS`, and drop every kept answer. The
    hub calls it in its orderly stop, before its pool closes: what a push leaves for after its commit still goes out,
    as it did while its request waited for it. A push that needs longer is sent again by its device."""
    loop = asyncio.get_running_loop()
    held = [(device, push) for device, pushes in _PUSHES.items() for push in pushes if push.work.get_loop() is loop]
    running = {push.work for _device, push in held if not push.work.done()}
    if running:
        await asyncio.wait(running, timeout=STOP_SECONDS)
    for device, push in held:
        push.work.cancel()
        _drop(device, push)
