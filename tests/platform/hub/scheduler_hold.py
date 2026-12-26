"""Whether the test client waits for the scheduler's worker after a call that leaves a new main session for it
(`tests/platform/hub/conftest.placed_after_the_answer`, ADR-2431 decision 9 as amended): not while a test holds the
worker on purpose (`held`), to see what the request left for it.

A module of its own, imported by its full name, as `tests/platform/hub/contract_checks.py`: pytest imports
`tests/platform/hub/conftest.py` as the module `conftest`, while tests import it as `tests.platform.hub.conftest`, so a
switch kept in the conftest would exist twice, and the client would wait for the worker the test holds."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

SCHEDULER_HELD = threading.Event()
"""Set while a test holds the scheduler's worker (`held`): the client then does not wait for it."""


@contextmanager
def held() -> Iterator[None]:
    """The scheduler's worker (both of its threads) held until the block ends: what a request leaves for it is not done
    yet; then it runs
    and is drained (`agent_hub.scheduler.signals.wait`). The test client does not wait for it meanwhile
    (`SCHEDULER_HELD`)."""
    from agent_hub.scheduler import signals as scheduler_signals  # noqa: PLC0415 - imported with the app's areas

    gate = threading.Event()
    lanes = (scheduler_signals._PLACING, scheduler_signals._WRITING)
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
