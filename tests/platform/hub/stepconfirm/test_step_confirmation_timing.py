"""U-HUB-stepconfirm (timing, ADR-1750 gap G1, ADR-1191): the person's step confirmation answers each call within the
maximum in the hub's process, on a real PostgreSQL, and so does each statement of its gate.

Volume: 200,000 rows of `hub.step_confirmation` of other users and agents (used, declined and expired ones), and 2,000
rows of the measured user and agent on other targets, decided and undecided, most of them expired - the rows a long
use leaves, since the hub never deletes one (E-66).

Calls, each measured by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`, `Bench`,
ADR-1191 section 2), every one of `CALLS` calls below the maximum (section 1); what a call needs is prepared before it,
outside the timer, through the owner's connection (`Bench.resets`):
- the gate refusing a new request of a local agent (`requested`: a new row, its audit and the settled refusal);
- the gate naming the same open request again;
- the gate consuming a confirmed request and admitting it (the route then revokes a fresh agent of the user);
- `GET /v1/me/step-confirmations` with 50 open confirmations and the cut;
- `POST /v1/me/step-confirmations/search`, oldest first;
- `POST .../{id}/confirm` with a fresh passkey assertion (the ceremony begins in the reset);
- `POST .../{id}/decline`.

Statements: the gate's consumption, its lookup of the open or declined request, its insert and the person's open list,
also searched and oldest first (`agent_hub.events.views`), each timed on a new connection, its `FIRST` first executions
and `WARM` more, every one below the maximum."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.events import views
from agent_hub.http import limits
from agent_hub.stepconfirm import gate, person
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.stepconfirm.test_step_confirmation import Person, required
from tests.platform.hub.stepconfirm.test_step_confirmation import person as person_of

OTHERS, OWN = 200_000, 2_000
FIRST, WARM = 5, 15
SHA = b"\x01" * 32
VOLUME = f"""
INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256, created_at,
  expires_at, decided_at, outcome, used_at)
SELECT {V7}, {V7}, {V7}, 'DELETE', '/v1/me/agents/{{agent_id}}', '/v1/me/agents/' || n, %(sha)s, %(old)s,
  %(old)s + interval '5 minutes', CASE WHEN n %% 3 = 0 THEN NULL ELSE %(old)s END,
  CASE WHEN n %% 3 = 0 THEN NULL WHEN n %% 3 = 1 THEN 'confirmed' ELSE 'declined' END,
  CASE WHEN n %% 3 = 1 THEN %(old)s END
FROM generate_series(1, %(others)s) n;
INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256, created_at,
  expires_at, decided_at, outcome, used_at)
SELECT {V7}, %(user)s, %(agent)s, 'DELETE', '/v1/me/agents/{{agent_id}}', '/v1/me/agents/own-' || n, %(sha)s,
  %(old)s, %(old)s + interval '5 minutes', CASE WHEN n %% 2 = 0 THEN %(old)s END,
  CASE WHEN n %% 2 = 0 THEN 'confirmed' END, CASE WHEN n %% 4 = 0 THEN %(old)s END
FROM generate_series(1, %(own)s) n;
INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256, created_at,
  expires_at)
SELECT {V7}, %(user)s, %(agent)s, 'PUT', '/v1/vault/items/{{id}}/send', '/v1/vault/items/open-' || n, %(sha)s, %(now)s,
  %(now)s + interval '1 hour' FROM generate_series(1, 60) n;
ANALYZE hub.step_confirmation
"""


def statement_figures(connect: Any, statement: str, values: Any) -> tuple[float, float]:
    """The slowest of the `FIRST` first and the `WARM` further executions of `statement` on a new connection, in
    seconds; each runs in a transaction that is rolled back, so a write leaves nothing."""
    durations = []
    with connect() as connection:
        for _ in range(FIRST + WARM):
            with connection.transaction(force_rollback=True):
                started = time.perf_counter()
                cursor = connection.execute(statement, values)
                if cursor.description is not None:
                    cursor.fetchall()
                durations.append(time.perf_counter() - started)
    return max(durations[:FIRST]), max(durations[FIRST:])


def seed(owner: psycopg.Connection[Any], hub: Any, user: str, agent: UUID) -> None:
    """The volume of the module docstring (`VOLUME`)."""
    old = hub.clock() - timedelta(days=30)
    values = {"sha": SHA, "old": old, "now": hub.clock(), "user": user, "agent": agent, "others": OTHERS, "own": OWN}
    for statement in VOLUME.split(";"):
        if statement.strip():
            owner.execute(statement, values)


def time_statements(hub: Any, user: UUID, agent: UUID) -> dict[str, tuple[float, float]]:
    """Each statement of the gate and the person's open list with its real parameters (`statement_figures`)."""
    pool = hub.pool

    def connect() -> psycopg.Connection[Any]:
        return psycopg.connect(pool.conninfo, **(pool.kwargs or {}))

    now, listed = hub.clock(), person._SOURCE
    request = (user, agent, "DELETE", "/v1/me/agents/own-2", SHA)
    statements = {
        "consume": (gate._CONSUME, (now, *request, now)),
        "pending": (gate._PENDING, (*request, now)),
        "insert": (
            gate._INSERT,
            (
                uuid7(),
                *request[:3],
                "/v1/me/agents/{agent_id}",
                "/v1/me/agents/x",
                SHA,
                Jsonb({"allow": True}),
                now,
                now + gate.TTL,
                None,
            ),
        ),
        "open list": (
            f"SELECT {listed.columns} FROM {listed.table} WHERE {listed.where} ORDER BY {listed.order('DESC')}"
            " LIMIT %(limit)s",
            {"user": user, "now": now, "limit": person.LIST_LIMIT + 1},
        ),
        "open list searched, oldest first": (
            views.narrowed_statement(listed, views.view("oldest", "open-6"), after=False),
            {
                "user": user,
                "now": now,
                "searched_text": "open-6",
                "scan": views.SCAN,
                "last": views.SCAN - 1,
                "limit": person.LIST_LIMIT + 1,
            },
        ),
    }
    timed = {name: statement_figures(connect, statement, args) for name, (statement, args) in statements.items()}
    for name, (first, warm) in timed.items():
        print(f"ms statement {name} first {first * 1000:.1f} warm {warm * 1000:.1f}")
    return timed


