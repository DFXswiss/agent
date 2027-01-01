"""U-HUB-agents (renewal of full access, 04-crypto.md section 4.20, ADR-4880): `PUT /v1/me/agents/{id}/renewal` stores
what the person's identity signed for its active agent and `GET /v1/me/agents` hands it out. The hub refuses one that is
over, of another identity, for another agent or altered; it stores none for a revoked or foreign agent, and a
revocation clears the stored one. The route answers within 100 ms (rule E-87)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.keys import Identity
from tests.platform.hub.agents.own import OwnAgent, own_agent, user_uuid
from tests.platform.hub.agents.support import agent_row, rows, stored_agent
from tests.platform.hub.conftest import HubHarness, uuid7
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import BOUND, HubTime, _at_hub


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def own(world: World) -> OwnAgent:
    return own_agent(world.hub, world.user(), [])


def signed(own: OwnAgent, at: datetime, *, by: Identity | None = None, **changed: Any) -> dict[str, str]:
    """The renewal the person's client signs at `at` (`by` another identity, `changed` another signed field)."""
    fields: dict[str, Any] = {
        "agent_id": str(own.agent.agent_id),
        "agent_sig": own.agent.identity.sig_public(),
        "gen": 1,
        "issued_at": at,
        "user_id": own.user.id,
    }
    return agent_format.sign_fresh((by or own.user.identity).sig, **{**fields, **changed})


def url(own: OwnAgent) -> str:
    return f"/v1/me/agents/{own.agent.agent_id}/renewal"


def listed(own: OwnAgent) -> dict[str, str] | None:
    (entry,) = own.user.browser.get("/v1/me/agents").json()["agents"]
    renewal: dict[str, str] | None = entry["renewal"]
    return renewal


def test_a_renewal_of_the_persons_identity_is_stored_and_listed(world: World, own: OwnAgent) -> None:
    hub = world.hub
    assert listed(own) is None
    first = signed(own, hub.clock())
    response = own.user.browser.put(url(own), json=first)
    assert (response.status_code, response.json()) == (200, {})
    assert listed(own) == first
    hub.clock.advance(4 * 3600)
    later = signed(own, hub.clock())
    assert own.user.browser.put(url(own), json=later).status_code == 200
    # the older one of a slower client changes nothing
    assert own.user.browser.put(url(own), json=first).json() == {}
    assert listed(own) == later
    # what the hub hands out convinces a verifier that pinned the person's identity
    until = agent_format.require_fresh(
        own.user.identity.sig_public(),
        listed(own),
        agent_id=str(own.agent.agent_id),
        agent_sig=own.agent.identity.sig_public(),
        gen=1,
        now=hub.clock(),
        user_id=own.user.id,
    )
    assert format_time(until) == later["fresh_until"]


def test_the_hub_refuses_a_renewal_that_is_over_foreign_or_altered(world: World, own: OwnAgent) -> None:
    hub = world.hub
    now = hub.clock()
    day = timedelta(seconds=agent_format.FRESH_SECONDS)
    good = signed(own, now)
    longer = {**good, "fresh_until": format_time(now + day + timedelta(hours=1))}
    refused: list[tuple[dict[str, str], int, str]] = [
        (signed(own, now - day), 400, "access_not_fresh"),
        (signed(own, now + timedelta(minutes=10)), 400, "access_not_fresh"),
        (signed(own, now, by=Identity.generate()), 401, "signature_invalid"),
        # an agent holds no key of its person: it cannot renew itself
        (signed(own, now, by=own.agent.identity), 401, "signature_invalid"),
        (signed(own, now, agent_id=str(uuid7(now))), 401, "signature_invalid"),
        (signed(own, now, agent_sig=Identity.generate().sig_public()), 401, "signature_invalid"),
        (signed(own, now, gen=2), 401, "signature_invalid"),
        (signed(own, now, user_id=str(uuid7(now))), 401, "signature_invalid"),
        (longer, 401, "signature_invalid"),
        ({**good, "sig": b64u_encode(bytes(64))}, 401, "signature_invalid"),
    ]
    for body, status, code in refused:
        response = own.user.browser.put(url(own), json=body)
        assert (response.status_code, response.json()["error"]) == (status, code), body
    assert listed(own) is None


def test_no_renewal_for_an_agent_that_is_not_the_persons_active_own_one(world: World, own: OwnAgent) -> None:
    hub = world.hub
    body = signed(own, hub.clock())
    assert world.user().browser.put(url(own), json=body).status_code == 404
    older = stored_agent(hub, user_uuid(own.user))  # holds the person's identity: paired before ADR-082
    for target in (older.agent_id, uuid7(hub.clock()), "nope"):
        response = own.user.browser.put(f"/v1/me/agents/{target}/renewal", json=body)
        assert (response.status_code, response.json()) == (404, {"error": "not_found"}), target


def test_a_revocation_clears_the_renewal_and_an_old_one_cannot_come_back(world: World, own: OwnAgent) -> None:
    hub = world.hub
    body = signed(own, hub.clock())
    assert own.user.browser.put(url(own), json=body).status_code == 200
    assert own.user.browser.delete(f"/v1/me/agents/{own.agent.agent_id}").status_code == 200
    row = agent_row(hub, own.agent.agent_id)
    assert row is not None
    assert (row["state"], row["fresh_issued_at"], row["fresh_until"], row["fresh_sig"]) == ("revoked", None, None, None)
    assert listed(own) is None
    # replayed after the revocation: the renewal itself is not over yet, the hub takes it no more
    response = own.user.browser.put(url(own), json=body)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert listed(own) is None
    # the cleared values stay in the row's history (rule E-66)
    kept = rows(
        hub,
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'agent' AND row_key ->> 'id' = %s"
        " AND old_values ->> 'fresh_until' IS NOT NULL",
        str(own.agent.agent_id),
    )
    assert kept == [(1,)]


@pytest.mark.timing
def test_a_renewal_answers_within_100_ms(world: World, own: OwnAgent, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = world.hub
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)

    def renew() -> None:
        hub.clock.advance(1)  # a later end every time, so every call writes
        response = own.user.browser.put(url(own), json=signed(own, hub.clock()))
        assert response.status_code == 200, response.text

    figures, client = _at_hub(hub_time, renew)
    print(f"PUT /v1/me/agents/{{id}}/renewal: {max(figures) * 1000:.1f} ms; client {max(client) * 1000:.1f} ms")
    assert max(figures) < BOUND, figures
