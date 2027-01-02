"""U-HUB-agents (ADR-5003, rows A1 of ADR-4749): the person's agent with full access connects a further agent.

The confirming agent signs the new agent's certificate with its own key (`v: 4`); the chain in the log leads to the
person's signature. Here: what the new agent gets, who cannot confirm one, and that every agent ends with the one that
confirmed it, so a stolen key leaves nothing behind once it is revoked. The same outcome as the person's, the proof in
the audit and the notice are `test_agent_person_parity_routes.py` and `test_steps.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from agent_hub.agents.notify import KIND
from tests.platform.hub.agents import test_key_forms as key_forms
from tests.platform.hub.agents.own import (
    Confirming,
    OwnAgent,
    add_batch,
    agent_actor,
    confirming,
    own_agent,
    paired,
    submitted,
    user_uuid,
)
from tests.platform.hub.agents.route_parity_stage import session_agent
from tests.platform.hub.agents.support import (
    Handover,
    TestAgent,
    agent_row,
    certificate,
    gesture_client,
    handover,
    revoke_after_gate,
    rows,
    stored_agent,
)
from tests.platform.hub.auth.authenticator import Account, FakeBrowser
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.orgs.support import Actor, OrgDraft, World

Json = dict[str, Any]
PATH = "/v1/me/agents"
INVALID = (401, "signature_invalid")
FORBIDDEN = (403, "forbidden")
REVOKED = (401, "key_revoked")


@dataclass
class Scene:
    """A person with one organization and an agent the person gave full access."""

    world: World
    draft: OrgDraft
    person: Actor
    first: OwnAgent
    chain: Confirming

    @property
    def hub(self) -> HubHarness:
        return self.world.hub

    def made(
        self, agent: TestAgent, by: Confirming, *, gen: int = 2, access: str = "full", cert: Any = None
    ) -> Handover:
        """The confirmation of `agent` by `by`, with the entry and the copies of the keys `by` writes."""
        cert = cert or by.certificate(agent, self.person.id, gen, access)
        batch = add_batch(self.draft, self.person, agent, gen=gen, cert=cert, access=access, by=by)
        return handover(agent, self.person.id, self.person.identity, gen=gen, cert=cert, batches=[batch])

    def connect(self, by: Confirming, *, gen: int = 2) -> tuple[TestAgent, Confirming, Json]:
        """A further agent, confirmed by `by` and claimed; the answer of its claim."""
        agent = paired(self.hub)
        made = self.made(agent, by, gen=gen)
        response = by.actor.browser.post(PATH, json=made.body)
        assert (response.status_code, response.json()) == (200, {"agent_id": str(agent.agent_id)})
        submitted(self.draft)
        agent.user_id = user_uuid(self.person)
        claimed = agent.client(self.hub).post("/v1/agent/claim", json=made.claim_body)
        assert claimed.status_code == 200, claimed.text
        following = by.confirms(agent, agent_actor(self.hub, agent), self.person.id, gen)
        return agent, following, claimed.json()

    def state(self, agent: TestAgent) -> Any:
        row = agent_row(self.hub, agent.agent_id)
        assert row is not None
        return row["state"]


@pytest.fixture
def scene(hub: HubHarness) -> Scene:
    world = World(hub)
    draft = world.public_org()
    first = own_agent(hub, draft.founder, [draft], access="full")
    return Scene(world, draft, draft.founder, first, confirming(first))


def code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


def test_the_agents_confirmation_gives_what_the_persons_gives(scene: Scene) -> None:
    hub = scene.hub
    agent, following, claimed = scene.connect(scene.chain)
    # the new agent learns the chain that proves its certificate, and the person sees who connected it
    assert (claimed["identity"], claimed["gen"], claimed["chain"]) == ("own", 2, scene.chain.chain)
    listed = {row["agent_id"]: row for row in scene.person.browser.get(PATH).json()["agents"]}
    shown = listed[str(agent.agent_id)]
    assert (shown["state"], shown["confirmed_by"], shown["chain"]) == (
        "active",
        scene.first.actor.id,
        scene.chain.chain,
    )
    assert listed[scene.first.actor.id]["confirmed_by"] is listed[scene.first.actor.id]["chain"] is None
    told = [ref for (ref,) in rows(hub, "SELECT ref FROM hub.notification WHERE kind = %s", KIND)]
    assert [ref for ref in told if f":{scene.first.actor.id}:" in ref]
    # it has full access itself: a step of the person, and a further agent
    other = stored_agent(hub, agent.user_id)
    assert agent.client(hub).delete(f"{PATH}/{other.agent_id}").status_code == 200
    third, _next, answer = scene.connect(following, gen=3)
    assert [link["id"] for link in answer["chain"]] == [scene.first.actor.id, str(agent.agent_id)]
    assert scene.state(third) == "active"


def test_every_agent_ends_with_the_one_that_confirmed_it(scene: Scene) -> None:
    """Revoking the first agent ends those it connected, in the same transaction; revoking one in the middle ends those
    below it and no other."""
    hub = scene.hub
    second, chain, _claimed = scene.connect(scene.chain)
    third, _chain, _claimed = scene.connect(chain, gen=3)
    beside, _chain, _claimed = scene.connect(scene.chain, gen=4)
    assert scene.person.browser.delete(f"{PATH}/{second.agent_id}").status_code == 200
    assert [scene.state(agent) for agent in (scene.first.agent, second, third, beside)] == [
        "active",
        "revoked",
        "revoked",
        "active",
    ]
    for ended in (second, third):
        assert code(ended.client(hub).get("/v1/agent/me")) == REVOKED
    told = "SELECT count(*) FROM hub.notification WHERE kind = %s"
    before = rows(hub, told, KIND)
    assert scene.person.browser.delete(f"{PATH}/{scene.first.actor.id}").status_code == 200
    assert [scene.state(agent) for agent in (scene.first.agent, beside)] == ["revoked", "revoked"]
    assert rows(hub, told, KIND) == before  # the person did it: nobody has to be told
    # what the ended agents signed stays readable, and none of them confirms another one
    assert code(scene.first.actor.browser.post(PATH, json=scene.made(paired(hub), scene.chain, gen=5).body)) == REVOKED


def test_an_agent_that_revokes_itself_takes_along_what_it_connected(scene: Scene) -> None:
    second, _chain, _claimed = scene.connect(scene.chain)
    assert scene.first.actor.browser.delete(f"{PATH}/{scene.first.actor.id}").status_code == 200
    assert (scene.state(scene.first.agent), scene.state(second)) == ("revoked", "revoked")


def test_an_agent_connected_by_another_ends_alone(scene: Scene) -> None:
    second, _chain, _claimed = scene.connect(scene.chain)
    assert second.client(scene.hub).delete(f"{PATH}/{second.agent_id}").status_code == 200
    assert (scene.state(scene.first.agent), scene.state(second)) == ("active", "revoked")


Forged = Callable[[Scene, TestAgent], Json]


def _another_pairing(scene: Scene, agent: TestAgent) -> Json:
    """The certificate of another pairing."""
    return scene.made(agent, scene.chain, cert=scene.chain.certificate(paired(scene.hub), scene.person.id, 2)).body


def _of_a_session(scene: Scene, agent: TestAgent) -> Json:
    """A certificate for the other kind of access than the hub's row gives the agent."""
    return scene.made(agent, scene.chain, access="session").body


