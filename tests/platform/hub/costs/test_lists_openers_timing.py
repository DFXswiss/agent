"""U-HUB-costs-lists and U-HUB-costs-openers (timing, rule E-87, ADR-1191): the reads of tasks without an assignee,
whose person is their opener, and the job `costs.openers` that enters it, within 100 ms at the volume of
`lists_volume.py`. Split from `test_lists_timing.py` so each file stays within one part of the job `timing`
(`scripts/affected_tests.py`, `TIMING_SECONDS`). Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.costs import openers, read, value
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.lists_volume import (
    BOUND_MS,
    PERSON,
    VOLUME_TASKS,
    WHOLE,
    _choices,
    _slowest,
    ai,
    many,
)
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.quiet import quiet

__all__ = ["ai", "many"]


@pytest.fixture
def without_assignee(many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Value:
    """`many` with no assignee at all: one `task.meta` event per task by the person who was its assignee, and every
    opener entered by the job (`costs.openers`), as the hub writes it with a new task."""
    with statement_budget.fixture_setup("without_assignee"):
        owner.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,"
            " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT t.wg_id, s.last + t.number,"
            " ('01930000-0000-7000-9005-' || lpad(to_hex(t.number), 12, '0'))::uuid, 'wg', t.org_id, t.wg_id, t.id,"
            " coalesce(t.assignee_id, t.owner_id), 'user', 'task.meta', '', 1, t.created_at, 0, '{}',"
            " '\\x00'::bytea, %s, 1, t.created_at FROM hub.task t CROSS JOIN"
            " (SELECT coalesce(max(e.scope_seq), 0) AS last FROM hub.event e) s WHERE t.number > 100000",
            (bytes(64),),
        )
        owner.execute("UPDATE hub.task SET assignee_id = NULL")
        openers.run(many.costs.hub.app.state.hub, sleep=lambda _seconds: None)
        entered = owner.execute("SELECT count(opener_id) FROM hub.task WHERE number > 100000").fetchone()
        assert entered == (2 * VOLUME_TASKS,)
    quiet(migrated_db, "hub.task", "hub.event")
    return many


@pytest.mark.timing
def test_tasks_without_an_assignee_are_read_within_100_ms(without_assignee: Value) -> None:
    """The person of every task is its opener, which the hub keeps with the task (ADR-1010 section 3): the reads look
    no event up."""
    ai = without_assignee
    _slowest(ai, ai.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)
    _slowest(ai, ai.read, _choices(value.PARTS, WHOLE), VOLUME_TASKS)
    own = len(range(1, VOLUME_TASKS + 1, 31))
    _slowest(ai, partial(ai.costs.person, PERSON), _choices(read.PERSON_PARTS), own)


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
