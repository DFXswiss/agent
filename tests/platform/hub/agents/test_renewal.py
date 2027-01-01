"""U-HUB-agents (renewal of full access, 04-crypto.md section 4.20, ADR-4880): `PUT /v1/me/agents/{id}/renewal` stores
what the person's identity and a browser signed in with the person's passkey signed for its active agent, and
`GET /v1/me/agents` hands it out. The hub refuses one that is over, of another identity, without such a browser, for
another agent or altered; it stores none for a revoked or foreign agent, and a
revocation clears the stored one. The route answers within 100 ms (rule E-87)."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.keys import Identity, p256_public_raw
from agent_hub.crypto.sessionproof import Passkeys, certify_session
from tests.platform.hub.agents.own import OwnAgent, own_agent, user_uuid
from tests.platform.hub.agents.support import agent_row, rows, stored_agent
from tests.platform.hub.conftest import HubHarness, uuid7
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import BOUND, HubTime, _at_hub
from tests.platform.hub.seeding import storing


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def own(world: World) -> OwnAgent:
    return own_agent(world.hub, world.user(), [])


@dataclass(frozen=True)
class Client:
    """A browser of the person: its session key, the certificate of its sign-in and the passkey it signed in with."""

    session: ec.EllipticCurvePrivateKey
    certificate: dict[str, str]
    credential_id: bytes


def signed_in(hub: HubHarness, user: str | None, *, before: timedelta = timedelta()) -> Client:
    """A browser whose session ends twelve hours from now less `before`; its passkey is one of `user` at the hub, or
    unknown there for None."""
    passkey, session = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    credential, now, public = secrets.token_bytes(16), hub.clock(), hub.config.public
    if user is not None:
        with storing(hub.pool) as connection:
            connection.execute(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (credential, user, p256_public_raw(passkey), now, now),
            )
    end = now + timedelta(hours=12) - before
    certificate = certify_session(passkey, credential, session, end, origin=public.origin, rp_id=public.rp_id)
    return Client(session, certificate, credential)


@pytest.fixture
def client(own: OwnAgent, world: World) -> Client:
    return signed_in(world.hub, own.user.id)


def signed(
    own: OwnAgent, client: Client, at: datetime, *, by: Identity | None = None, **changed: Any
) -> dict[str, object]:
    """The renewal the person's `client` signs at `at` (`by` another identity, `changed` another signed field)."""
    fields: dict[str, Any] = {
        "agent_id": str(own.agent.agent_id),
        "agent_sig": own.agent.identity.sig_public(),
        "gen": 1,
        "issued_at": at,
        "user_id": own.user.id,
    }
    signer = (by or own.user.identity).sig
    return agent_format.sign_fresh(signer, client.session, client.certificate, **{**fields, **changed})


def _point(hub: HubHarness, client: Client) -> bytes:
    found = rows(hub, "SELECT public_key FROM hub.passkey WHERE credential_id = %s", client.credential_id)
    return bytes(found[0][0])


def url(own: OwnAgent) -> str:
    return f"/v1/me/agents/{own.agent.agent_id}/renewal"


def listed(own: OwnAgent) -> dict[str, object] | None:
    (entry,) = own.user.browser.get("/v1/me/agents").json()["agents"]
    renewal: dict[str, object] | None = entry["renewal"]
    return renewal


def test_a_renewal_of_the_persons_identity_is_stored_and_listed(world: World, own: OwnAgent, client: Client) -> None:
    hub = world.hub
    assert listed(own) is None
    first = signed(own, client, hub.clock())
    response = own.user.browser.put(url(own), json=first)
    assert (response.status_code, response.json()) == (200, {})
    assert listed(own) == first
    hub.clock.advance(4 * 3600)
    later = signed(own, client, hub.clock())
    assert own.user.browser.put(url(own), json=later).status_code == 200
    # the older one of a slower client changes nothing
    assert own.user.browser.put(url(own), json=first).json() == {}
    assert listed(own) == later
    # what the hub hands out convinces a verifier that pinned the person's identity and passkey
    pinned = {client.certificate["credential_id"]: _point(hub, client)}
    until = agent_format.require_fresh(
        own.user.identity.sig_public(),
        listed(own),
        agent_id=str(own.agent.agent_id),
        agent_sig=own.agent.identity.sig_public(),
        gen=1,
        now=hub.clock(),
        passkeys=Passkeys(pinned, hub.config.public.origin, hub.config.public.rp_id),
        user_id=own.user.id,
    )
    assert format_time(until) == later["fresh_until"]


