"""`org catch-up --trust` end to end through the agent tool and the served hub (ADR-082 section 9.1, ADR-5003): the
person's first agent creates an organization for the person (it signs the `genesis`), a re-pairing replaces it and the
person revokes it in the browser, so the organization waits for a confirmation by name. With a passkey on the account,
the newest agent - a local agent, or the same agent made the user's hosted orchestrator - runs `org catch-up --org <org>
--trust Acme`: the hub appends its `trust` entry at once, with the agent's own proof in the audit, asks the person for
no confirmation, and the organization no longer waits."""

from __future__ import annotations

import secrets
import uuid
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.orgs.routes import TRUST
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.stepconfirm.test_step_confirmation import Person as Passkeys

from .support import Person, RealHub, pair, person, run_ok


def _rows(real: RealHub, query: str, *params: object) -> list[tuple[Any, ...]]:
    with real.harness.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def _execute(real: RealHub, query: str, *params: object) -> None:
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(query, params)


def _hosted(real: RealHub, who: Person) -> None:
    """Make the person's newest agent the user's hosted orchestrator, as the hub resolves one
    (`agent_hub.agents.keys.resolve_agent`): paired to a session of a task of the person's private organization with
    the built-in profile `orchestrator` (ADR-763)."""
    ((org, wg),) = _rows(
        real,
        "SELECT o.id, w.id FROM hub.org o JOIN hub.wg w ON w.org_id = o.id WHERE o.private AND o.created_by = %s",
        uuid.UUID(who.id),
    )
    device = real.world.device("platform")
    task, session, now = new_id(), new_id(), real.harness.clock()
    _execute(
        real,
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
        " agent_profile) VALUES (%s, %s, %s, %s, 'working', %s, %s, %s, %s)",
        task,
        org,
        wg,
        who.id,
        now,
        now,
        now,
        Jsonb(BUILTIN[ORCHESTRATOR].as_json()),
    )
    _execute(
        real,
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
        session,
        task,
        org,
        wg,
        who.id,
        device.id,
        now,
    )
    _execute(
        real,
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
        task,
        who.id,
        now,
    )
    _execute(
        real,
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        device.id,
        secrets.token_bytes(64),
        who.agent_id,
    )


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_org_catch_up_trust_passes_with_the_agents_own_proof(real: RealHub, side: str) -> None:
    carol = person(real, "Carol")
    pair(real, carol)
    first = carol.agent_id
    org = str(
        run_ok(carol.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Carol")[
            "org_id"
        ]
    )
    pair(real, carol, "--replace", "--reason", "a new computer")
    revoked = carol.actor.browser.delete(f"/v1/me/agents/{first}")
    assert revoked.status_code == 200, revoked.text
    Passkeys(real.harness, carol.id, carol.actor.browser)
    # the revoked agent held the person's credential key: the next command replaces it, with the agent's own proof too
    status = run_ok(carol.tool, "status")
    assert status["upkeep"]["credentials"]["status"] == "rotated"
    (waiting,) = [item for item in status["unconfirmed_orgs"] if item["org_id"] == org]
    assert waiting["name"] == "Acme"
    if side == "hosted":
        _hosted(real, carol)
    run_ok(carol.tool, "org", "catch-up", "--org", org, "--trust", "Acme")
    assert _rows(
        real, "SELECT count(*) FROM hub.membership_entry WHERE org_id = %s AND type = 'trust'", uuid.UUID(org)
    ) == [(1,)]
    proofs = _rows(
        real,
        "SELECT detail->>'act', detail->>'proof', actor_id::text, agent_id::text FROM hub.audit"
        " WHERE action = 'agent.proof' AND target_id = %s",
        org,
    )
    assert proofs == [(TRUST, "agent_key", carol.id, carol.agent_id)]
    assert _rows(real, "SELECT count(*) FROM hub.step_confirmation") == [(0,)]
    assert [item["org_id"] for item in run_ok(carol.tool, "status")["unconfirmed_orgs"]] == []
