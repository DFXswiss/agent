"""U-HUB-agents (ADR-5003, row A3 of ADR-4749): the person's agent with full access makes a session an orchestrator.

The agent does what the person's page does (`test_orchestrator.py`), with its own key: it asks for the session's keys,
confirms them with its certificate for the limits of a session, and signs the handover. Here: that the session's agent
ends with the agent that made it, and everybody who must not pass. The same outcome as the person's, the proof in the
audit and the notice are `test_agent_person_parity_routes.py` and `test_steps.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from agent_hub.crypto.keys import Identity
from agent_hub.device.features import LOG_AGENT_CHAIN
from tests.platform.hub.agents.own import (
    OwnAgent,
    add_batch,
    confirm_body,
    confirming,
    own_agent,
    submitted,
    user_uuid,
)
from tests.platform.hub.agents.support import (
    Handover,
    TestAgent,
    agent_row,
    handover,
    new_agent,
    revoke_after_gate,
    rows,
    stored_agent,
)
from tests.platform.hub.agents.test_orchestrator import Scene, execute, handover_body, insert_session, registration
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World

INVALID = (401, "signature_invalid")
FORBIDDEN = (403, "forbidden")
REVOKED = (401, "key_revoked")


@dataclass
class Made:
    """The scene of a session with the person's agent `first`, which has full access."""

    scene: Scene
    first: OwnAgent

    @property
    def hub(self) -> HubHarness:
        return self.scene.hub

    def keys(self) -> TestAgent:
        """The agent asks, and the session's device registers the keys."""
        assert self.scene.request(self.first.actor.browser).status_code == 200
        agent = new_agent(self.hub)
        body = registration(self.scene, agent)
        answer = self.scene.device_client().post("/v1/device/orchestrator-pairings", json=body)
        assert answer.status_code == 200, answer.text
        return agent

    def confirmation(self, agent: TestAgent, access: str = "session") -> Handover:
        person, chain = self.scene.user, confirming(self.first)
        cert = chain.certificate(agent, person.id, 2, access)
        batch = add_batch(self.scene.draft, person, agent, gen=2, cert=cert, access=access, by=chain)
        return handover(agent, person.id, person.identity, gen=2, cert=cert, batches=[batch])

    def confirmed(self) -> tuple[TestAgent, Handover]:
        agent = self.keys()
        made = self.confirmation(agent)
        answer = self.first.actor.browser.post("/v1/me/agents", json=made.body)
        assert answer.status_code == 200, answer.text
        submitted(self.scene.draft)
        return agent, made

    def hand_over(self, agent: TestAgent, made: Handover, signer: Identity, client: Any = None) -> Any:
        body = handover_body(self.scene, agent, made.secret, signer=signer)
        path = f"/v1/agent-pairings/{agent.agent_id}/orchestrator-handover"
        return (client or self.first.actor.browser).post(path, json=body)


@pytest.fixture
def made(hub: HubHarness) -> Made:
    world = World(hub)
    user = world.user()
    draft, device = world.private_org(user), world.device("platform")
    first = own_agent(hub, user, [draft], access="full")
    task, session = insert_session(hub, draft, user, device)
    return Made(Scene(world, Fleet(world), user, draft, device, task, session), first)


def code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


def state(made: Made, agent: TestAgent) -> Any:
    row = agent_row(made.hub, agent.agent_id)
    assert row is not None
    return row["state"]


def test_the_session_claims_and_ends_with_the_agent_that_made_it(made: Made) -> None:
    agent, confirmed = made.confirmed()
    signer = made.first.actor.identity
    assert made.hand_over(agent, confirmed, signer).status_code == 200
    agent.user_id = user_uuid(made.scene.user)
    claimed = agent.client(made.hub).post("/v1/agent/claim", json=confirmed.claim_body)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["chain"] == confirming(made.first).chain
    assert state(made, agent) == "active"
    ended = made.scene.user.browser.delete(f"/v1/me/agents/{made.first.actor.id}")
    assert ended.status_code == 200, ended.text
    assert state(made, agent) == "revoked"


