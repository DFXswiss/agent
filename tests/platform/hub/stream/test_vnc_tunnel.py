"""U-HUB-vnc (routes): `GET /v1/vnc/{request}` and `GET /v1/device/vnc/{request}` on a real uvicorn server with
`websockets` clients (ADR-106 section 3): the one who signed the request - the user, or the user's agent with its own
identity (section 3b) - and the addressed device are paired and their records relayed unchanged, and so is the user's
agent with full access on a screen the user opened (ADR-5429); another user, an agent without full access
that did not send the request, an agent paired to a session, another device, another kind, a follow-up, a closed or
unknown request are refused before anything is relayed; the audit rows carry no content."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from agent_hub.crypto.ids import uuid7
from agent_hub.vnc import relay, routes
from agent_hub.vnc.passes import PASS_SECONDS
from tests.platform.hub.agents.support import TestAgent, stored_agent
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.conftest import HubHarness, SigningKey, contracts_registry
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.support import LiveHub, signed_headers

PAIRED = '{"type":"paired"}'


@pytest.fixture
def desk(world: World) -> Desk:
    return Desk.build(world)


def _open(desk: Desk, user: Actor, *, slot: str | None = None) -> str:
    body = {"kind": "login", "id": uuid7()}
    envelope = desk.request(user, desk.scene.device, "vnc.open", body=body)
    sent = {"envelope": envelope} if slot is None else {"envelope": envelope, "slot": slot}
    response = user.browser.post("/v1/device-requests", json=sent)
    assert response.status_code == 200, response.text
    return str(envelope["header"]["id"])


def _connect(live: LiveHub, key: SigningKey, path: str) -> ClientConnection:
    opener = ws_connect(
        f"ws://127.0.0.1:{live.port}{path}",
        additional_headers=signed_headers(key, live.clock, path),
        open_timeout=10,
        max_size=2**20,
    )
    socket = opener.__enter__()
    live.opened.append(socket.close)
    return socket


def _sent_by(hub: HubHarness, request_id: str, agent: TestAgent) -> None:
    """The stored request as the hub keeps one its user's agent signed: the agent is the envelope's sender (ADR-082)."""
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.device_request SET envelope = jsonb_set(envelope::jsonb, '{header,user}', to_jsonb(%s::text))"
            "::text WHERE id = %s",
            (str(agent.agent_id), request_id),
        )


def _device_key(desk: Desk, device: Actor) -> SigningKey:
    key = desk.client(device).key
    assert key is not None
    return key


def _user_key(user: Actor) -> SigningKey:
    key = user.browser.key
    assert key is not None
    return key


def _audit(hub: HubHarness, request_id: str, area: str = "vnc") -> list[tuple[str, str, dict[str, Any]]]:
    with hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT action, actor_kind, detail FROM hub.audit WHERE target_id = %s AND action LIKE %s ORDER BY seq",
            (request_id, f"{area}.%"),
        ).fetchall()
    for action, _actor, detail in rows:
        contracts_registry().validate(f"audit/{action}.json", detail)
    return [(str(action), str(actor), dict(detail)) for action, actor, detail in rows]


def test_the_owner_and_the_device_are_paired_and_records_pass_unchanged(
    hub: HubHarness, live: LiveHub, desk: Desk
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    request_id = _open(desk, writer)
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    client_end = _connect(live, _user_key(writer), f"/v1/vnc/{request_id}")
    assert device_end.recv(timeout=10) == PAIRED
    assert client_end.recv(timeout=10) == PAIRED
    device_end.send(b"sealed-record-from-the-device")
    assert client_end.recv(timeout=10) == b"sealed-record-from-the-device"
    client_end.send(b"sealed-record-from-the-client")
    assert device_end.recv(timeout=10) == b"sealed-record-from-the-client"
    client_end.close()
    with pytest.raises(ConnectionClosed):
        device_end.recv(timeout=10)
    rows = _audit(hub, request_id)
    for _ in range(200):
        if len(rows) == 2:
            break
        rows = _audit(hub, request_id)
    assert [(action, actor) for action, actor, _ in rows] == [("vnc.connect", "user"), ("vnc.close", "user")]
    assert rows[1][2]["reason"] == "client_left"
    assert rows[1][2]["bytes"] == len(b"sealed-record-from-the-device") + len(b"sealed-record-from-the-client")
    text = json.dumps([detail for _, _, detail in rows])
    assert "sealed-record" not in text


def _proofs(hub: HubHarness, request_id: str) -> list[tuple[str, str, str, dict[str, Any]]]:
    """The audit rows of an agent's own acts on the screen of the request: actor, agent and detail, in order."""
    with hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT actor_kind, actor_id::text, agent_id::text, detail FROM hub.audit WHERE action = 'agent.proof'"
            " AND target_kind = 'agent_proof' AND target_id = %s ORDER BY seq",
            (request_id,),
        ).fetchall()
    for row in rows:
        contracts_registry().validate("audit/agent.proof.json", row[3])
    return [(str(row[0]), str(row[1]), str(row[2]), dict(row[3])) for row in rows]


