"""Whether the test client waits for the scheduler's worker after a call that leaves a new main session for it
(`tests/platform/hub/conftest.placed_after_the_answer`, ADR-2431 decision 9 as amended): not while a test holds the
worker on purpose (`held`), to see what the request left for it, and not while a test measures a call at the client
(`unwaited`), whose time would else hold the worker's placement as well.

A module of its own, imported by its full name, as `tests/platform/hub/contract_checks.py`: pytest imports
`tests/platform/hub/conftest.py` as the module `conftest`, while tests import it as `tests.platform.hub.conftest`, so a
switch kept in the conftest would exist twice, and the client would wait for the worker the test holds."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

SCHEDULER_HELD = threading.Event()
"""Set while a test holds the scheduler's worker (`held`) or measures a call at the client (`unwaited`): the client then
does not wait for it."""


@contextmanager
def unwaited() -> Iterator[None]:
    """A call measured at the client: the test client returns with the answer, as a caller in production, and does not
    wait for the scheduler's worker (`SCHEDULER_HELD`). The worker is not held: it places the session right after the
    answer, beside the caller. When the block ends it is drained (`agent_hub.scheduler.signals.wait`), so the test reads
    the placement after it. Take the client's time inside the block. Inside `held` this changes nothing."""
    from agent_hub.scheduler import signals as scheduler_signals  # noqa: PLC0415 - imported with the app's areas

    if SCHEDULER_HELD.is_set():
        yield
        return
    SCHEDULER_HELD.set()
    try:
        yield
    finally:
        SCHEDULER_HELD.clear()
        scheduler_signals.wait()


@contextmanager
def held() -> Iterator[None]:
    """The scheduler's worker (all of its threads) held until the block ends: what a request leaves for it is not done
    yet; then it runs and is drained (`agent_hub.scheduler.signals.wait`). The test client does not wait for it
    meanwhile (`SCHEDULER_HELD`)."""
    from agent_hub.scheduler import signals as scheduler_signals  # noqa: PLC0415 - imported with the app's areas

    gate = threading.Event()
    lanes = (scheduler_signals._STARTING, scheduler_signals._PLACING, scheduler_signals._WRITING)
    blockers = [lane.worker.submit(gate.wait) for lane in lanes]
    SCHEDULER_HELD.set()
    try:
        yield
    finally:
        SCHEDULER_HELD.clear()
        gate.set()
        for blocker in blockers:
            blocker.result()
        scheduler_signals.wait()
