"""U-HUB-models (timing, ADR-1191, ADR-4686): the listing of the hub's continuations for a device whose `HELD` oldest
due ones are all held by the limit of one access, more than a page of them, with the only free one behind them: the
listing alone, and the whole `GET /v1/device/notices`.

The slowest listing is the row `WORK notices.held_page` of the list of the response times; the test judges no time
(ADR-3753)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db.pool import transaction
from agent_hub.notices import model_wake as notices
from agent_hub.scheduler import settings
from agent_hub.sessions import model_wake
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measured import measured
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.models.test_refused_login import LIMITED, _listed
from tests.platform.hub.models.test_wake_held import _handed, _planned
from tests.platform.hub.operations.test_remote_children_timing import _v7

HELD = notices.DUE_PAGE_LIMIT + 100
CALLS = 20
ROOM = 200
TASK, SESSION, WAKE = _v7("'heldtask' || i"), _v7("'held' || i"), _v7("'heldwake' || i")


@pytest.fixture
def free(keys: Keys, owner: psycopg.Connection[Any]) -> Iterator[str]:
    """The one session whose continuation may start, behind `HELD` held ones of other tasks."""
    settings.bind(keys.hub.config)
    model_wake._Cursor.last = model_wake._FIRST
    with statement_budget.fixture_setup("free"):
        (first, _), (last, _) = _planned(keys, 2)
        other = _further(keys, keys.bill.scene.reader.id, 20)
        keys.execute("UPDATE hub.session_access SET source = 'shared', key = %s WHERE session_id = %s", other, last)
        [(task, wake)] = keys.rows("SELECT task_id, id FROM hub.model_wake WHERE session_id = %s", first)
        values = {"session": first, "count": HELD}
        with keys.hub.pool.connection() as connection, connection.transaction():
            clone(connection, "task", task, HELD, {"id": TASK, "number": "NULL", "rank": "NULL"})
            clone(connection, "session", first, HELD, {"id": SESSION, "task_id": TASK, "vm_id": "NULL"})
            connection.execute(
                "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
                f" SELECT {SESSION}, n.seq, n.state, n.reason, n.at, n.received_at FROM hub.session_transition n,"
                " generate_series(1, %(count)s) i WHERE n.session_id = %(session)s",
                values,
            )
            connection.execute(
                "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at,"
                f" placed_at) SELECT {SESSION}, q.seq, q.kind, q.source, q.key, q.cause, q.applied, q.decided_at,"
                " q.placed_at FROM hub.session_access q, generate_series(1, %(count)s) i"
                " WHERE q.session_id = %(session)s",
                values,
            )
            earlier = {"id": WAKE, "wake_id": WAKE, "task_id": TASK, "session_id": SESSION}
            earlier["due_at"] = "t.due_at - i * interval '1 millisecond'"
            clone(connection, "model_wake", wake, HELD, earlier)
            key = model_wake.accesses(connection, [UUID(first)])[UUID(first)]
        now = keys.hub.clock()
        keys.execute(LIMITED, key, now, now + timedelta(hours=1), now, first)
        owner.execute("ANALYZE hub.task, hub.session, hub.session_access, hub.session_transition, hub.model_wake")
    yield last
    settings.unbind()
    model_wake.KEPT.clear()


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_the_listing_behind_a_full_page_of_held_continuations_is_measured(
    keys: Keys, fleet: Fleet, free: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with transaction(keys.hub.pool) as connection:
        values = {"device": keys.device.id, "now": keys.hub.clock(), "limit": HELD, **notices._FIRST}
        oldest = connection.execute(notices._LISTED, values).fetchall()
    assert len(oldest) == HELD
    assert free not in {str(row[1]) for row in oldest}  # it stands behind more than a page
    durations = []
    for _ in range(CALLS):
        began = time.perf_counter()
        assert _handed(keys, ROOM) == [free]
        durations.append(time.perf_counter() - began)
    measured("notices.held_page", max(durations), f"{HELD} held continuations")
    _listed(keys, fleet)  # the app builds its stack with the first request
    timer = Timer(keys.hub.app.middleware_stack)
    monkeypatch.setattr(keys.hub.app, "middleware_stack", timer)
    for _ in range(CALLS):
        assert [notice["session_id"] for notice in _listed(keys, fleet)] == [free]
    print(f"GET /v1/device/notices behind {HELD} held continuations: {max(timer.seen) * 1000:.2f} ms")
