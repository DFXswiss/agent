"""U-HUB-stepconfirm (timing of the state, ADR-1191): `GET /v1/me/step-confirmations/{confirmation_id}` answers each
call within the maximum in the hub's process, on a real PostgreSQL, and so does its statement.

The volume is the one of `test_step_confirmation_timing.py` (`seed`): 200,000 confirmations of other users and agents
and 2,000 of the measured user. Every one of `CALLS` calls of an agent is below the maximum, measured around the hub
app's whole ASGI stack: polls of one confirmation, which the read log only counts, and the first read of another one
each time, which also stores its row of the read log. The statement is timed on a new connection, its first executions
and further ones.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.stepconfirm.state import STATEMENT
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.quiet import quiet
from tests.platform.hub.stepconfirm.test_step_confirmation import person
from tests.platform.hub.stepconfirm.test_step_confirmation_timing import seed, statement_figures

CALLS, WARM = 100, 10


@pytest.mark.timing
def test_the_state_of_a_confirmation_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    reader = person(checkpoints)
    hub, user = reader.hub, reader.user_id
    agent_key = stored_agent(hub, UUID(user))
    agent = agent_key.client(hub)
    seed(owner, hub, user, agent_key.agent_id)
    quiet(migrated_db, "hub.step_confirmation")
    own = "SELECT id FROM hub.step_confirmation WHERE user_id = %s ORDER BY id LIMIT %s"
    idents = [str(ident) for (ident,) in owner.execute(own, (user, 1 + CALLS + WARM)).fetchall()]
    polled, others = idents[0], iter(idents[1:])
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)

    def read(ident: str) -> None:
        answer = agent.get(f"/v1/me/step-confirmations/{ident}")
        assert answer.status_code == 200, answer.text

    # the first reads come last: the measuring script enters the newest answer, and they do the most work
    bench.routes = {"a poll": lambda: read(polled), "a first read": lambda: read(next(others))}
    measured = {name: bench.measure(name, calls=CALLS, warm=WARM) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    pool: Any = hub.pool
    first, warm = statement_figures(
        lambda: psycopg.connect(pool.conninfo, **(pool.kwargs or {})), STATEMENT, (UUID(polled), UUID(user))
    )
    print(f"ms statement first {first * 1000:.1f} warm {warm * 1000:.1f}")
    assert all(max(durations) < BOUND_SECONDS for durations in measured.values()), measured
    assert max(first, warm) < BOUND_SECONDS