@pytest.mark.timing
def test_the_step_confirmation_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    owner_person: Person = person_of(checkpoints)
    hub = owner_person.hub
    user = owner_person.user_id
    agent_key = stored_agent(hub, UUID(user))
    agent = agent_key.client(hub)
    seed(owner, hub, user, agent_key.agent_id)
    quiet(migrated_db, "hub.step_confirmation")
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)
    state: dict[str, Any] = {}

    def tick() -> None:
        hub.clock.advance(1)

    def victim() -> str:
        return f"/v1/me/agents/{stored_agent(hub, UUID(user)).agent_id}"

    def fresh_request() -> None:
        tick()
        state["path"] = victim()

    def named_again() -> None:
        tick()
        if "same" not in state:
            state["same"] = victim()
            required(agent.delete(state["same"]))

    def confirmed() -> None:
        tick()
        path = victim()
        ident = uuid7()
        owner.execute(
            "INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256,"
            " created_at, expires_at, decided_at, outcome, proven_by) VALUES (%s, %s, %s, 'DELETE',"
            " '/v1/me/agents/{agent_id}', %s, sha256(''::bytea), %s, %s, %s, 'confirmed', 'x')",
            (ident, user, agent_key.agent_id, path, hub.clock(), hub.clock() + gate.TTL, hub.clock()),
        )
        state["path"] = path

    def open_one() -> None:
        tick()
        ident = uuid7()
        owner.execute(
            "INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256,"
            " fields, created_at, expires_at) VALUES (%s, %s, %s, 'PUT', '/v1/vault/items/{id}/send', %s, %s,"
            " '{\"confirm\": false}', %s, %s)",
            (
                ident,
                user,
                agent_key.agent_id,
                f"/v1/vault/items/{ident}/send",
                SHA,
                hub.clock(),
                hub.clock() + gate.TTL,
            ),
        )
        state["ident"] = ident

    def to_confirm() -> None:
        open_one()
        state["assertion"] = owner_person.assertion()

    def ok(response: Any) -> Any:
        assert response.status_code == 200, response.text
        return response.json()

    bench.routes = {
        "gate: a new request refused (requested)": lambda: required(agent.delete(state["path"])),
        "gate: the open request named again": lambda: required(agent.delete(state["same"])),
        "gate: a confirmed request consumed and admitted": lambda: ok(agent.delete(state["path"])),
        "GET /v1/me/step-confirmations": lambda: ok(owner_person.browser.get("/v1/me/step-confirmations")),
        "POST /v1/me/step-confirmations/search": lambda: ok(
            owner_person.browser.post("/v1/me/step-confirmations/search", json={"q": "OPEN-6", "sort": "oldest"})
        ),
        "POST /v1/me/step-confirmations/{confirmation_id}/confirm": lambda: ok(
            owner_person.browser.post(
                f"/v1/me/step-confirmations/{state['ident']}/confirm", json={"assertion": state["assertion"]}
            )
        ),
        "POST /v1/me/step-confirmations/{confirmation_id}/decline": lambda: ok(
            owner_person.browser.post(f"/v1/me/step-confirmations/{state['ident']}/decline", json={})
        ),
    }
    bench.resets = {
        "gate: a new request refused (requested)": fresh_request,
        "gate: the open request named again": named_again,
        "gate: a confirmed request consumed and admitted": confirmed,
        "GET /v1/me/step-confirmations": tick,
        "POST /v1/me/step-confirmations/search": tick,
        "POST /v1/me/step-confirmations/{confirmation_id}/confirm": to_confirm,
        "POST /v1/me/step-confirmations/{confirmation_id}/decline": open_one,
    }
    measured = {name: bench.measure(name, calls=100, warm=10) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    listed = ok(owner_person.browser.get("/v1/me/step-confirmations"))
    assert (len(listed["confirmations"]), listed["cut"]) == (person.LIST_LIMIT, True)

    timed = time_statements(hub, UUID(user), agent_key.agent_id)
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
    slow = {name: pair for name, pair in timed.items() if max(pair) >= BOUND_SECONDS}
    assert not slow, slow
