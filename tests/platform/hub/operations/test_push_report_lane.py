"""U-HUB-outbox-push-lane: an outbox push through its route (`POST /v1/device/outbox`) is answered while the other
device calls hold every thread of the device lane and more of them wait - the hub served as `agent_hub.cli` serves
it, its loop on a `TimedExecutor`. 2026-12-30: the states of the sessions arrived minutes late behind the polls of the
devices, and the hub ended sessions that worked."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import Future

from agent_hub.http import timing
from tests.platform.hub.failover.test_watchdog import placed_on
from tests.platform.hub.operations.support import Ops

THREADS = 2
"""The threads of each lane of the served hub in this test."""
HELD_SECONDS = 30.0
"""How long the other device calls hold their threads at most when the push was not answered: the test fails then."""
POLLS = timing.Owner("POST", "/v1/device/work-start")
"""A device call of the device lane."""


def test_a_push_is_answered_while_the_other_device_calls_hold_every_device_thread(ops: Ops) -> None:
    desk, outbox = ops.desk, ops.outbox
    _task, first = desk.started()
    device = placed_on(desk, first)
    executor = timing.TimedExecutor(THREADS)

    async def serve_with(found: timing.TimedExecutor) -> None:
        asyncio.get_running_loop().set_default_executor(found)

    desk.hub.base.portal.call(serve_with, executor)
    answered = threading.Event()
    token = timing.CURRENT.set(POLLS)
    try:
        held: list[Future[bool]] = [executor.submit(answered.wait, HELD_SECONDS) for _ in range(2 * THREADS)]
    finally:
        timing.CURRENT.reset(token)
    try:
        deadline = time.monotonic() + 5
        while executor.device_busy != THREADS and time.monotonic() < deadline:
            time.sleep(0.001)
        assert (executor.device_busy, executor.device_queued) == (THREADS, THREADS)
        seq = outbox.position(device) + 1
        assert outbox.statuses(outbox.transition(seq, first, "vm_assigning"), device=device) == [(seq, "ok", None)]
        # no device call ended meanwhile: the push had a thread of its own, and the hub knows the state
        assert [each.done() for each in held] == [False] * len(held)
        assert (executor.device_busy, executor.device_queued) == (THREADS, THREADS)
        assert desk.session(first)["state"] == "vm_assigning"
    finally:
        answered.set()
        for each in held:
            each.result(HELD_SECONDS)
