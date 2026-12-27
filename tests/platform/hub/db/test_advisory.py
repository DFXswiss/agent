"""U-HUB advisory unlock (`agent_hub.db.advisory`, to-do 01a2b465-9cb8 of task 01a2a672): a session-level advisory lock
whose unlock fails never stays on a pooled connection.

Every place of the hub that takes a session-level advisory lock on a pooled connection is run against a real PostgreSQL
with its unlock made to fail - the statement raises (an unknown function) or answers `false` - and its other work
replaced by a stub. Each place closes the connection, so the backend ends and its lock with it, logs the failure at
error level with the key and the owner, and another session then gets the lock. Before the repair the connection went
back to the pool as it was, the lock still held by its backend, so the next acquirer of another session never got it.
The other session is the test's own connection, not the pool: the backend that holds a session lock gets it again."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.db import advisory
from agent_hub.glance import check
from agent_hub.platform import fleet_store
from agent_hub.prflow import live, ready
from agent_hub.release import overview
from agent_hub.reports import projection
from agent_hub.tasks import hub_outcomes
from tests.platform.hub.conftest import FixedClock

Pool = ConnectionPool[psycopg.Connection[Any]]
UNLOCK = re.compile(r"(pg_catalog\.)?pg_advisory_unlock\(")
FAILURES = {
    "raises": "pg_catalog.no_such_function(",  # the server refuses the statement
    "false": "0 > pg_catalog.num_nulls(",  # the statement answers false with the same parameters
}
GIVEN_BACK_SECONDS = 5.0
"""How long the test waits for the server to end the closed connection's backend and free its locks."""


class Failing:
    """A pooled connection whose advisory unlock fails as `how` says (`FAILURES`); everything else goes to the real
    connection (`real`)."""

    def __init__(self, real: psycopg.Connection[Any], how: str) -> None:
        object.__setattr__(self, "real", real)
        object.__setattr__(self, "how", how)

    def execute(self, query: Any, params: Any = None, **kwargs: Any) -> Any:
        if isinstance(query, str) and UNLOCK.search(query):
            query = UNLOCK.sub(FAILURES[self.how], query)
        return self.real.execute(query, params, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self.real, name, value)


class FailingPool:
    """`pool` lending its connections as `Failing`; `lent` holds each real connection lent."""

    def __init__(self, pool: Pool, how: str) -> None:
        self.pool, self.how = pool, how
        self.lent: list[psycopg.Connection[Any]] = []

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self.pool.connection() as real:
            self.lent.append(real)
            yield Failing(real, self.how)


class On:
    """Switches with every feature on."""

    def enabled(self, name: str) -> bool:
        return True


def _context(pool: Any, clock: FixedClock) -> SimpleNamespace:
    return SimpleNamespace(pool=pool, clock=clock, config=SimpleNamespace(features=On()))


