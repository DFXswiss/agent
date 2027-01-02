"""U-HUB-agents (ADR-5003 section 8): what the person's agent with full access does with a passkey, a key bundle and the
recovery code, and why none of it outlives the agent.

The attack in each test is the thief of an agent's key. Before the person notices, the thief may do whatever the agent
may; after the revocation nothing the thief made may open the account:

- **A4**: the passkey the agent adds signs in the agent and never the person, gives no gesture of the person anywhere,
  and ends with the agent.
- **A7**: the bundle the agent makes waits beside the stored one, which opens the identity as before until the person's
  own client wrote one of the two.
- **A6**: the agent orders a new recovery code and never makes one of an account with a passkey; the code in force
  stays.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.auth.ceremonies import credential_reference
from agent_hub.crypto.bundle import RECOVERY_SLOT, open_bundle, passkey_slot, seal_bundle
from agent_hub.crypto.kdf import kek_from_prf, kek_from_recovery_code
from agent_hub.crypto.recovery import generate_recovery_code, recovery_id
from tests.platform.hub.agents.support import TestAgent, rows, stored_agent
from tests.platform.hub.auth.authenticator import FLAG_AT, Account, FakeBrowser, Session, seed_invite
from tests.platform.hub.auth.test_passkeys_manage import add_begin, assertion, proof_begin
from tests.platform.hub.conftest import HubHarness, SignedClient

KINDS = "SELECT recipient_id::text, ref FROM hub.notification WHERE ref LIKE 'agent_act:%%' ORDER BY id"
NO_CONTRACT = {"contract": False}


@dataclass
class Scene:
    """A person with a passkey and a browser session, and the person's local agent with full access."""

    browser: FakeBrowser
    account: Account
    agent: TestAgent

    @property
    def hub(self) -> HubHarness:
        return self.browser.hub

    @property
    def person(self) -> SignedClient:
        return self.browser.client(self.browser.login(self.account))

    @property
    def client(self) -> SignedClient:
        return self.agent.client(self.hub)

    def told(self) -> list[str]:
        """The acts of the agent the person was told of, in order."""
        found = rows(self.hub, KINDS)
        assert {recipient for recipient, _ref in found} <= {self.account.user_id}
        return [ref.removeprefix(f"agent_act:{self.agent.agent_id}:") for _recipient, ref in found]


@pytest.fixture
def scene(browser: FakeBrowser) -> Scene:
    account = browser.register(seed_invite(browser.hub))
    return Scene(browser, account, stored_agent(browser.hub, uuid.UUID(account.user_id)))


def error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


# --- A4: a passkey of the agent's own ---------------------------------------------------------------------------------


def added(scene: Scene, client: SignedClient | None = None) -> Account:
    """The agent registers a credential of its own, made by a program: no presence, no verification claimed."""
    client = client or scene.client
    begun = client.post("/v1/passkeys/register/begin", json={"add": True})
    assert begun.status_code == 200, begun.text
    made = scene.browser.authenticator.create(begun.json()["options"], flags=FLAG_AT)
    body = {"ceremony_id": begun.json()["ceremony_id"], "credential": made}
    done = client.post("/v1/passkeys/register/finish", json=body)
    assert (done.status_code, done.json()) == (200, {"user_id": scene.account.user_id, "credential_id": made["id"]})
    person = scene.account
    return Account(person.user_id, b64url_decode(made["id"]) or b"", person.identity, person.recovery_code, b"")


def signed_in(scene: Scene, own: Account) -> Session:
    return scene.browser.login(own, flags=0)


def sign_in(scene: Scene, own: Account, **begin: Any) -> Any:
    """The answer to a sign-in with the agent's credential, whatever it is."""
    begun = scene.hub.anon.post("/v1/passkeys/login/begin", json=begin).json()
    certificate, _key, _statement = scene.browser.certificate(
        b64url_decode(begun["hub_value"]) or b"", own.credential_id, flags=0
    )
    body = {"ceremony_id": begun["ceremony_id"], "certificate": certificate}
    return scene.hub.anon.post("/v1/passkeys/login/finish", json=body)


