"""U-HUB-operations (timing, ADR-1191, ADR-4686): what `CHILDREN` subagents on another device wait for, each with
`TURNS` former transitions, a refused turn and `PAUSES` suspensions and resumes since, every second one without an
access: the listing of `remote_children`, the whole `GET /v1/device/state` of their parent's device, and the hint to it.

The slowest listing or hint is the row `WORK operations.child_waits` of the list of the response times; the test judges
no time (ADR-3753)."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.operations import remote
from agent_hub.sessions import child_wait
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.measured import measured
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_remote_children import _remote_child, _route, _state
from tests.platform.hub.operations.test_remote_children_timing import _v7

WORK = "operations.child_waits"
CHILDREN, TURNS, PAUSES = 200, 400, 100
CALLS = 20
RATE, MISSING = "model_rate_limit", "model_access_unavailable"
CHILD = _v7("'waits' || i")
TRANSITIONS = (
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    f" SELECT {CHILD}, n, CASE WHEN n = %(stop)s THEN 'idle' WHEN n > %(stop)s"
    " THEN (ARRAY['suspended', 'resuming'])[1 + n %% 2] ELSE (ARRAY['idle', 'working'])[1 + n %% 2] END,"
    " CASE WHEN n = %(stop)s THEN %(reason)s END, x.at, x.at"
    " FROM generate_series(1, %(children)s) i CROSS JOIN generate_series(1, %(stop)s + %(pauses)s) n"
    " CROSS JOIN LATERAL (SELECT %(now)s - make_interval(secs => 600 - n) AS at) x"
)
ORDERS = (
    "INSERT INTO hub.session_access (session_id, seq, wait, cause, applied, decided_at)"
    f" SELECT {CHILD}, 1, %(wait)s::jsonb, %(cause)s::jsonb, true, %(now)s FROM generate_series(2, %(children)s, 2) i"
)


class Hints:
    """Takes the hints `tell_parent` gives its effects."""

    def __init__(self) -> None:
        self.devices: list[str] = []

    def hint(self, device: object, _frame: str, _data: object) -> None:
        self.devices.append(str(device))


@pytest.fixture
def resting(ops: Ops, owner: psycopg.Connection[Any]) -> str:
    """One refused subagent on the other device, and `CHILDREN` more of the same parent like it."""
    with statement_budget.fixture_setup("resting"):
        _task, _parent, request, child = _remote_child(ops)
        other, now = ops.scene.other_device, ops.hub.clock()
        _route(ops, request, child, "accepted", other)
        for state, reason in (("vm_assigning", None), ("working", None), ("idle", RATE)):
            seq = ops.outbox.position(other) + 1
            ops.outbox.statuses(ops.outbox.transition(seq, child, state, reason), device=other)
        ops.desk.execute(
            "UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", now + timedelta(minutes=5), child
        )
        values = {
            "children": CHILDREN,
            "stop": TURNS + 1,
            "pauses": PAUSES,
            "reason": RATE,
            "now": now,
            "wait": json.dumps({"until": format_time(now + timedelta(minutes=15)), "dfx_choice": False}),
            "cause": json.dumps({"trigger": "timer", "reason": MISSING, "since": format_time(now)}),
        }
        with ops.hub.pool.connection() as connection, connection.transaction():
            clone(
                connection, "session", child, CHILDREN, {"id": CHILD, "agent_path": "(i + 1)::text", "vm_id": "NULL"}
            )
            connection.execute(TRANSITIONS, values)
            connection.execute(ORDERS, values)
        owner.execute("ANALYZE hub.session, hub.session_access, hub.session_transition")
    return child


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_what_many_subagents_on_another_device_wait_for_is_measured(
    ops: Ops, resting: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timed(what: str, call: Callable[[], object]) -> object:
        durations, found = [], None
        for _ in range(CALLS):
            began = time.perf_counter()
            found = call()
            durations.append(time.perf_counter() - began)
        measured(WORK, max(durations), what)
        return found

    device, now, hints = UUID(ops.device.id), ops.hub.clock(), Hints()
    with ops.hub.pool.connection() as connection:
        listed: Any = timed(f"the listing of {CHILDREN + 1}", lambda: remote.listing(connection, device, now))
        timed("the hint to the parent's device", lambda: child_wait.tell_parent(connection, resting, hints))
    assert Counter(item["wait"]["reason"] for item in listed) == {RATE: CHILDREN // 2 + 1, MISSING: CHILDREN // 2}
    assert hints.devices == [ops.device.id] * CALLS
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    for _ in range(CALLS):
        assert len(_state(ops, ops.device)["remote_children"]) == CHILDREN + 1
    print(f"GET /v1/device/state with {CHILDREN + 1} waiting remote children: {max(timer.seen) * 1000:.2f} ms")