def _another_key(scene: Scene, agent: TestAgent) -> Json:
    """Signed by the new agent itself in the name of the confirming one."""
    forged = Confirming(
        Actor(scene.first.actor.id, "agent", agent.identity, scene.first.actor.client), scene.chain.chain
    )
    return scene.made(agent, scene.chain, cert=forged.certificate(agent, scene.person.id, 2)).body


def _persons_old_form(scene: Scene, agent: TestAgent) -> Json:
    """A certificate the person's identity signed: an agent never sends one, whoever it got it from."""
    cert = certificate(agent, scene.person.id, scene.person.identity, 2)
    return scene.made(agent, scene.chain, cert=cert).body


def _another_person(scene: Scene, agent: TestAgent) -> Json:
    """A certificate for another person."""
    stranger = scene.world.user()
    return scene.made(agent, scene.chain, cert=scene.chain.certificate(agent, stranger.id, 2)).body


@pytest.mark.parametrize("forged", [_another_pairing, _of_a_session, _another_key, _persons_old_form, _another_person])
def test_no_other_certificate_connects_an_agent(scene: Scene, forged: Forged) -> None:
    agent = paired(scene.hub)
    assert code(scene.first.actor.browser.post(PATH, json=forged(scene, agent))) == INVALID
    assert scene.state(agent) == "open"
    assert rows(scene.hub, "SELECT count(*) FROM hub.agent WHERE confirmed_by IS NOT NULL") == [(0,)]


