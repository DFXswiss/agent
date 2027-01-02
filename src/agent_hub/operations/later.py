"""The answer of a registration that is not decided yet (ADR-1191 section 4, accept and return; ADR-5802).

A registration decides under the audit lock, one after the other for the whole hub, so under load it waits for its turn
(`agent_hub.audit.turns`), and its request stood open for as long. A device that says `later` in its registration gets
`{queued: <operation_id>}` once it has waited `HOLD_SECONDS`, while the registration goes on, and asks for the decision
with that ID at `POST /v1/device/operations/answer`. An ask is held for `ASK_SECONDS` at most.

`queued` decides nothing: the device carries nothing out before it has the decision. The registrations of this process
lie here while they run and for `KEEP_SECONDS` after their end, by device and operation, and an answer is handed out as
often as it is asked for. An ID this process does not hold - of another device, one whose time is over, or one from
before a restart - is `404 not_found`: the device sends the registration again, which joins a running one
(`agent_hub.operations.copies`) or is answered from the database as `replayed`.

A hub that stops waits for the accepted registrations while its pool is open (`stop`)."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError

Answer = dict[str, Any]
HOLD_SECONDS = 0.1
"""How long a registration with `later` may take before its request is answered `queued`: one that finds the lock free
is answered with its decision at once."""
ASK_SECONDS = 0.2
"""How long an ask waits for the decision, well within the maximum of a request (ADR-4525)."""
KEEP_SECONDS = 60.0
STOP_SECONDS = 20.0
"""The longest wait of a hub that stops; what has not ended then is registered by the device's next try."""

_ACCEPTED: dict[tuple[UUID, str], asyncio.Task[Answer]] = {}
"""The accepted registrations of this process by device and operation (event-loop thread only)."""


def _heard(work: asyncio.Task[Answer]) -> None:
    """Take the failure of a registration nobody asked for again, so that the loop does not report it as lost."""
    if not work.cancelled():
        work.exception()


async def _within(work: asyncio.Task[Answer], operation: str, seconds: float) -> Answer:
    """The decision, or the failure, when it is there within `seconds`; else `queued`."""
    done, _open = await asyncio.wait({work}, timeout=seconds)
    return work.result() if done else {"queued": operation}


async def answered(device: UUID, operation: str, work: asyncio.Task[Answer]) -> Answer:
    """The answer of a registration with `later` whose `work` runs now."""
    answer = await _within(work, operation, HOLD_SECONDS)
    if "queued" in answer:
        unchanged()  # this request decided nothing: the registration writes its own row when it ends (ADR-063)
        key = (device, operation)
        if _ACCEPTED.get(key) is not work:
            _ACCEPTED[key] = work
            work.add_done_callback(_heard)
            work.add_done_callback(
                lambda ended: asyncio.get_running_loop().call_later(KEEP_SECONDS, _forget, key, ended)
            )
    return answer


def _forget(key: tuple[UUID, str], work: asyncio.Task[Answer]) -> None:
    if _ACCEPTED.get(key) is work:
        del _ACCEPTED[key]


async def ask(device: UUID, operation: str) -> Answer:
    """The decision of an accepted registration of the device, or `queued` again."""
    work = _ACCEPTED.get((device, operation))
    if work is None or work.cancelled():
        raise HubError("not_found")
    return await _within(work, operation, ASK_SECONDS)


async def stop() -> None:
    """Wait for the running registrations of this event loop and forget all of them, before the pool closes."""
    loop = asyncio.get_running_loop()
    held = {key: work for key, work in _ACCEPTED.items() if work.get_loop() is loop}
    running = [work for work in held.values() if not work.done()]
    if running:
        await asyncio.wait(running, timeout=STOP_SECONDS)
    for key in held:
        _ACCEPTED.pop(key, None)
