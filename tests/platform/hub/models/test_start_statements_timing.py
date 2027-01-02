"""U-HUB-models (timing, ADR-1191 section 6): each statement #5159 changed or added for the start of a session, alone
and at a volume like production's: the limits that hold while a login is stored again (`agent_hub.models.limits`), the
list and the claim of the queue of access decisions (`agent_hub.models.pending`), and the reads of the starts that are
due (`agent_hub.sessions.start_figures`, `agent_hub.scheduler.reschedule.next_due`).

One person owns every live session and every open row of the queue, which the read of the limits goes through for each
block of that person's login. The slowest call of each statement goes to `tests/platform/hub/measured.py`; the rows
`WORK models.access_queue` and `WORK sessions.start_waits` of the list of the response times judge it (ADR-3753)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any, NamedTuple
from uuid import UUID

import pytest

from agent_hub.models import access, limits, pending, pending_claim
from agent_hub.models.occasions import SUBSCRIPTION
from agent_hub.scheduler import load
from agent_hub.scheduler.reschedule import next_due
from agent_hub.sessions import start_figures
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.start_figures import PLACEMENT, State
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.models import test_first_start_timing
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_first_start_timing import CANDIDATES, LIVE
from tests.platform.hub.models.test_occasions import _mark
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.operations.test_remote_children_timing import _v7
from tests.platform.hub.quiet import quiet

bound, parent = test_first_start_timing.bound, test_first_start_timing.parent
"""The fixtures with `LIVE` further live sessions of one person, each with an access, and `CANDIDATES` subscriptions."""

ENDED = 100_000
"""Sessions that ended, as many as production gathers in about three months."""
CLOSED = 200_000
"""Closed rows of the queue: one per session and trigger."""
LIMITS_ENDED = 100_000
"""Limits that ended, spread over the accesses."""
WAITING = 300
"""Main sessions without a device: a third nobody judged, a third automatic attempts that are due, a third that are
not."""
CALLS = 200
"""The calls of each statement; the slowest one counts, the first among them."""
_ENDED = {
    "id": _v7("'ended' || i"),
    "task_id": _v7("'task' || (1 + i %% %(live)s)"),
    "vm_id": "NULL",
    "state": "'stopped'",
    "created_at": "%(now)s - interval '2 hours' - i * interval '1 second'",
    "ended_at": "%(now)s - interval '1 hour' - i * interval '1 second'",
}
_WAITING_TASK = {
    "id": _v7("'waiting task' || i"),
    "number": "NULL",
    "rank": "NULL",
    "state": "'scheduling'",
    "state_reason": "CASE WHEN i %% 3 > 0 THEN 'recovering' END",
}
_WAITING = {
    "id": _v7("'waiting' || i"),
    "task_id": _v7("'waiting task' || i"),
    "device_id": "NULL",
    "vm_id": "NULL",
    "state": "'requested'",
    "created_at": "%(now)s - interval '1 minute' + i * interval '1 millisecond'",
    "not_before": "CASE i %% 3 WHEN 1 THEN %(now)s - i * interval '1 millisecond'"
    " WHEN 2 THEN %(now)s + i * interval '1 second' END",
}
_BLOCK = {"id": _v7("'block' || i"), "session_id": _v7("'live' || i")}
"""A block of the own login by each live session: the worst case, in which every one was refused before the first
refusal moved it."""
_LIMIT_ENDED = {
    "id": _v7("'limit' || i"),
    "access_key": "(%(keys)s::text[])[1 + i %% cardinality(%(keys)s::text[])]",
    "at": "t.at - i * interval '1 second'",
    "ended_at": "t.at",
}
_LIMIT = {**_LIMIT_ENDED, "id": _v7("'held' || i"), "kind": "'exhausted'", "until": "t.at + interval '1 hour'"}
_LIMIT["ended_at"] = "NULL"


def _slowest(keys: Keys, work: str, what: str, act: Callable[[Any], Any]) -> Any:
    """Measure `CALLS` single calls of a statement, each in a transaction of its own; what the last one found."""
    took, found = list[float](), None
    with keys.hub.pool.connection() as connection:
        for _ in range(CALLS):
            with connection.transaction():
                begun = time.perf_counter()
                found = act(connection)
                took.append(time.perf_counter() - begun)
    measured(work, max(took), what)
    return found


class Queue(NamedTuple):
    """What the queue and the limits are measured with: the owner of the rows, their live sessions, the candidates."""

    owner: str
    live: list[UUID]
    records: list[str]
    now: datetime


@pytest.fixture
def queue(keys: Keys, parent: str, migrated_db: HubDatabase) -> Queue:
    """The volume of the queue and of the limits."""
    now = keys.hub.clock()
    [(owner,)] = keys.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", parent)
    own = limits.own_key(owner)
    records = [
        str(row[0])
        for row in keys.rows(
            "SELECT id::text FROM hub.credential WHERE kind = %s AND NOT is_primary ORDER BY id LIMIT %s",
            SUBSCRIPTION,
            CANDIDATES,
        )
    ]
    live = [UUID(str(row[0])) for row in keys.rows("SELECT session_id FROM hub.session_access ORDER BY 1")]
    with statement_budget.fixture_setup("queue"):
        _mark(keys, own, "blocked", parent)
        [(block,)] = keys.rows("SELECT id FROM hub.access_limit WHERE access_key = %s", own)
        with keys.hub.pool.connection() as connection, connection.transaction():
            clone(connection, "access_limit", block, LIVE, _BLOCK)
            clone(connection, "access_limit", block, LIMITS_ENDED, _LIMIT_ENDED, keys=[own, *records])
            clone(connection, "access_limit", block, len(records), _LIMIT, keys=records)
            connection.execute(
                "INSERT INTO hub.access_pending (occasion, subject, trigger, user_id, requested_at, decided_at)"
                " SELECT 'session', gen_random_uuid()::text, %s, %s, %s, %s FROM generate_series(1, %s)",
                (access.READING, owner, now, now, CLOSED),
            )
            pending.sessions(connection, Effects(), live, access.OBSERVATION, now)
            pending.sessions(connection, Effects(), live, access.READING, now)
        quiet(migrated_db, "hub.access_limit", "hub.access_pending")
    return Queue(str(owner), live, records, now)


@pytest.mark.timing
@pytest.mark.timeout(3600)
def test_the_statements_of_the_queue_and_of_the_limits_are_measured_at_volume(keys: Keys, queue: Queue) -> None:
    work, (owner, live, records, now) = "models.access_queue", queue
    own = limits.own_key(owner)
    asked = [own, *records]
    held = _slowest(keys, work, "limits.active, no login open", lambda c: limits.active(c, asked, now))
    assert (len(held[own]), len(held)) == (LIVE + 1, 1 + len(records))
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(owner), SUBSCRIPTION, now)
    held = _slowest(keys, work, "limits.active, a login stored again", lambda c: limits.active(c, asked, now))
    assert (own in held, len(held)) == (False, len(records))
    assert len(_slowest(keys, work, "limits.renews", lambda c: limits.renews(c, owner, None, stored=now))) == LIVE + 1
    with keys.hub.pool.connection() as connection:
        listed = pending._list(connection, None, now)
    assert len(listed) == 2 * len(live) + 1
    _slowest(keys, work, "pending._SNAPSHOT", lambda c: c.execute(pending._SNAPSHOT))
    for name, after in (("first", 0), ("middle", listed[len(live)].pos), ("last", listed[-pending.BATCH].pos)):
        read = partial(pending.open_rows, upto=None, now=now, after=after)
        page = _slowest(keys, work, f"pending._OPEN, {name} page", read)
        assert len(page) == (pending.BATCH - 1 if name == "last" else pending.BATCH)
    versions = _slowest(keys, work, "pending._VERSIONS", lambda c: c.execute(pending._VERSIONS).fetchall())
    assert len(versions) == len(listed)
    key = listed[len(live)].key
    row = _slowest(keys, work, "claim", lambda c: c.execute(pending_claim._CURRENT, (now, *key)).fetchone())
    assert row[:4] == (True, *key)


@pytest.fixture
def starts(keys: Keys, parent: str, migrated_db: HubDatabase) -> datetime:
    """The volume of the sessions; the time their rows were made for."""
    now: datetime = keys.hub.clock()
    with statement_budget.fixture_setup("starts"):
        [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", parent)
        with keys.hub.pool.connection() as connection, connection.transaction():
            clone(connection, "session", parent, ENDED, _ENDED, now=now, live=LIVE)
            clone(connection, "task", task, WAITING, _WAITING_TASK)
            clone(connection, "session", parent, WAITING, _WAITING, now=now)
        quiet(migrated_db, "hub.session", "hub.task")
    return now


@pytest.mark.timing
@pytest.mark.timeout(3600)
def test_the_reads_of_the_starts_that_are_due_are_measured_at_volume(
    keys: Keys, starts: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`next_due` is measured with both positions of the switch it reads, since each position has an index of its own or
    none."""
    work, now, state = "sessions.start_waits", starts, State()
    monkeypatch.setattr(start_figures, "STATE", state)
    state.keep(now - timedelta(hours=1), {})
    due = _slowest(keys, work, "UNJUDGED_SQL", lambda c: start_figures.unjudged(c, now))
    assert due == now - timedelta(minutes=1) + timedelta(milliseconds=3)
    [(attempt,)] = keys.rows("SELECT id FROM hub.session WHERE not_before < %s ORDER BY not_before LIMIT 1", now)
    _slowest(keys, work, "DUE_SQL", lambda c: start_figures.judged(c, attempt, now))
    assert state.worst(now)[PLACEMENT] == 0.298
    for anywhere in (False, True):
        monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
        what = f"reschedule.next_due, child_anywhere={anywhere}"
        assert _slowest(keys, work, what, lambda c: next_due(c, now)) == now + timedelta(seconds=2)