def test_an_agent_whose_certificate_names_no_kind_connects_none(hub: HubHarness) -> None:
    """The chain has to start with a certificate of full access the person signed: an agent of before ADR-4880 is
    connected again first."""
    world = World(hub)
    user = world.user()
    first = own_agent(hub, user, [])
    agent = paired(hub)
    chain = confirming(first)
    made = handover(agent, user.id, user.identity, gen=2, cert=chain.certificate(agent, user.id, 2))
    assert code(first.actor.browser.post(PATH, json=made.body)) == INVALID


def test_nobody_else_connects_an_agent(scene: Scene) -> None:
    """Another person's agent with full access, an agent of an ordinary session of the person, and an agent the person
    revoked, each with the valid confirmation and with one of its own."""
    hub, person = scene.hub, scene.person
    agent = paired(hub)
    made = scene.made(agent, scene.chain).body
    stranger = scene.world.user()
    foreign = own_agent(hub, stranger, [], access="full")
    answer = foreign.actor.browser.post(PATH, json=made)
    assert answer.status_code in (400, 401, 409)
    private, device = stored_org(scene.world, person, private=True), scene.world.device("platform")
    assert code(session_agent(hub, person, private, device).client(hub).post(PATH, json=made)) == FORBIDDEN
    revoked = stored_agent(hub, user_uuid(person), state="revoked")
    assert code(revoked.client(hub).post(PATH, json=made)) == REVOKED
    assert code(hub.anon.post(PATH, json=made))[0] == 401
    assert scene.state(agent) == "open"