def _proof(agent: TestAgent, act: str) -> dict[str, Any]:
    return {"proof": "agent_key", "agent": str(agent.agent_id), "act": act, "step": "acted"}


def _told(hub: HubHarness, user: Actor) -> list[str]:
    """What the person was told of acts of its agent, sorted (the clock of the tests stands still)."""
    with hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT ref FROM hub.notification WHERE recipient_id = %s AND kind = 'agent.account_change'"
            " AND ref LIKE 'agent_act:%%'",
            (user.id,),
        ).fetchall()
    return sorted(str(ref) for (ref,) in rows)


def _in_session(hub: HubHarness, agent: TestAgent, device: Actor) -> None:
    """The agent as the one a device paired for an ordinary session (`agent_hub.agents.orchestrator`)."""
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
            (uuid7(), device.id, bytes(64), agent.agent_id),
        )


def _refused(live: LiveHub, key: SigningKey, path: str) -> None:
    with pytest.raises(InvalidStatus) as refused:
        _connect(live, key, path)
    assert refused.value.response.status_code == 403


def test_only_the_owners_own_identity_and_the_addressed_device_join(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    writer, reader, device = desk.scene.writer, desk.scene.reader, desk.scene.device
    request_id = _open(desk, writer)
    _refused(live, _user_key(reader), f"/v1/vnc/{request_id}")  # another user
    _refused(live, _device_key(desk, desk.scene.other_device), f"/v1/device/vnc/{request_id}")  # another device
    _refused(live, _user_key(writer), "/v1/vnc/not-a-request")
    _refused(live, _user_key(writer), f"/v1/vnc/{uuid.UUID(int=7)}")
    login = desk.request(writer, device, "claude.login", body={"mode": "manual"})
    assert desk.send(writer, login).status_code == 200
    _refused(live, _user_key(writer), f"/v1/vnc/{login['header']['id']}")  # another kind
    follow = desk.request(writer, device, "vnc.open", follows=request_id, body={"kind": "login", "id": uuid7()})
    assert desk.send(writer, follow).status_code == 200
    _refused(live, _user_key(writer), f"/v1/vnc/{follow['header']['id']}")  # a follow-up
    sent_by_agent = _open(desk, writer)
    with hub.pool.connection() as connection:
        # the hub stores an agent's request under its user with the agent as the envelope's sender (ADR-082)
        connection.execute(
            "UPDATE hub.device_request SET envelope = jsonb_set(envelope::jsonb, '{header,user}', to_jsonb(%s::text))"
            "::text WHERE id = %s",
            (str(uuid7()), sent_by_agent),
        )
        connection.execute("UPDATE hub.device_request SET state = 'answered' WHERE id = %s", (request_id,))
    _refused(live, _user_key(writer), f"/v1/vnc/{sent_by_agent}")  # another one signed it
    _refused(live, _user_key(writer), f"/v1/vnc/{request_id}")  # closed
    _refused(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    assert _audit(hub, request_id) == []


def _pass(user: Actor, request_id: str) -> str:
    response = user.browser.post(f"/v1/vnc/{request_id}/passes", json={})
    assert response.status_code == 200, response.text
    contracts_registry().validate("api/vnc-pass.response.json", response.json())
    return str(response.json()["pass"])


def _own_identity(hub: HubHarness, agent: TestAgent, gen: int = 1) -> None:
    """The agent converted to its own identity (ADR-082)."""
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET own_identity = true, gen = %s, cert = %s, user_ct = %s, bundle_ct = NULL"
            " WHERE id = %s",
            (gen, bytes(64), bytes(64), agent.agent_id),
        )


def _paired(hub: HubHarness, user: Actor, gen: int = 1) -> SigningKey:
    """The key of the tool on the person's computer: an agent of the user with its own identity, of the generation
    `gen` (a user has one agent per generation, index `agent_user_gen`)."""
    agent = stored_agent(hub, uuid.UUID(user.id), state="active")
    _own_identity(hub, agent, gen)
    return agent.signing_key()


def _helper(live: LiveHub, key: SigningKey, request_id: str, token: str | None) -> ClientConnection:
    """The helper on the person's computer: signed with its pairing's key, with the person's pass."""
    path = f"/v1/vnc/{request_id}"
    presented = {} if token is None else {"Agent-Screen-Pass": token}
    opener = ws_connect(
        f"ws://127.0.0.1:{live.port}{path}",
        additional_headers={**signed_headers(key, live.clock, path), **presented},
        open_timeout=10,
        max_size=2**20,
    )
    socket = opener.__enter__()
    live.opened.append(socket.close)
    return socket


def _helper_refused(live: LiveHub, key: SigningKey, request_id: str, token: str | None) -> None:
    with pytest.raises(InvalidStatus) as refused:
        _helper(live, key, request_id, token)
    assert refused.value.response.status_code == 403


def test_the_persons_pass_joins_the_helper_with_the_device_once(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """ADR-106 section 3a: the web page's pass opens the client end of exactly this request, for one use, to a key of
    the same user; the key alone opens nothing, and a refused key of another user does not use the pass up."""
    writer, device = desk.scene.writer, desk.scene.device
    key, stranger = _paired(hub, writer), _paired(hub, desk.scene.reader)
    # two screens, so two slots: a second request of one slot would end the first
    request_id, other = _open(desk, writer, slot=uuid7()), _open(desk, writer, slot=uuid7())
    replaced, token = _pass(writer, request_id), _pass(writer, request_id)
    for wrong in (None, "", "not-a-pass", replaced):
        _helper_refused(live, key, request_id, wrong)
    _helper_refused(live, stranger, request_id, token)  # another user's key
    _helper_refused(live, key, other, token)  # the pass of another request
    _helper_refused(live, key, "not-a-request", token)
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    helper_end = _helper(live, key, request_id, token)
    assert device_end.recv(timeout=10) == PAIRED
    assert helper_end.recv(timeout=10) == PAIRED
    helper_end.send(b"sealed-record-from-the-helper")
    assert device_end.recv(timeout=10) == b"sealed-record-from-the-helper"
    _helper_refused(live, key, request_id, token)  # used up
    helper_end.close()
    with pytest.raises(ConnectionClosed):
        device_end.recv(timeout=10)
    assert [(action, actor) for action, actor, _ in _audit(hub, request_id)][:1] == [("vnc.connect", "user")]


def test_a_pass_ends_after_a_minute_and_with_its_request(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    writer = desk.scene.writer
    key = _paired(hub, writer)
    request_id = _open(desk, writer)
    late = _pass(writer, request_id)
    live.clock.advance(PASS_SECONDS)
    _helper_refused(live, key, request_id, late)
    token = _pass(writer, request_id)
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.device_request SET state = 'answered' WHERE id = %s", (request_id,))
    _helper_refused(live, key, request_id, token)


def test_only_the_person_and_its_agent_with_full_access_get_a_pass(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """E-39 and ADR-5429: no other user and no agent without full access - an agent whose certificate is not its
    person's, the agent of a session, a revoked one. The person's agent with full access takes it like the person."""
    writer, reader = desk.scene.writer, desk.scene.reader
    request_id = _open(desk, writer)
    assert reader.browser.post(f"/v1/vnc/{request_id}/passes", json={}).status_code == 404
    assert writer.browser.post("/v1/vnc/not-a-request/passes", json={}).status_code == 404
    longer = writer.browser.post(f"/v1/vnc/{request_id}/passes", json={"seconds": 600}, extensions={"contract": False})
    assert longer.status_code == 400
    path = f"/v1/vnc/{request_id}/passes"
    uncertified = _agent(hub, writer)  # an identity of its own, but no certificate of its person
    assert uncertified.client(hub).post(path, json={}).status_code == 403
    assert _agent(hub, reader).client(hub).post(path, json={}).status_code == 404  # another person's agent
    in_session = stored_agent(hub, uuid.UUID(writer.id), state="active")
    _in_session(hub, in_session, desk.scene.device)
    assert in_session.client(hub).post(path, json={}).status_code == 403
    revoked = stored_agent(hub, uuid.UUID(writer.id), state="revoked").client(hub).post(path, json={})
    assert (revoked.status_code, revoked.json()["error"]) == (401, "key_revoked")
    assert _proofs(hub, request_id) == []
    agent = stored_agent(hub, uuid.UUID(writer.id), state="active")  # connected by the person, paired to no session
    taken = agent.client(hub).post(path, json={})
    assert taken.status_code == 200, taken.text
    contracts_registry().validate("api/vnc-pass.response.json", taken.json())
    assert _proofs(hub, request_id) == [("user", writer.id, str(agent.agent_id), _proof(agent, "screen_pass"))]
    assert _told(hub, writer) == [f"agent_act:{agent.agent_id}:screen_pass:{request_id}"]
    login = desk.request(writer, desk.scene.device, "claude.login", body={"mode": "manual"})
    assert desk.send(writer, login).status_code == 200
    assert writer.browser.post(f"/v1/vnc/{login['header']['id']}/passes", json={}).status_code == 404


def test_only_a_key_acting_with_the_users_own_identity_holds_the_client_end(
    hub: HubHarness, live: LiveHub, desk: Desk
) -> None:
    """E-39, ADR-106 section 1: the agent tool that signs with the user's identity holds the client end like the
    person; once the agent has its own identity it is refused there before anything is relayed, and the person's
    session still pairs with the device."""
    writer, device = desk.scene.writer, desk.scene.device
    agent = stored_agent(hub, uuid.UUID(writer.id), state="active")  # holds the user's identity (sealed to it)
    first = _open(desk, writer)
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{first}")
    client_end = _connect(live, agent.signing_key(), f"/v1/vnc/{first}")
    assert device_end.recv(timeout=10) == PAIRED
    assert client_end.recv(timeout=10) == PAIRED

    _own_identity(hub, agent)
    second = _open(desk, writer)
    _refused(live, agent.signing_key(), f"/v1/vnc/{second}")
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{second}")
    client_end = _connect(live, _user_key(writer), f"/v1/vnc/{second}")
    assert device_end.recv(timeout=10) == PAIRED
    assert client_end.recv(timeout=10) == PAIRED


def _agent(hub: HubHarness, user: Actor, gen: int = 1) -> TestAgent:
    agent = stored_agent(hub, uuid.UUID(user.id), state="active")
    _own_identity(hub, agent, gen)
    return agent


def test_the_users_agent_holds_the_client_end_of_its_own_request_only(
    hub: HubHarness, live: LiveHub, desk: Desk
) -> None:
    """ADR-106 section 3b: no other agent, no other user and not the user's own key join a screen the agent asked for,
    and the agent joins it once, while its request is active."""
    writer, device = desk.scene.writer, desk.scene.device
    agent, second, stranger = _agent(hub, writer), _agent(hub, writer, 2), _agent(hub, desk.scene.reader)
    request_id, persons = _open(desk, writer, slot=uuid7()), _open(desk, writer, slot=uuid7())
    path = f"/v1/vnc/{request_id}"
    _sent_by(hub, request_id, agent)
    for key in (second.signing_key(), stranger.signing_key(), _user_key(writer)):
        _refused(live, key, path)
    _refused(live, agent.signing_key(), f"/v1/vnc/{persons}")  # the person's request needs the person's pass
    assert writer.browser.post(f"{path}/passes", json={}).status_code == 403  # no pass to the agent's request
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    client_end = _connect(live, agent.signing_key(), path)
    assert device_end.recv(timeout=10) == PAIRED
    assert client_end.recv(timeout=10) == PAIRED
    client_end.close()
    with pytest.raises(ConnectionClosed):
        device_end.recv(timeout=10)
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.device_request SET state = 'answered' WHERE id = %s", (request_id,))
    _refused(live, agent.signing_key(), path)  # replayed after its end


def test_an_agent_paired_to_a_session_gets_no_screen(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """The viewer opens on the person's computer, which a session has not (ADR-106 section 3b): the hub stores no
    `vnc.open` of it and closes the client end; its other requests and the person's agent are untouched."""
    device, own_agent = desk.scene.device, admin_agent(desk)
    agent, actor = own_agent.agent, own_agent.actor
    target = {"kind": "session", "id": uuid7()}

    def ask() -> Any:
        envelope = desk.request(actor, device, "vnc.open", body=target)
        return envelope["header"]["id"], desk.send(actor, envelope)

    own, answer = ask()
    assert answer.status_code == 200, answer.text
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{own}")
    client_end = _connect(live, agent.signing_key(), f"/v1/vnc/{own}")
    assert device_end.recv(timeout=10) == PAIRED
    assert client_end.recv(timeout=10) == PAIRED
    client_end.close()
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
            (uuid7(), device.id, bytes(64), agent.agent_id),
        )
    refused, answer = ask()
    assert (answer.status_code, answer.json()["error"]) == (403, "forbidden")
    assert answer.json()["detail"] == {"reason": "human_only"}
    with hub.pool.connection() as connection:
        found = connection.execute("SELECT id FROM hub.device_request WHERE id = %s", (refused,)).fetchall()
    assert found == []
    _refused(live, agent.signing_key(), f"/v1/vnc/{own}")
    other = desk.request(actor, device, "claude.login", body={"mode": "manual"})
    assert desk.send(actor, other).status_code == 200


def test_revoking_the_agent_ends_the_screen_it_has_open(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """ADR-106 section 3b: the hub closes both ends as soon as the agent is revoked, not only at the request's expiry,
    and the agent opens no other screen; the person's own screen goes on."""
    own_agent, device = admin_agent(desk), desk.scene.device
    agent, actor, admin = own_agent.agent, own_agent.actor, desk.scene.admin
    envelope = desk.request(actor, device, "vnc.open", body={"kind": "session", "id": uuid7()})
    assert desk.send(actor, envelope).status_code == 200
    held, persons = envelope["header"]["id"], _open(desk, admin, slot=uuid7())
    ends = {
        request_id: (
            _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}"),
            _connect(live, key, f"/v1/vnc/{request_id}"),
        )
        for request_id, key in ((held, agent.signing_key()), (persons, _user_key(admin)))
    }
    for pair in ends.values():
        assert [end.recv(timeout=10) for end in pair] == [PAIRED, PAIRED]
    assert admin.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code in (200, 204)
    for end in ends[held]:
        with pytest.raises(ConnectionClosed) as closed:
            end.recv(timeout=10)
        assert closed.value.rcvd is not None
        assert closed.value.rcvd.code == 1008
    with pytest.raises(InvalidStatus):
        _connect(live, agent.signing_key(), f"/v1/vnc/{held}")
    ends[persons][1].send(b"the person goes on")
    assert ends[persons][0].recv(timeout=10) == b"the person goes on"
    rows = _audit(hub, held)
    for _ in range(200):
        if len(rows) == 2:
            break
        rows = _audit(hub, held)
    assert rows[-1][2]["reason"] == "key_ended"


@pytest.mark.parametrize("last", ["client", "device"])
def test_after_a_gap_a_key_revoked_on_its_way_is_not_paired(
    hub: HubHarness, live: LiveHub, desk: Desk, monkeypatch: pytest.MonkeyPatch, last: str
) -> None:
    """The agent is revoked right after the signature gate admitted its end, and the word of it is lost in a gap of the
    live bus. A client end that comes last is looked up again before the pairing, and the hub closes both ends. A device
    end that comes last is refused at its upgrade, because no device is served for a request a revoked agent signed
    (`store.serves`, ADR-4880), so the agent's end is told of no pairing. A key that is still valid is paired."""
    writer, device = desk.scene.writer, desk.scene.device
    agent, load = _agent(hub, writer), routes.client_row
    monkeypatch.setattr(relay.TUNNELS, "gap_at", None)  # the gap of this test ends with it

    def revoked_meanwhile(*args: Any, **kwargs: Any) -> Any:
        with hub.pool.connection() as connection:
            connection.execute(
                "UPDATE hub.agent SET state = 'revoked', revoked_at = %s, user_ct = NULL WHERE id = %s",
                (hub.clock(), agent.agent_id),
            )
        relay.TUNNELS.gap()
        return load(*args, **kwargs)

    def joined(key: SigningKey, request_id: str) -> list[ClientConnection]:
        ends = {"client": (key, f"/v1/vnc/{request_id}")}
        ends["device"] = (_device_key(desk, device), f"/v1/device/vnc/{request_id}")
        return [_connect(live, *ends[side]) for side in sorted(ends, key=lambda side: side == last)]

    refused, persons = _open(desk, writer, slot=uuid7()), _open(desk, writer, slot=uuid7())
    _sent_by(hub, refused, agent)
    with monkeypatch.context() as patch:
        patch.setattr(routes, "client_row", revoked_meanwhile)
        if last == "client":
            ends = joined(agent.signing_key(), refused)
        else:
            ends = []
            alone = _connect(live, agent.signing_key(), f"/v1/vnc/{refused}")
            _refused(live, _device_key(desk, device), f"/v1/device/vnc/{refused}")
            with pytest.raises(TimeoutError):
                alone.recv(timeout=2)
            alone.close()
    for end in ends:
        with pytest.raises(ConnectionClosed) as closed:
            end.recv(timeout=10)
        assert closed.value.rcvd is not None
        assert closed.value.rcvd.code == 1008
    assert _audit(hub, refused) == []
    assert relay.TUNNELS.missed()
    assert [end.recv(timeout=10) for end in joined(_user_key(writer), persons)] == [PAIRED, PAIRED]


# --- the person's agent with full access on the screen its person opened (ADR-5429) -----------------------------------


def _asked(desk: Desk, actor: Actor, root: str) -> Any:
    """The follow-up of the person's `vnc.open` that asks its device for the key of the offered screen."""
    return desk.send(actor, desk.request(actor, desk.scene.device, "vnc.open", follows=root, body={"join": True}))


def test_the_agent_with_full_access_joins_the_screen_its_person_opened(
    hub: HubHarness, live: LiveHub, desk: Desk
) -> None:
    """From the key to the records: the agent asks the device for the key of the screen its person opened, joins the
    client end as itself and is paired with the device. Both acts are the agent's own in the audit, for its person,
    and the person is told of each."""
    own_agent, admin, device = admin_agent(desk), desk.scene.admin, desk.scene.device
    agent, actor = own_agent.agent, own_agent.actor
    request_id = _open(desk, admin, slot=uuid7())
    asked = _asked(desk, actor, request_id)
    assert asked.status_code == 200, asked.text
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    client_end = _connect(live, agent.signing_key(), f"/v1/vnc/{request_id}")
    assert device_end.recv(timeout=10) == PAIRED
    assert client_end.recv(timeout=10) == PAIRED
    device_end.send(b"sealed-record-from-the-device")
    assert client_end.recv(timeout=10) == b"sealed-record-from-the-device"
    client_end.send(b"sealed-record-from-the-agent")
    assert device_end.recv(timeout=10) == b"sealed-record-from-the-agent"
    who = ("user", admin.id, str(agent.agent_id))
    assert _proofs(hub, request_id) == [(*who, _proof(agent, "screen_key")), (*who, _proof(agent, "screen_join"))]
    assert _told(hub, admin) == [
        f"agent_act:{agent.agent_id}:screen_join:{request_id}",
        f"agent_act:{agent.agent_id}:screen_key:{request_id}",
    ]
    assert "sealed-record" not in json.dumps(_proofs(hub, request_id))
    # the person ends it with the agent: both ends close, and the agent joins no screen again
    assert admin.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code in (200, 204)
    for end in (device_end, client_end):
        with pytest.raises(ConnectionClosed):
            end.recv(timeout=10)
    with pytest.raises(InvalidStatus):
        _connect(live, agent.signing_key(), f"/v1/vnc/{request_id}")
    refused = _asked(desk, actor, request_id)
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert len(_proofs(hub, request_id)) == 2


def test_the_agent_with_full_access_takes_the_pass_and_its_helper_joins(
    hub: HubHarness, live: LiveHub, desk: Desk
) -> None:
    """The pass of the web's button, taken by the person's agent: the helper's key of the same person presents it once
    and is paired with the device."""
    own_agent, admin, device = admin_agent(desk), desk.scene.admin, desk.scene.device
    agent, actor = own_agent.agent, own_agent.actor
    request_id = _open(desk, admin, slot=uuid7())
    taken = actor.browser.post(f"/v1/vnc/{request_id}/passes", json={})
    assert taken.status_code == 200, taken.text
    token = str(taken.json()["pass"])
    helper = _paired(hub, admin, 2)  # the admin's agent with full access holds generation 1
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    helper_end = _helper(live, helper, request_id, token)
    assert device_end.recv(timeout=10) == PAIRED
    assert helper_end.recv(timeout=10) == PAIRED
    _helper_refused(live, helper, request_id, token)  # used up
    assert _proofs(hub, request_id) == [("user", admin.id, str(agent.agent_id), _proof(agent, "screen_pass"))]
    assert _told(hub, admin) == [f"agent_act:{agent.agent_id}:screen_pass:{request_id}"]
    assert token not in json.dumps(_proofs(hub, request_id))


def test_nobody_but_the_persons_agent_with_full_access_joins_the_persons_screen(
    hub: HubHarness, live: LiveHub, desk: Desk
) -> None:
    """Another person's agent with full access, an agent of the person without a certificate of the person and the
    agent of a session neither join the screen nor get its key, and none of them leaves a row or a notice; the agent
    with full access loses both the moment it is paired to a session."""
    own_agent, admin, writer = admin_agent(desk), desk.scene.admin, desk.scene.writer
    agent, actor, device = own_agent.agent, own_agent.actor, desk.scene.device
    writers, admins = _open(desk, writer, slot=uuid7()), _open(desk, admin, slot=uuid7())
    # the screen of another person
    _refused(live, agent.signing_key(), f"/v1/vnc/{writers}")
    assert actor.browser.post(f"/v1/vnc/{writers}/passes", json={}).status_code == 404
    assert _asked(desk, actor, writers).status_code >= 400  # no follow-up of another user's request
    # an agent of the person whose certificate is not the person's
    _refused(live, _agent(hub, admin, 2).signing_key(), f"/v1/vnc/{admins}")  # generation 1 is the agent's above
    # a request that ended is not joined again
    ended = _open(desk, admin, slot=uuid7())
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.device_request SET state = 'answered' WHERE id = %s", (ended,))
    _refused(live, agent.signing_key(), f"/v1/vnc/{ended}")
    # the same agent as the agent of an ordinary session
    _in_session(hub, agent, device)
    _refused(live, agent.signing_key(), f"/v1/vnc/{admins}")
    assert actor.browser.post(f"/v1/vnc/{admins}/passes", json={}).status_code == 403
    refused = _asked(desk, actor, admins)
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    for request_id in (writers, admins, ended):
        assert _proofs(hub, request_id) == []
        assert _audit(hub, request_id) == []
    assert _told(hub, admin) == []
    assert _told(hub, writer) == []


# --- a browser operated through the same tunnel (ADR-5285) ------------------------------------------------------------


def _ended(hub: HubHarness, request_id: str, area: str) -> list[tuple[str, str, dict[str, Any]]]:
    """The audit rows once the tunnel's end is among them."""
    for _ in range(200):
        rows = _audit(hub, request_id, area)
        if len(rows) == 2:
            break
    return rows


def test_a_browser_is_operated_through_the_same_tunnel_with_its_own_audit(
    hub: HubHarness, live: LiveHub, desk: Desk
) -> None:
    """ADR-5285: the steps of `browser.operate` pass unread; the audit names the tunnel, never a step; no pass exists
    for it, since no helper joins it, and nobody else's key does."""
    writer, device = desk.scene.writer, desk.scene.device
    envelope = desk.request(writer, device, "browser.operate", body={"session": uuid7()})
    sent = desk.send(writer, envelope)
    assert sent.status_code == 200, sent.text
    request_id = envelope["header"]["id"]
    _refused(live, _user_key(desk.scene.reader), f"/v1/vnc/{request_id}")
    _refused(live, _device_key(desk, desk.scene.other_device), f"/v1/device/vnc/{request_id}")
    assert writer.browser.post(f"/v1/vnc/{request_id}/passes", json={}).status_code == 404
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    client_end = _connect(live, _user_key(writer), f"/v1/vnc/{request_id}")
    assert [end.recv(timeout=10) for end in (device_end, client_end)] == [PAIRED, PAIRED]
    client_end.send(b"sealed-step")
    assert device_end.recv(timeout=10) == b"sealed-step"
    device_end.send(b"sealed-page")
    assert client_end.recv(timeout=10) == b"sealed-page"
    client_end.close()
    with pytest.raises(ConnectionClosed):
        device_end.recv(timeout=10)
    rows = _ended(hub, request_id, "browser_operate")
    assert [(action, actor) for action, actor, _ in rows] == [
        ("browser_operate.connect", "user"),
        ("browser_operate.close", "user"),
    ]
    assert (rows[1][2]["reason"], rows[1][2]["bytes"]) == ("client_left", len(b"sealed-step") + len(b"sealed-page"))
    assert "sealed-" not in json.dumps([detail for _, _, detail in rows])
    assert _audit(hub, request_id) == []


def test_an_agent_paired_to_a_session_operates_a_browser(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """ADR-5285: nothing opens on a computer, so unlike `vnc.open` an agent in a session holds the client end of its own
    `browser.operate`, and of no other one."""
    device, own_agent = desk.scene.device, admin_agent(desk)
    agent, actor = own_agent.agent, own_agent.actor
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
            (uuid7(), device.id, bytes(64), agent.agent_id),
        )
    envelope = desk.request(actor, device, "browser.operate", body={"session": uuid7()})
    sent = desk.send(actor, envelope)
    assert sent.status_code == 200, sent.text
    request_id = envelope["header"]["id"]
    device_end = _connect(live, _device_key(desk, device), f"/v1/device/vnc/{request_id}")
    client_end = _connect(live, agent.signing_key(), f"/v1/vnc/{request_id}")
    assert [end.recv(timeout=10) for end in (device_end, client_end)] == [PAIRED, PAIRED]
    persons = desk.request(desk.scene.admin, device, "browser.operate", body={"session": uuid7()})
    assert desk.send(desk.scene.admin, persons).status_code == 200
    _refused(live, agent.signing_key(), f"/v1/vnc/{persons['header']['id']}")