def test_the_hub_refuses_a_renewal_that_is_over_foreign_or_altered(world: World, own: OwnAgent, client: Client) -> None:
    hub = world.hub
    now = hub.clock()
    day = timedelta(seconds=agent_format.FRESH_SECONDS)
    good = signed(own, client, now)
    longer = {**good, "fresh_until": format_time(now + day + timedelta(hours=1))}
    refused: list[tuple[dict[str, object], int, str]] = [
        (signed(own, client, now - day), 400, "access_not_fresh"),
        (signed(own, client, now + timedelta(minutes=10)), 400, "access_not_fresh"),
        (signed(own, client, now, by=Identity.generate()), 401, "signature_invalid"),
        # an agent holds no key of its person: it cannot renew itself
        (signed(own, client, now, by=own.agent.identity), 401, "signature_invalid"),
        (signed(own, client, now, agent_id=str(uuid7(now))), 401, "signature_invalid"),
        (signed(own, client, now, agent_sig=Identity.generate().sig_public()), 401, "signature_invalid"),
        (signed(own, client, now, gen=2), 401, "signature_invalid"),
        (signed(own, client, now, user_id=str(uuid7(now))), 401, "signature_invalid"),
        (longer, 401, "signature_invalid"),
        ({**good, "sig": b64u_encode(bytes(64))}, 401, "signature_invalid"),
    ]
    for body, status, code in refused:
        response = own.user.browser.put(url(own), json=body)
        assert (response.status_code, response.json()["error"]) == (status, code), body
    assert listed(own) is None


def test_the_identity_alone_makes_no_renewal(world: World, own: OwnAgent, client: Client) -> None:
    """An agent can hold a copy of its person's identity (paired before ADR-082, or of an account without a passkey).
    It signs no renewal with it, neither for another agent nor for itself: it has no session key a passkey of the
    person certified."""
    hub, now = world.hub, world.hub.clock()
    good = signed(own, client, now)
    unknown = signed(own, signed_in(hub, None), now)
    another_person = signed(own, signed_in(hub, world.user().id), now)
    borrowed = signed(own, Client(ec.generate_private_key(ec.SECP256R1()), client.certificate, b""), now)
    earlier = {**good, "client": signed(own, client, now - timedelta(minutes=1))["client"]}
    for body in (unknown, another_person, borrowed, earlier):
        response = own.user.browser.put(url(own), json=body)
        assert (response.status_code, response.json()) == (401, {"error": "signature_invalid"})
    bare = {key: value for key, value in good.items() if key != "client"}
    assert own.user.browser.put(url(own), json=bare, extensions={"contract": False}).status_code == 400
    assert listed(own) is None


def test_a_removed_passkey_and_an_old_sign_in_renew_nothing(world: World, own: OwnAgent, client: Client) -> None:
    """A browser the hub keeps ignorant of a revocation goes on renewing for seven days after its session at most."""
    hub, now = world.hub, world.hub.clock()
    limit = timedelta(hours=12, seconds=agent_format.FRESH_SIGN_IN_SECONDS)
    old = signed(own, signed_in(hub, own.user.id, before=limit + timedelta(seconds=2)), now)
    response = own.user.browser.put(url(own), json=old)
    assert (response.status_code, response.json()) == (400, {"error": "access_not_fresh"})
    with storing(hub.pool) as connection:
        connection.execute(
            "UPDATE hub.passkey SET removed_at = %s WHERE credential_id = %s", (now, client.credential_id)
        )
    response = own.user.browser.put(url(own), json=signed(own, client, now))
    assert (response.status_code, response.json()) == (401, {"error": "signature_invalid"})
    last = signed(own, signed_in(hub, own.user.id, before=limit - timedelta(minutes=1)), now)
    assert own.user.browser.put(url(own), json=last).status_code == 200


def test_no_renewal_for_an_agent_that_is_not_the_persons_active_own_one(
    world: World, own: OwnAgent, client: Client
) -> None:
    hub = world.hub
    body = signed(own, client, hub.clock())
    assert world.user().browser.put(url(own), json=body).status_code == 404
    older = stored_agent(hub, user_uuid(own.user))  # holds the person's identity: paired before ADR-082
    for target in (older.agent_id, uuid7(hub.clock()), "nope"):
        response = own.user.browser.put(f"/v1/me/agents/{target}/renewal", json=body)
        assert (response.status_code, response.json()) == (404, {"error": "not_found"}), target


def test_a_revocation_clears_the_renewal_and_an_old_one_cannot_come_back(
    world: World, own: OwnAgent, client: Client
) -> None:
    hub = world.hub
    body = signed(own, client, hub.clock())
    assert own.user.browser.put(url(own), json=body).status_code == 200
    assert own.user.browser.delete(f"/v1/me/agents/{own.agent.agent_id}").status_code == 200
    row = agent_row(hub, own.agent.agent_id)
    assert row is not None
    cleared = [row[name] for name in ("state", "fresh_issued_at", "fresh_until", "fresh_sig", "fresh_client")]
    assert cleared == ["revoked", None, None, None, None]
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
def test_a_renewal_answers_within_100_ms(
    world: World, own: OwnAgent, client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = world.hub
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)

    def renew() -> None:
        hub.clock.advance(1)  # a later end every time, so every call writes
        response = own.user.browser.put(url(own), json=signed(own, client, hub.clock()))
        assert response.status_code == 200, response.text

    figures, clients = _at_hub(hub_time, renew)
    print(f"PUT /v1/me/agents/{{id}}/renewal: {max(figures) * 1000:.1f} ms; client {max(clients) * 1000:.1f} ms")
    assert max(figures) < BOUND, figures