def test_the_agent_adds_a_passkey_of_its_own(scene: Scene) -> None:
    hub, person = scene.hub, scene.person
    before = person.get("/v1/me").json()["passkeys"]
    own = added(scene)
    reference = credential_reference(own.credential_id)
    assert rows(hub, "SELECT agent_id, user_id::text FROM hub.agent_passkey") == [
        (scene.agent.agent_id, scene.account.user_id)
    ]
    # never a passkey of the person, in no list and no count
    assert [item["credential_id"] for item in person.get("/v1/me").json()["passkeys"]] == [
        item["credential_id"] for item in before
    ]
    assert rows(hub, "SELECT count(*) FROM hub.passkey") == [(1,)]
    # the person sees it with the agent, and was told once
    [listed] = person.get("/v1/me/agents").json()["agents"]
    assert [item["credential_id"] for item in listed["passkeys"]] == [b64url_encode(own.credential_id)]
    assert scene.told() == [f"passkey_add:{reference}"]
    audit = "SELECT actor_id::text, agent_id, detail->>'purpose' FROM hub.audit WHERE action = 'auth.passkey_add'"
    assert rows(hub, audit) == [(scene.account.user_id, scene.agent.agent_id, "agent")]


def test_it_signs_in_the_agent_and_not_the_person(scene: Scene) -> None:
    hub = scene.hub
    session = signed_in(scene, added(scene))
    # no identity bundle: the browser of the agent holds no key of the person
    assert sorted(session.response) == ["expires_at", "key_id", "prf_expected", "user_id"]
    client = scene.browser.client(session)
    assert client.get("/v1/agent/me").status_code == 200  # a route only an agent passes
    assert rows(hub, "SELECT count(*) FROM hub.browser_session") == [(0,)]
    settings = {"model_access": "auto", "model_id": None, "locale": "de"}
    assert client.put("/v1/me/settings", json=settings).status_code == 200
    client.post("/v1/me/recovery/begin", json={})
    acted = "SELECT agent_id FROM hub.audit WHERE action = 'agent.proof' AND detail->>'act' = 'recovery_new'"
    assert rows(hub, acted) == [(scene.agent.agent_id,)]
    # what no agent may, this session may not either
    refused = client.post(f"/v1/workgroups/{uuid.uuid4()}/release-approvals", json={}, extensions=NO_CONTRACT)
    assert error(refused) == (403, "forbidden")


@pytest.mark.parametrize("how", ["agent", "all", "credential", "session"])
def test_it_ends_with_the_agent(scene: Scene, how: str) -> None:
    """The attack: the thief added a passkey and signed in with it. The revocation ends the session and the credential,
    in the answer to the next request."""
    own = added(scene)
    client = scene.browser.client(signed_in(scene, own))
    assert client.get("/v1/agent/me").status_code == 200
    person = scene.person
    if how == "session":
        assert client.post("/v1/session/end", json={}).status_code == 200
    else:
        paths = {
            "agent": f"/v1/me/agents/{scene.agent.agent_id}",
            "all": "/v1/me/agents",
            "credential": f"/v1/passkeys/{b64url_encode(own.credential_id)}",
        }
        assert person.delete(paths[how]).status_code == 200
    assert error(client.get("/v1/agent/me")) == (401, "key_revoked")
    if how == "session":  # only this browser: the agent and its credential stay
        assert scene.client.get("/v1/agent/me").status_code == 200
        assert sign_in(scene, own).status_code == 200
        return
    assert error(sign_in(scene, own)) == (400, "credential_invalid")
    assert scene.client.get("/v1/agent/me").status_code == (200 if how == "credential" else 401)
    assert person.get("/v1/me").status_code == 200  # the person's own sign-in goes on


def test_it_is_no_gesture_of_the_person(scene: Scene) -> None:
    """Wherever the hub asks for the person's passkey, the agent's is unknown: for a further passkey, a new recovery
    code, a step confirmation and the sign-in that confirms a pairing."""
    hub, own, person = scene.hub, added(scene), scene.person

    def proof() -> dict[str, str]:
        return assertion(scene.browser, own.credential_id, proof_begin(person))  # with the flags of a touch

    begun = person.post("/v1/passkeys/register/begin", json={"add": True, "assertion": proof()})
    assert error(begun) == (400, "credential_invalid")
    code = generate_recovery_code()
    bundle = seal_bundle(kek_from_recovery_code(code), own.user_id, RECOVERY_SLOT, own.identity)
    body = {"bundle_ct": bundle, "new_recovery_id": recovery_id(code), "assertion": proof()}
    assert error(person.put("/v1/me/bundles/recovery", json=body)) == (400, "credential_invalid")
    assert person.get("/v1/me").json()["passkeys"] != []
    # the person's last passkey stays the last one, and no bundle is stored for the agent's
    last = person.delete(f"/v1/passkeys/{b64url_encode(scene.account.credential_id)}")
    assert error(last) == (403, "last_passkey")
    slot = passkey_slot(own.credential_id)
    sealed = seal_bundle(secrets.token_bytes(32), own.user_id, slot, own.identity)
    for client in (person, scene.client):
        assert error(client.put(f"/v1/me/bundles/{slot}", json={"bundle_ct": sealed})) == (403, "forbidden")
    assert rows(hub, "SELECT count(*) FROM hub.bundle_stage") == [(0,)]


