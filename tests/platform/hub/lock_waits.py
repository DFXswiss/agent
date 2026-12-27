"""Wait until a test's own connections wait for a lock, read from PostgreSQL, instead of a fixed sleep.

A lock-race test holds a lock and proves that another transaction waits for it. Holding it for a fixed sleep made the
waiting statement a hub statement over the 100 ms budget, which fails the test (`statement_budget.py`). `until_waiting`
returns as soon as the expected number of connections of the test's own database waits for a lock
(`pg_stat_activity.wait_event_type = 'Lock'`: advisory, row, tuple and transaction locks). The holder releases at
once, so no statement waits longer than it takes to read that.

Only the test's own database counts: each worker of the run has its own database, so a lock wait of another test on
the same server never satisfies the wait. A wait that never comes fails the test after `LIMIT` seconds, so the test
cannot pass without the wait it proves.
"""

from __future__ import annotations

import importlib.util
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit.chain import AUDIT_LOCK

WAITING = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
"""How many connections of the test's database wait for a lock."""

LIMIT = 10.0
"""The seconds a test waits for the expected lock waits before it fails."""

STEP = 0.002
"""The seconds between two reads of `WAITING`."""


def waiting(pool: ConnectionPool[Any]) -> int:
    """How many connections of the test's database wait for a lock now."""
    with pool.connection() as probe:
        found = probe.execute(WAITING).fetchone()
    return int(found[0]) if found else 0


def while_audit_held[T](pool: ConnectionPool[Any], call: Callable[[], T]) -> T:
    """The answer of `call`, a job's pass, run to its end while another transaction holds the global audit lock; the
    test fails as soon as the pass waits for a lock."""
    answers: list[T] = []
    failed: list[BaseException] = []

    def run() -> None:
        try:
            answers.append(call())
        except BaseException as error:  # raised below, in the test's own thread
            failed.append(error)

    running = threading.Thread(target=run)
    waited = 0
    with pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        running.start()
        deadline = time.monotonic() + LIMIT
        while running.is_alive() and not waited:
            assert time.monotonic() < deadline, "the pass did not end while the audit lock was held"
            waited = waiting(pool)
            time.sleep(STEP)
    running.join(LIMIT)
    if failed:
        raise failed[0]
    assert not waited, "the pass waited for a lock another transaction holds"
    return answers[0]


def short_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """A job's pass gives a held audit lock up after a moment (`agent_hub.audit.steps`). A source without that module
    has nothing to shorten: there the test goes on and shows the wait itself."""
    if importlib.util.find_spec("agent_hub.audit.steps") is None:
        return
    for name in ("STEP_RETRY_SECONDS", "PASS_RETRY_SECONDS"):
        monkeypatch.setattr(f"agent_hub.audit.steps.{name}", 0.02)


def until_waiting(pool: ConnectionPool[Any], count: int = 1, *, what: str = "the other transaction") -> None:
    """Return once at least `count` connections of the test's database wait for a lock; fail the test when they do
    not within `LIMIT` seconds (`what` names who should wait)."""
    deadline = time.monotonic() + LIMIT
    while waiting(pool) < count:
        assert time.monotonic() < deadline, f"{what} never waited for the lock ({count} expected)"
        time.sleep(STEP)