def test_an_agent_revoked_after_the_gate_connects_none(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    agent = paired(scene.hub)
    made = scene.made(agent, scene.chain).body
    revoke_after_gate(monkeypatch)
    assert code(scene.first.actor.browser.post(PATH, json=made)) == REVOKED
    assert scene.state(agent) == "open"


def test_a_pairing_is_confirmed_once(scene: Scene) -> None:
    """The pairing is the single-use challenge of this step: the same confirmation again changes nothing, and no other
    one replaces it."""
    agent = paired(scene.hub)
    made = scene.made(agent, scene.chain)
    client = scene.first.actor.browser
    assert client.post(PATH, json=made.body).status_code == 200
    submitted(scene.draft)
    notices = rows(scene.hub, "SELECT count(*) FROM hub.notification")
    assert client.post(PATH, json=made.body).status_code == 200
    assert rows(scene.hub, "SELECT count(*) FROM hub.notification") == notices
    other = handover(agent, scene.person.id, scene.person.identity, gen=2, cert=made.body["cert"])
    assert code(client.post(PATH, json={**made.body, "claim_hash": other.body["claim_hash"]})) == (409, "id_conflict")


CLAIM_REFUSED = (400, "request_invalid")


def test_the_standby_agent_of_a_code_is_active_at_once_and_ends_with_the_agent(scene: Scene) -> None:
    """ADR-5003 section 8 (A6): the agent derived the new agent's keys from a code it drew, so it claims for it in the
    same request. Whoever has the code claims again later and gets the same answer."""
    hub, agent = scene.hub, paired(scene.hub)
    made = scene.made(agent, scene.chain)
    body = {**made.body, **made.claim_body}
    answer = scene.first.actor.browser.post(PATH, json=body)
    assert (answer.status_code, answer.json()) == (200, {"agent_id": str(agent.agent_id)})
    submitted(scene.draft)
    assert scene.state(agent) == "active"
    assert code(scene.first.actor.browser.post(PATH, json=body)) == (404, "pairing_unknown")  # confirmed once
    agent.user_id = user_uuid(scene.person)
    claimed = agent.client(hub).post("/v1/agent/claim", json=made.claim_body)
    assert (claimed.status_code, claimed.json()["chain"]) == (200, scene.chain.chain)
    assert agent.client(hub).get("/v1/me").status_code == 200
    assert scene.person.browser.delete(f"{PATH}/{scene.first.actor.id}").status_code == 200
    assert scene.state(agent) == "revoked"
    assert code(agent.client(hub).post("/v1/agent/claim", json=made.claim_body)) == REVOKED


@pytest.mark.parametrize("ended", ["the agent that drew the code", "the code alone"])
def test_what_a_code_let_in_ends_with_it(scene: Scene, ended: str) -> None:
    """The attack: a thief of the agent's key drew a code, and with it connected a further agent, added a passkey and
    signed in with it. The revocation of the agent ends all of that, and so does the person who only voids the code."""
    hub, person, standby = scene.hub, scene.person, paired(scene.hub)
    made = scene.made(standby, scene.chain)
    assert scene.first.actor.browser.post(PATH, json={**made.body, **made.claim_body}).status_code == 200
    submitted(scene.draft)
    standby.user_id = user_uuid(person)
    third, _chain, _claimed = scene.connect(
        scene.chain.confirms(standby, agent_actor(hub, standby), person.id, 2), gen=3
    )
    account = Account(person.id, b"", person.identity, b"", b"")
    forms = key_forms.Scene(FakeBrowser(hub), account, standby)
    own = key_forms.added(forms)
    signed_in = forms.browser.client(key_forms.signed_in(forms, own))
    assert signed_in.get("/v1/agent/me").status_code == 200
    target = str(standby.agent_id) if ended == "the code alone" else scene.first.actor.id
    assert person.browser.delete(f"{PATH}/{target}").status_code == 200
    assert (scene.state(standby), scene.state(third)) == ("revoked", "revoked")
    assert scene.state(scene.first.agent) == ("active" if ended == "the code alone" else "revoked")
    for client in (standby.client(hub), third.client(hub), signed_in):
        assert code(client.get("/v1/agent/me")) == REVOKED
    assert code(key_forms.sign_in(forms, own)) == (400, "credential_invalid")
    assert code(standby.client(hub).post("/v1/agent/claim", json=made.claim_body)) == REVOKED


def test_nobody_else_draws_a_code(scene: Scene) -> None:
    """An agent of an ordinary session, another person's agent with full access and a revoked agent, each with a valid
    confirmation that claims at once; an altered one is refused to the agent itself."""
    hub, person, standby = scene.hub, scene.person, paired(scene.hub)
    made = scene.made(standby, scene.chain)
    body = {**made.body, **made.claim_body}
    private, device = stored_org(scene.world, person, private=True), scene.world.device("platform")
    assert code(session_agent(hub, person, private, device).client(hub).post(PATH, json=body)) == FORBIDDEN
    foreign = own_agent(hub, scene.world.user(), [], access="full")
    assert foreign.actor.browser.post(PATH, json=body).status_code in (400, 401, 409)
    revoked = stored_agent(hub, user_uuid(person), state="revoked")
    assert code(revoked.client(hub).post(PATH, json=body)) == REVOKED
    other = {**body, "cert": scene.chain.certificate(paired(hub), person.id, 2)}
    assert code(scene.first.actor.browser.post(PATH, json=other)) == INVALID
    assert scene.state(standby) == "open"
    assert rows(hub, "SELECT count(*) FROM hub.agent WHERE confirmed_by IS NOT NULL") == [(0,)]


def test_a_wrong_claim_confirms_nothing(scene: Scene) -> None:
    agent = paired(scene.hub)
    made = scene.made(agent, scene.chain)
    wrong = handover(agent, scene.person.id, scene.person.identity, gen=2).claim_body
    answer = scene.first.actor.browser.post(PATH, json={**made.body, **wrong})
    assert code(answer) == (401, "claim_invalid")
    assert scene.state(agent) == "open"
    assert rows(scene.hub, "SELECT count(*) FROM hub.agent WHERE confirmed_by IS NOT NULL") == [(0,)]


def test_nobody_else_claims_for_an_agent(scene: Scene) -> None:
    """The person's browser, an agent that holds the identity, and the confirmation of an agent on another computer: an
    agent that somebody runs claims for itself."""
    hub, person = scene.hub, scene.person
    agent = paired(hub)
    made = handover(agent, person.id, person.identity, gen=2)
    body = {**made.body, **made.claim_body}
    holder = stored_agent(hub, user_uuid(person)).client(hub)
    for client in (gesture_client(hub, user_uuid(person), agent.agent_id), holder):
        assert code(client.post(PATH, json=body)) == CLAIM_REFUSED
    own = scene.made(agent, scene.chain)
    remote = {**own.body, **own.claim_body, "handover_ct": own.body["label_ct"]}
    assert code(scene.first.actor.browser.post(PATH, json=remote)) == CLAIM_REFUSED
    assert scene.state(agent) == "open"


def test_a_chain_ends_at_its_longest_form(scene: Scene) -> None:
    """A chain holds eight agents; the last one of it confirms no further one."""
    chain = scene.chain
    for gen in range(2, 9):
        _agent, chain, _claimed = scene.connect(chain, gen=gen)
    ninth, chain, _claimed = scene.connect(chain, gen=9)
    assert len(chain.chain) == 9
    made = handover(
        paired(scene.hub), scene.person.id, scene.person.identity, gen=10, cert=scene.first.confirm.body["cert"]
    )
    assert code(ninth.client(scene.hub).post(PATH, json=made.body)) == INVALID