def test_an_agent_never_names_full_access_for_a_session(made: Made) -> None:
    agent = made.keys()
    body = made.confirmation(agent, "full").body
    assert code(made.first.actor.browser.post("/v1/me/agents", json=body)) == INVALID
    assert state(made, agent) == "open"


def test_only_who_confirmed_signs_the_handover(made: Made) -> None:
    """Neither the person's key nor the session's own signs for the agent that confirmed; the person's browser may
    hand over what that agent signed, because the signature decides."""
    agent, confirmed = made.confirmed()
    for signer in (made.scene.user.identity, agent.identity, made.scene.device.identity):
        assert code(made.hand_over(agent, confirmed, signer)) == INVALID
    signer = made.first.actor.identity
    assert made.hand_over(agent, confirmed, signer, made.scene.user.browser).status_code == 200


def test_nobody_else_makes_a_session_an_orchestrator(made: Made) -> None:
    hub, scene = made.hub, made.scene
    foreign = own_agent(hub, scene.world.user(), [], access="full")
    assert code(scene.request(foreign.actor.browser)) == (404, "not_found")
    revoked = stored_agent(hub, scene.user_id, state="revoked")
    assert code(scene.request(revoked.client(hub))) == REVOKED
    # an agent that still holds a copy of the person's identity converts itself first
    assert code(scene.request(stored_agent(hub, scene.user_id).client(hub))) == FORBIDDEN
    # the agent of a session, here the one made an orchestrator a moment ago
    agent, confirmed = made.confirmed()
    made.hand_over(agent, confirmed, made.first.actor.identity)
    agent.user_id = scene.user_id
    agent.client(hub).post("/v1/agent/claim", json=confirmed.claim_body)
    assert code(scene.request(agent.client(hub))) == FORBIDDEN


def test_the_agent_of_an_account_without_a_passkey_makes_a_session_an_orchestrator(made: Made) -> None:
    """It holds the account's identity and signs with it as the page does. The session's agent gets an identity of its
    own with the limits of a session, and a revoked agent of such an account asks for nothing."""
    hub, scene = made.hub, made.scene
    execute(hub, "DELETE FROM hub.passkey WHERE user_id = %s", scene.user.id)
    alone = stored_agent(hub, scene.user_id).client(hub)
    assert scene.request(alone).status_code == 200
    agent = new_agent(hub)
    answer = scene.device_client().post("/v1/device/orchestrator-pairings", json=registration(scene, agent))
    assert answer.status_code == 200, answer.text
    confirmed = confirm_body(hub, agent, scene.user, [scene.draft], gen=2, access="session")
    answer = alone.post("/v1/me/agents", json=confirmed.body)
    assert answer.status_code == 200, answer.text
    submitted(scene.draft)
    assert made.hand_over(agent, confirmed, scene.user.identity, alone).status_code == 200
    agent.user_id = scene.user_id
    claimed = agent.client(hub).post("/v1/agent/claim", json=confirmed.claim_body)
    assert (claimed.status_code, claimed.json()["identity"]) == (200, "own")
    assert code(scene.request(agent.client(hub))) == FORBIDDEN
    assert code(scene.request(stored_agent(hub, scene.user_id, state="revoked").client(hub))) == REVOKED


def test_an_agent_revoked_after_the_gate_asks_for_nothing(made: Made, monkeypatch: pytest.MonkeyPatch) -> None:
    revoke_after_gate(monkeypatch)
    assert code(made.scene.request(made.first.actor.browser)) == REVOKED
    assert rows(made.hub, "SELECT orchestrator_at FROM hub.session WHERE id = %s", made.scene.session) == [(None,)]


def test_a_device_that_reads_no_agents_signature_is_not_asked(made: Made) -> None:
    device = made.scene.device.id
    older = "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s"
    execute(made.hub, older, LOG_AGENT_CHAIN, device)
    answer = made.scene.request(made.first.actor.browser)
    assert (answer.status_code, answer.json()) == (409, {"error": "peer_outdated", "detail": {"devices": [device]}})
    assert made.scene.request().status_code == 200  # the person's own confirmation needs no such device
