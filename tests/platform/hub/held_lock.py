"""A lock of the hub held by another transaction, for the tests of jobs that must not wait for it (ADR-4716 section 7,
`agent_hub.jobs.turns`)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.jobs.turns import REFUSALS, WAITS_MS

PASS_S = 2.0
"""The longest pass of a job while the lock is held all the time: its refused steps wait at most `REFUSALS` times the
longest of `WAITS_MS`, about a second, and the rest is the work of the pass and of the test."""
assert REFUSALS * max(WAITS_MS) / 1000 < PASS_S


@contextmanager
def held(pool: Any, key: int = AUDIT_LOCK) -> Iterator[None]:
    """Another transaction holds the advisory lock `key`, the global audit lock unless named, until the block ends."""
    with pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (key,))
        yield


def brief[T](run: Callable[[], T]) -> T:
    """What `run` answers; fails the test when it took longer than a pass may (`PASS_S`)."""
    began = time.monotonic()
    found = run()
    took = time.monotonic() - began
    assert took < PASS_S, f"the pass held its thread for {took:.1f} s"
    return found
