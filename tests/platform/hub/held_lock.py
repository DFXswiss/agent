"""A lock of the hub held by another transaction, or by several that queue for it, for the tests of jobs that must not
wait for it (ADR-4716 section 7, `agent_hub.jobs.turns`)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from typing import Any

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.audit.turns import LINE
from agent_hub.db.pool import open_pool
from agent_hub.jobs.turns import HOLDING_MS, PASS_WAIT_MS, PLACES_MS, WAITS_MS

PASS_S = 4.5
"""The longest pass of a job while the lock is held all the time: its steps with long waits take less than
`PASS_WAIT_MS`, one longest wait for a place (`PLACES_MS`) and one of `WAITS_MS`, and the rest is the work of the pass
and of the test."""
assert (PASS_WAIT_MS + max(PLACES_MS) + max(WAITS_MS)) / 1000 < PASS_S
TAKE = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
WRITERS, WRITE_S = 8, 0.08
"""The writers of `queued` and how long each holds the lock: as many as production's samples showed waiting at once, and
together longer than the waits of a step that was refused three times."""
assert WRITERS * WRITE_S * 1000 > 1.5 * HOLDING_MS
OUTSIDE = 2
"""The writers of `queued` that take no place in the line, like a request of a browser; the others are the calls of the
devices, which do (`agent_hub.audit.turns`)."""


@contextmanager
def held(pool: Any, key: int = AUDIT_LOCK) -> Iterator[None]:
    """Another transaction holds the advisory lock `key`, the global audit lock unless named, until the block ends."""
    with pool.connection() as connection, connection.transaction():
        connection.execute(TAKE, (key,))
        yield


def brief[T](run: Callable[[], T]) -> T:
    """What `run` answers; fails the test when it took longer than a pass may (`PASS_S`)."""
    began = time.monotonic()
    found = run()
    took = time.monotonic() - began
    assert took < PASS_S, f"the pass held its thread for {took:.1f} s"
    return found


@contextmanager
def queued(database: Any) -> Iterator[None]:
    """`WRITERS` other writers of the hub, each on a connection of its own to `database` (`HubConfig.database`), take
    the global audit lock again and again until the block ends, so it is never free and some always wait for it: all but
    `OUTSIDE` of them for a place in the line, the others in the database. The block begins once they do."""
    ended = threading.Event()

    def writes(outside: bool) -> None:
        with pool.connection() as connection:
            while not ended.is_set():
                with nullcontext() if outside else LINE.within(20), connection.transaction():
                    connection.execute(TAKE, (AUDIT_LOCK,))
                    time.sleep(WRITE_S)

    with closing(open_pool(database, min_size=1, max_size=WRITERS + 1, name="queued")) as pool:
        threads = [
            threading.Thread(target=writes, args=(number < OUTSIDE,), daemon=True) for number in range(WRITERS)
        ]
        for thread in threads:
            thread.start()
        try:
            with pool.connection() as connection:
                until = time.monotonic() + 20
                while _waiting(connection) < OUTSIDE + LINE.most - 1:
                    assert time.monotonic() < until, "the writers do not queue"
                    time.sleep(0.01)
            yield
        finally:
            ended.set()
            for thread in threads:
                thread.join(20)


def _waiting(connection: Any) -> int:
    """The sessions that wait for the global audit lock."""
    found = connection.execute(
        "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND classid = 0 AND objid = %s",
        (AUDIT_LOCK,),
    ).fetchone()
    return int(found[0])


def passes_until(done: Callable[[], bool], run: Callable[[], object], most: int = 40) -> int:
    """How many passes `run` of a job needed until `done`, each no longer than a pass may be; fails after `most`."""
    for count in range(1, most + 1):
        brief(run)
        if done():
            return count
    raise AssertionError(f"the job has not finished its work after {most} passes")
