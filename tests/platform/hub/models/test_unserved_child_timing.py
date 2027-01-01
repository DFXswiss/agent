"""U-HUB-models (timing, ADR-1191, ADR-4686): the order of a running subagent that nothing serves, renewed after
`ORDERS` orders without an access, in a task with `SIBLINGS` more subagents that wait the same way and with `NOTICES`
notices of other tasks for its owner: the whole decision, the two reads that tell a deleted credential from one that was
never there, and the rule that tells the owner of a wait once.

The slowest figure is the row `WORK models.unserved_child` of the list of the response times; the test judges no time
(ADR-3753)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.models import access, limits
from agent_hub.models.access import Order
from agent_hub.notifications import rules
from tests.platform.hub import statement_budget
from tests.platform.hub.measured import measured
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _child, _decide, _session, _settings
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.operations.test_remote_children_timing import _v7

WORK = "models.unserved_child"
ORDERS, SIBLINGS, NOTICES = 10_000, 99, 50_000
CALLS = 20
SIBLING = _v7("'sibling' || i")
OTHER_NOTICES = (
    "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
    " SELECT gen_random_uuid(), t.owner_id, 'task.attention', t.org_id, t.wg_id, gen_random_uuid(),"
    " 'blocked:model_access_missing:' || n, %(now)s + make_interval(secs => n) FROM hub.session s"
    " JOIN hub.task t ON t.id = s.task_id, generate_series(1, %(count)s) AS n WHERE s.id = %(session)s"
)


@pytest.fixture
def waiting(keys: Keys, owner: psycopg.Connection[Any]) -> str:
    """A subagent whose credential was deleted after the provider refused its turn, beside the volume."""
    with statement_budget.fixture_setup("waiting"):
        writer = keys.bill.scene.writer.id
        _settings(keys, "api_key")
        child = _child(keys, _session(keys), model_access="api_key")
        _record(keys, writer, "anthropic_api_key")
        assert _decide(keys, child, T0, applied=True) == Order("api_key", "own")
        for state, reason in (("working", None), ("idle", "model_rate_limit")):
            keys.bill.meter.desk.transition(child, state, reason)
        keys.execute("DELETE FROM hub.credential WHERE owner_id = %s", writer)
        _decide(keys, child, T0, trigger=access.TIMER, again=True, notices=[])
        [(newest,)] = keys.rows(
            "SELECT id FROM hub.access_decision WHERE session_id = %s ORDER BY seq DESC LIMIT 1", child
        )
        values = {"session": child, "count": SIBLINGS}
        with keys.hub.pool.connection() as connection, connection.transaction():
            clone(connection, "access_decision", newest, ORDERS, {"id": "gen_random_uuid()", "seq": "t.seq + i"})
            connection.execute("UPDATE hub.session_access SET seq = seq + %s WHERE session_id = %s", (ORDERS, child))
            clone(
                connection, "session", child, SIBLINGS, {"id": SIBLING, "agent_path": "(i + 1)::text", "vm_id": "NULL"}
            )
            connection.execute(
                "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
                f" SELECT {SIBLING}, n.seq, n.state, n.reason, n.at, n.received_at FROM hub.session_transition n,"
                " generate_series(1, %(count)s) i WHERE n.session_id = %(session)s",
                values,
            )
            connection.execute(
                "INSERT INTO hub.session_access (session_id, seq, wait, cause, applied, decided_at)"
                f" SELECT {SIBLING}, q.seq, q.wait, q.cause, q.applied, q.decided_at FROM hub.session_access q,"
                " generate_series(1, %(count)s) i WHERE q.session_id = %(session)s",
                values,
            )
            connection.execute(OTHER_NOTICES, {"now": T0, "count": NOTICES, "session": child})
        owner.execute(
            "ANALYZE hub.access_decision, hub.session, hub.session_access, hub.session_transition, hub.notification"
        )
    return child


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_the_order_of_a_subagent_that_nothing_serves_is_measured(keys: Keys, waiting: str) -> None:
    def timed(what: str, call: Callable[[int], object], expected: Callable[[int], object]) -> None:
        durations = []
        for turn in range(1, CALLS + 1):
            began = time.perf_counter()
            found = call(turn)
            durations.append(time.perf_counter() - began)
            assert found == expected(turn), what
        measured(WORK, max(durations), what)

    told: list[Any] = []

    def renewed(turn: int) -> Order | None:
        at = T0 + turn * limits.PROBE
        return _decide(keys, waiting, at, trigger=access.TIMER, again=True, notices=told)

    timed(
        "the whole decision",
        renewed,
        lambda turn: Order(wait_until=T0 + (turn + 1) * limits.PROBE, reason=access.UNAVAILABLE),
    )
    assert [row for row in told if row.kind == rules.TASK_ATTENTION] == []  # told with the first order of the wait
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", waiting)
    with transaction(keys.hub.pool) as connection:
        timed(
            "the last order that named an access",
            lambda _: [row[:2] for row in connection.execute(access.LAST_ACCESS, (UUID(waiting),)).fetchall()],
            lambda _: [("api_key", "own")],
        )
        timed(
            "whether a record is stored",
            lambda _: connection.execute(access.RECORD_STORED, (uuid7(),)).fetchone(),
            lambda _: None,
        )
        timed("the notice of the wait", lambda _: rules.access_rule(connection, task, T0), lambda _: [])
