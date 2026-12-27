"""U-HUB-costs-openers (timing, rule E-87, ADR-1191): the job `costs.openers` holds the audit lock for at most 100 ms
at the volume of `lists_volume.py`.
One test per file, so each stays within one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`).
Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from agent_hub.costs import openers
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.lists_volume import (
    BOUND_MS,
    VOLUME_TASKS,
    ai,
    many,
    without_assignee,
)
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.quiet import quiet

__all__ = ["ai", "many", "without_assignee"]


@pytest.mark.timing
def test_the_job_of_the_openers_holds_the_audit_lock_briefly(
    without_assignee: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every audited write of the hub waits while `costs.openers` holds the audit lock. Each of its writes, from before
    the lock to after the commit, stays within the bound when no task at volume has its opener, and so does each read
    before it."""
    with statement_budget.fixture_setup("no task has its opener"):
        owner.execute("UPDATE hub.task SET opener_id = NULL")
    quiet(migrated_db, "hub.task")
    took: dict[str, list[float]] = {"read": [], "write": []}
    enter = openers.enter
    writes: list[int] = []

    def entered(connection: psycopg.Connection[Any], found: Any) -> int:
        writes.append(enter(connection, found))
        return writes[-1]

    @contextmanager
    def timed(pool: Any) -> Iterator[psycopg.Connection[Any]]:
        before = len(writes)
        with pool.connection() as connection:
            started = time.perf_counter()
            with connection.transaction():
                yield connection
            took["write" if len(writes) > before else "read"].append((time.perf_counter() - started) * 1000)

    monkeypatch.setattr(openers, "transaction", timed)
    monkeypatch.setattr(openers, "enter", entered)
    assert openers.run(without_assignee.costs.hub.app.state.hub, sleep=lambda _seconds: None) == 2 * VOLUME_TASKS
    assert len(took["write"]) == len(writes) >= 2 * VOLUME_TASKS // openers.ROWS
    for name, times in took.items():
        times.sort()
        print(f"{name}: {len(times)}, median {times[len(times) // 2]:.1f} ms, slowest {times[-1]:.1f} ms")
    assert max(took["read"] + took["write"]) <= BOUND_MS