def test_nobody_finishes_the_ceremony_of_another(scene: Scene) -> None:
    """The agent's ceremony gives no passkey to the person's session, another agent or another person, and the person's
    gives none to the agent: a credential never changes whose it is."""
    hub, person = scene.hub, scene.person
    other = stored_agent(hub, scene.agent.user_id).client(hub)
    stranger = stored_agent(hub).client(hub)
    begun = scene.client.post("/v1/passkeys/register/begin", json={"add": True}).json()
    made = scene.browser.authenticator.create(begun["options"])
    body = {"ceremony_id": begun["ceremony_id"], "credential": made}
    for client in (person, other, stranger):
        assert error(client.post("/v1/passkeys/register/finish", json=body)) == (403, "forbidden")
    started = add_begin(scene.browser, person, scene.account).json()
    theirs = scene.browser.authenticator.create(started["options"])
    answer = scene.client.post(
        "/v1/passkeys/register/finish", json={"ceremony_id": started["ceremony_id"], "credential": theirs}
    )
    assert error(answer) == (403, "forbidden")
    assert rows(hub, "SELECT count(*) FROM hub.agent_passkey") == [(0,)]
    assert rows(hub, "SELECT count(*) FROM hub.passkey") == [(1,)]
    # an agent hands in no gesture of the person, not even a real one
    gesture = assertion(scene.browser, scene.account.credential_id, proof_begin(person))
    handed = scene.client.post("/v1/passkeys/register/begin", json={"add": True, "assertion": gesture})
    assert error(handed) == (400, "ceremony_invalid")


def test_a_person_still_needs_the_touch(scene: Scene) -> None:
    """Only the agent's own ceremony takes a credential without presence and verification."""
    started = add_begin(scene.browser, scene.person, scene.account).json()
    made = scene.browser.authenticator.create(started["options"], flags=FLAG_AT)
    body = {"ceremony_id": started["ceremony_id"], "credential": made}
    assert scene.person.post("/v1/passkeys/register/finish", json=body).status_code == 400
    begun = scene.browser.login_begin()
    certificate, _key, _statement = scene.browser.certificate(
        b64url_decode(begun["hub_value"]) or b"", scene.account.credential_id, flags=0
    )
    answer = scene.hub.anon.post(
        "/v1/passkeys/login/finish", json={"ceremony_id": begun["ceremony_id"], "certificate": certificate}
    )
    assert answer.status_code == 400


# --- A7: a bundle for a passkey of the person -------------------------------------------------------------------------


def sealed_for(scene: Scene, account: Account | None = None) -> tuple[str, str]:
    """The address of the person's passkey slot and a bundle for it."""
    account = account or scene.account
    return f"/v1/me/bundles/{passkey_slot(account.credential_id)}", scene.browser.passkey_bundle(account)


def stored(scene: Scene) -> Account:
    """The person's slot, written by the person's own client."""
    path, bundle = sealed_for(scene)
    assert scene.person.put(path, json={"bundle_ct": bundle}).status_code == 200
    return scene.account


def stage(scene: Scene) -> list[str | None]:
    found = rows(scene.hub, "SELECT outcome FROM hub.bundle_stage ORDER BY created_at, outcome")
    return [outcome for (outcome,) in found]


def test_the_bundle_of_the_agent_waits_beside_the_stored_one(scene: Scene) -> None:
    """The attack: a bundle nobody can open locks the person out of the passkey. The stored one still opens it."""
    account = stored(scene)
    path, _good = sealed_for(scene)
    slot = passkey_slot(account.credential_id)
    broken = seal_bundle(secrets.token_bytes(32), account.user_id, slot, account.identity)
    assert scene.client.put(path, json={"bundle_ct": broken}).json() == {}
    assert scene.told() == [f"bundle_replace:{credential_reference(account.credential_id)}"]
    signed = scene.browser.login(account).response
    kek = kek_from_prf(scene.browser.authenticator.prf(account.credential_id), account.credential_id)
    opened = open_bundle(kek, account.user_id, slot, signed["bundle_ct"])
    assert opened.sig_public() == account.identity.sig_public()
    assert signed["staged_ct"] == broken
    # the way back: the person's client writes the stored bundle again
    assert scene.person.put(path, json={"bundle_ct": signed["bundle_ct"]}).status_code == 200
    assert stage(scene) == ["kept"]
    assert "staged_ct" not in scene.browser.login(account).response