def _fleet(pool: FailingPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> Any:
    def unbuilt(connection: Any, now: Any) -> Any:
        raise AssertionError("no build without a sign")

    return fleet_store.Builds(pool, clock, unbuilt)._step("none")


def _glance(pool: FailingPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(check, "app_of", lambda context: object())
    monkeypatch.setattr(check, "run_pass", lambda context, app: [])
    return check.check_stages(_context(pool, clock))


def _overview(pool: FailingPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(overview, "app_of", lambda context: object())
    monkeypatch.setattr(overview.PROCESS, "scope", None)
    return overview.collect(_context(pool, clock))


WALKED = SimpleNamespace(line=lambda: "contexts.pr_outcomes_compare walked=0")


def _outcomes(pool: FailingPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(hub_outcomes, "walk", lambda connection, cursor, started, now, booking: (WALKED, cursor))
    return hub_outcomes.sweep(_context(pool, clock))


def _reset(pool: FailingPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(projection, "_begin", lambda connection, now: None)
    monkeypatch.setattr(projection, "_finish", lambda connection: None)
    monkeypatch.setattr(projection, "_TABLE_KEYS", ())
    with pool.connection() as connection:
        return projection.reset(connection, clock())


READY_KEY = "advisory-unlock-test"


def _ready(pool: FailingPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(ready, "_written", lambda writers, write: ("done", None))
    row = (None, None, None, None, None, READY_KEY)
    unused: Any = None  # the write itself is the stub above
    return ready._held_write(pool, row, unused, unused)


Place = Callable[[FailingPool, FixedClock, pytest.MonkeyPatch], Any]
ONE_KEY = "SELECT pg_try_advisory_lock(%s)"
PLACES: dict[str, tuple[Place, str, tuple[Any, ...], str, Any]] = {
    # name: the place, the statement another session takes the lock with, its parameters, the owner, the result
    "fleet_answer": (_fleet, ONE_KEY, (fleet_store.LOCK_KEY,), "platform.fleet_answer", ("failed", 1.0)),
    "glance.stages": (_glance, ONE_KEY, (check.LOCK_KEY,), "glance.stages", []),
    "release.overview": (_overview, ONE_KEY, (overview.LOCK_KEY,), "release.overview", 0),
    "pr_outcomes_compare": (_outcomes, ONE_KEY, (hub_outcomes.LOCK_KEY,), hub_outcomes.JOB, WALKED),
    "reports.reset": (_reset, ONE_KEY, (projection.RESET_LOCK,), "reports.reset", 0),
    "prflow.ready": (
        _ready,
        "SELECT pg_try_advisory_lock(%s, hashtext(%s))",
        (live.LOCK, READY_KEY),
        "prflow.ready",
        ("done", None),
    ),
}


def _taken(other: psycopg.Connection[Any], statement: str, params: tuple[Any, ...]) -> bool:
    """Whether `other` gets the lock within `GIVEN_BACK_SECONDS` (a closed connection's backend ends a moment later)."""
    ends = time.monotonic() + GIVEN_BACK_SECONDS
    while True:
        row = other.execute(statement, params).fetchone()
        if row is not None and row[0]:
            return True
        if time.monotonic() >= ends:
            return False
        time.sleep(0.05)


CASES = [(place, how) for place in sorted(PLACES) for how in sorted(FAILURES)]


@pytest.mark.parametrize("case", CASES, ids=[f"{place}-{how}" for place, how in CASES])
def test_a_failed_unlock_closes_the_connection_and_the_next_acquirer_gets_the_lock(
    case: tuple[str, str],
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    place, how = case
    run, take, params, holder, result = PLACES[place]
    caplog.set_level(logging.ERROR, logger="agent_hub.db")
    pool = FailingPool(hub_pool, how)
    assert run(pool, FixedClock(), monkeypatch) == result
    assert pool.lent
    assert pool.lent[-1].closed, "the connection that held the lock went back to the pool usable"
    assert _taken(owner, take, params), "another session never got the lock"
    owner.execute(take.replace("pg_try_advisory_lock", "pg_advisory_unlock"), params)
    errors = [r.getMessage() for r in caplog.records if r.name == "agent_hub.db" and r.levelno == logging.ERROR]
    key = params[0] if len(params) == 1 else params
    assert any(f"key={key} owner={holder} " in message for message in errors), errors


def test_an_unlock_that_answers_true_keeps_the_connection(hub_pool: Pool, caplog: pytest.LogCaptureFixture) -> None:
    """The lock given back: the connection stays open and idle for the pool, and nothing is logged."""
    caplog.set_level(logging.ERROR, logger="agent_hub.db")
    with hub_pool.connection() as connection:
        assert connection.execute(ONE_KEY, (fleet_store.LOCK_KEY,)).fetchone() == (True,)
        connection.commit()
        unlock = "SELECT pg_advisory_unlock(%s)"
        assert advisory.unlock(connection, unlock, (fleet_store.LOCK_KEY,), key=fleet_store.LOCK_KEY, owner="test")
        assert not connection.closed
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert [r for r in caplog.records if r.name == "agent_hub.db"] == []
