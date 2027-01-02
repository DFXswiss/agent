"""`org catch-up --trust` end to end through the agent tool and the served hub (ADR-082 section 9.1, ADR-1750 gap G1):
the person's first agent creates an organization for the person (it signs the `genesis`), a re-pairing replaces it and
the person revokes it in the browser, so the organization waits for the person's confirmation by name; the new agent's
next command replaces the credential key the revoked one held, which the person confirms as well. With the
feature `step_confirmation` on and a passkey on the account, the newest agent - a local agent, or the same agent made
the user's hosted orchestrator - runs `org catch-up --org <org> --trust Acme`: the hub refuses the `trust` batch with
`confirmation_required`, the tool waits for the person's decision, the person confirms exactly that request in the
browser with a fresh passkey assertion, the tool sends the identical batch once more and the hub appends it; the
organization no longer waits, and the confirmation was used once."""

from __future__ import annotations

import secrets
import threading
import time
import uuid
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.stepconfirm import gate
from agent_platform import hub as tool_hub
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.stepconfirm.test_step_confirmation import Person as Passkeys

from .support import Person, RealHub, pair, person, run_ok

WAIT_S = 30.0
"""How long the test waits for the tool's request to show in the person's open list, and for the tool to end."""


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


def _confirm_when_listed(owner: Passkeys, route: str) -> str:
    """The person confirms the one open confirmation, that of a `POST` of `route`, once the tool's request shows in the
    browser's list."""
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        listed = owner.browser.get("/v1/me/step-confirmations").json()["confirmations"]
        if listed:
            (item,) = listed
            assert (item["method"], item["route"]) == ("POST", route), item
            confirmed = owner.confirm(item["confirmation_id"])
            assert confirmed.status_code == 200, confirmed.text
            return str(item["confirmation_id"])
        time.sleep(0.1)
    raise AssertionError("the tool's request never reached the person's open confirmations")


def _run_confirmed(who: Person, owner: Passkeys, route: str, *argv: str) -> tuple[str, dict[str, Any]]:
    """The command that waits for the person's one confirmation, of a request of `route`: its ID and the answer."""
    result: dict[str, Any] = {}

    def command() -> None:
        result["code"], result["document"] = who.tool.run(*argv)

    runner = threading.Thread(target=command, daemon=True)
    runner.start()
    ident = _confirm_when_listed(owner, route)
    runner.join(WAIT_S)
    assert not runner.is_alive(), "the tool did not end after the person's confirmation"
    assert (result["code"], result["document"]["ok"]) == (0, True), result
    return ident, result["document"]


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_org_catch_up_trust_waits_for_the_persons_confirmation(
    real: RealHub, side: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_hub, "CONFIRM_POLL_S", 0.2)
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
    owner = Passkeys(real.harness, carol.id, carol.actor.browser)
    # the revoked agent held the person's credential key: the next command asks the person to replace it, without a wait,
    # and the command after the confirmation does it (ADR-5858)
    assert carol.tool.run("status")[1]["error"] == "partly_refused"
    _confirm_when_listed(owner, "/v1/me/credentials/rotate")
    status = run_ok(carol.tool, "status")
    assert status["upkeep"]["credentials"]["status"] == "rotated"
    (waiting,) = [item for item in status["unconfirmed_orgs"] if item["org_id"] == org]
    assert waiting["name"] == "Acme"
    if side == "hosted":
        _hosted(real, carol)
    trust = ("org", "catch-up", "--org", org, "--trust", "Acme")
    ident, _document = _run_confirmed(carol, owner, "/v1/orgs/{org}/log", *trust)
    assert _rows(
        real, "SELECT count(*) FROM hub.membership_entry WHERE org_id = %s AND type = 'trust'", uuid.UUID(org)
    ) == [(1,)]
    steps = _rows(
        real,
        "SELECT detail->>'step', agent_id::text FROM hub.audit WHERE action = %s AND target_id = %s ORDER BY seq",
        gate.AUDIT,
        ident,
    )
    assert steps == [("requested", carol.agent_id), ("confirmed", None), ("used", carol.agent_id)]
    assert [item["org_id"] for item in run_ok(carol.tool, "status")["unconfirmed_orgs"]] == []