def test_the_clients_proof_puts_the_bundle_in_force(scene: Scene) -> None:
    account = stored(scene)
    path, good = sealed_for(scene)
    assert scene.client.put(path, json={"bundle_ct": good}).status_code == 200
    signed = scene.browser.login(account)
    assert signed.response["staged_ct"] == good != signed.response["bundle_ct"]
    assert scene.browser.client(signed).put(path, json={"bundle_ct": good}).status_code == 200
    assert stage(scene) == ["proven"]
    after = scene.browser.login(account).response
    assert (after["bundle_ct"], "staged_ct" in after) == (good, False)


def test_a_stage_ends_with_its_agent(scene: Scene) -> None:
    account = stored(scene)
    path, good = sealed_for(scene)
    for _ in range(2):  # a second one takes the place of the first
        assert scene.client.put(path, json={"bundle_ct": good}).status_code == 200
    assert stage(scene) == ["replaced", None]
    assert scene.person.delete(f"/v1/me/agents/{scene.agent.agent_id}").status_code == 200
    assert stage(scene) == ["replaced", "revoked"]
    assert "staged_ct" not in scene.browser.login(account).response


def test_another_bundle_of_the_person_and_the_removal_end_a_stage(scene: Scene) -> None:
    stored(scene)
    path, _good = sealed_for(scene)
    assert scene.client.put(path, json={"bundle_ct": sealed_for(scene)[1]}).status_code == 200
    assert scene.person.put(path, json={"bundle_ct": sealed_for(scene)[1]}).status_code == 200
    assert stage(scene) == ["replaced"]


def test_no_agent_stages_for_a_passkey_of_another_person(scene: Scene) -> None:
    other = FakeBrowser(scene.hub, scene.browser.authenticator).register(seed_invite(scene.hub))
    path, bundle = sealed_for(scene, other)
    assert error(scene.client.put(path, json={"bundle_ct": bundle})) == (403, "forbidden")
    assert stage(scene) == []


# --- A6: a new recovery code ------------------------------------------------------------------------------------------


def test_the_agent_orders_a_new_code_and_the_old_one_stays(scene: Scene) -> None:
    hub, old = scene.hub, recovery_id(scene.account.recovery_code)
    begun = scene.client.post("/v1/me/recovery/begin", json={})
    assert begun.status_code == 200, begun.text
    assert scene.told() == [f"recovery_new:{begun.json()['ceremony_id']}"]
    assert hub.anon.post("/v1/recovery/begin", json={"recovery_id": old}).status_code == 200
    assert rows(hub, "SELECT recovery_id FROM hub.user_identity") == [(old,)]


def test_the_agent_never_makes_the_code_of_a_person_with_a_passkey(scene: Scene) -> None:
    """The attack: the thief seals the identity with a code only the thief knows, waits for the revocation and recovers
    the account with it."""
    hub, account = scene.hub, scene.account
    code = generate_recovery_code()
    bundle = seal_bundle(kek_from_recovery_code(code), account.user_id, RECOVERY_SLOT, account.identity)
    body = {"bundle_ct": bundle, "new_recovery_id": recovery_id(code)}
    refused = scene.client.put("/v1/me/bundles/recovery", json=body)
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden", "detail": {"reason": "human_only"}})
    assert hub.anon.post("/v1/recovery/begin", json={"recovery_id": recovery_id(code)}).status_code == 404
    assert rows(hub, "SELECT recovery_id FROM hub.user_identity") == [(recovery_id(account.recovery_code),)]


def test_the_ceremony_of_the_agent_takes_no_gesture(scene: Scene) -> None:
    """The attack: the agent's challenge is put before the person's authenticator, and the answer is used for a step of
    the person. No session of the person takes it."""
    person, started = scene.person, scene.client.post("/v1/me/recovery/begin", json={}).json()
    gesture = assertion(scene.browser, scene.account.credential_id, started)
    answer = person.post("/v1/passkeys/register/begin", json={"add": True, "assertion": gesture})
    assert error(answer) == (400, "ceremony_invalid")
