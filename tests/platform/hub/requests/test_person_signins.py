"""U-HUB-requests (ADR-4749 section 4, D15; ADR-4880): the device requests `mailbox.signin` and `telegram.signin`, the
sign-ins of an account of the person's own in phases.

The hub stores a request of these kinds, root or follow-up, only for the person's own sign-in or the person's agent
that is active and has full access when the request is stored (`agent_hub.agents.fullaccess.require_active_full`,
asked inside the transaction). Attacks: an agent whose certificate names the limits of a session, a caller without a
decision, another person's agent, a revoked agent - also one revoked between its admission and the act -, a replayed
request, an altered one, and a follow-up to a request of another kind. Every stored request of an agent is attributed
to the agent and its person in the audit log, and the person is told."""

from __future__ import annotations

import copy
import uuid
from typing import Any

import pytest

from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.requests import store
from tests.platform.hub.agents.own import OwnAgent
from tests.platform.hub.agents.support import revoke_after_gate
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.support import Desk

KINDS = ("mailbox.signin", "telegram.signin")
BOTH = pytest.mark.parametrize("kind", KINDS)
FORBIDDEN = (403, {"error": "forbidden"})
REVOKED = (401, {"error": "key_revoked"})


def stored(desk: Desk, kind: str) -> list[tuple[Any, ...]]:
    return desk.world.rows(
        "SELECT id, user_id, state, envelope::jsonb #>> '{header,follows}' FROM hub.device_request WHERE kind = %s"
        " ORDER BY created_at, id",
        kind,
    )


def pending(desk: Desk, kind: str) -> list[tuple[Any, ...]]:
    """The audit rows of the stored requests of `kind`: the person, the agent that acted and the request."""
    return desk.world.rows(
        "SELECT actor_kind, actor_id, agent_id, target_id FROM hub.audit WHERE action = 'device_request.pending'"
        " AND detail ->> 'kind' = %s ORDER BY seq",
        kind,
    )


def told(desk: Desk, user: str) -> list[tuple[Any, ...]]:
    query = "SELECT kind, ref FROM hub.notification WHERE recipient_id = %s ORDER BY created_at, id"
    return desk.world.rows(query, user)


def answer(response: Any) -> tuple[int, Any]:
    return response.status_code, response.json()


@BOTH
def test_the_persons_own_sign_in_stores_the_root_and_its_follow_up(desk: Desk, kind: str) -> None:
    admin, device = desk.scene.admin, desk.scene.device
    root = desk.request(admin, device, kind)
    assert answer(desk.send(admin, root)) == (200, {"request_id": root["header"]["id"], "state": "pending"})
    follow = desk.request(admin, device, kind, follows=root["header"]["id"])
    assert desk.send(admin, follow).status_code == 200
    assert [(str(user), state, follows) for _id, user, state, follows in stored(desk, kind)] == [
        (admin.id, "pending", ""),
        (admin.id, "pending", root["header"]["id"]),
    ]
    assert [(actor, str(person), agent) for actor, person, agent, _target in pending(desk, kind)] == [
        ("user", admin.id, None),
        ("user", admin.id, None),
    ]
    assert told(desk, admin.id) == []  # the person acted: nobody else is told


@BOTH
def test_the_persons_agent_with_full_access_is_attributed_and_the_person_is_told(desk: Desk, kind: str) -> None:
    admin, device = desk.scene.admin, desk.scene.device
    own = admin_agent(desk)
    agent = own.actor
    before = told(desk, admin.id)
    root = desk.request(agent, device, kind)
    assert answer(desk.send(agent, root)) == (200, {"request_id": root["header"]["id"], "state": "pending"})
    follow = desk.request(agent, device, kind, follows=root["header"]["id"])
    assert desk.send(agent, follow).status_code == 200
    assert [(str(user), follows) for _id, user, _state, follows in stored(desk, kind)] == [
        (admin.id, ""),
        (admin.id, root["header"]["id"]),
    ]
    assert pending(desk, kind) == [
        ("user", uuid.UUID(admin.id), own.agent.agent_id, root["header"]["id"]),
        ("user", uuid.UUID(admin.id), own.agent.agent_id, follow["header"]["id"]),
    ]
    notice = ("agent.account_change", f"device_request:{own.agent.agent_id}:{device.id}")
    assert told(desk, admin.id)[len(before) :] == [notice, notice]


def _limited_to_a_session(desk: Desk, own: OwnAgent) -> None:
    """The agent's certificate names the limits of a session, signed by its person (`agent_hub.crypto.agent`)."""
    admin = desk.scene.admin
    cert = agent_format.sign_cert(
        admin.identity.sig,
        str(own.agent.agent_id),
        own.agent.identity.public(),
        admin.id,
        1,
        version=agent_format.CERT_VERSION_ACCESS,
        access=agent_format.ACCESS_SESSION,
    )
    with desk.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.agent SET cert = %s WHERE id = %s", (b64u_decode(cert), own.agent.agent_id))


@BOTH
def test_an_agent_with_the_limits_of_a_session_stores_nothing(desk: Desk, kind: str) -> None:
    """Red before the check: the request was stored for every agent of the person, as a `github.connect` is."""
    admin, device = desk.scene.admin, desk.scene.device
    own = admin_agent(desk)
    root = desk.request(admin, device, kind)
    assert desk.send(admin, root).status_code == 200
    _limited_to_a_session(desk, own)
    before = told(desk, admin.id)
    assert answer(desk.send(own.actor, desk.request(own.actor, device, kind))) == FORBIDDEN
    follow = desk.request(own.actor, device, kind, follows=root["header"]["id"])
    assert answer(desk.send(own.actor, follow)) == FORBIDDEN
    assert len(stored(desk, kind)) == 1
    assert len(pending(desk, kind)) == 1
    assert told(desk, admin.id) == before
    assert desk.state(root["header"]["id"]) == "pending"  # the person's own request was not ended by the attempt


@BOTH
def test_a_caller_that_brings_no_decision_stores_nothing(desk: Desk, kind: str) -> None:
    """The store refuses the kinds without the caller's decision (`admit`), so no other route stores one by mistake;
    a kind outside `PERSON_SIGNINS` needs none."""
    admin, device = desk.scene.admin, desk.scene.device
    user, now = uuid.UUID(admin.id), desk.hub.clock()
    with pytest.raises(HubError) as refused, transaction(desk.hub.pool) as connection:
        store.create_request(connection, user, desk.request(admin, device, kind), now)
    assert (refused.value.status, refused.value.code) == (403, "forbidden")
    asked: list[str] = []

    def never(_connection: Any) -> None:
        asked.append(kind)
        raise HubError("forbidden")

    with pytest.raises(HubError), transaction(desk.hub.pool) as connection:
        store.create_request(connection, user, desk.request(admin, device, kind), now, admit=never)
    assert (asked, stored(desk, kind)) == ([kind], [])
    with transaction(desk.hub.pool) as connection:
        created = store.create_request(connection, user, desk.request(admin, device, "github.connect"), now)
    assert created.replayed is False
    assert {kind} < store.PERSON_SIGNINS <= store.REQUEST_KINDS


@BOTH
def test_another_persons_agent_gains_nothing(desk: Desk, kind: str) -> None:
    """The admin's agent names the writer's request as the one it follows, and the writer as the envelope's user."""
    admin, writer, device = desk.scene.admin, desk.scene.writer, desk.scene.device
    own = admin_agent(desk)
    root = desk.request(writer, device, kind)
    assert desk.send(writer, root).status_code == 200
    follow = desk.request(own.actor, device, kind, follows=root["header"]["id"])
    assert answer(desk.send(own.actor, follow)) == (400, {"error": "params_invalid"})
    forged = desk.request(writer, device, kind, follows=root["header"]["id"], signer=own.actor)
    assert answer(desk.send(own.actor, forged)) == FORBIDDEN
    assert answer(desk.send(own.actor, root)) == FORBIDDEN  # the writer's own envelope, sent by the admin's agent
    assert [str(user) for _id, user, _state, _follows in stored(desk, kind)] == [writer.id]
    assert told(desk, writer.id) == []


@BOTH
def test_a_revoked_agent_stores_nothing(desk: Desk, kind: str) -> None:
    admin, device = desk.scene.admin, desk.scene.device
    own = admin_agent(desk)
    root = desk.request(own.actor, device, kind)
    assert desk.send(own.actor, root).status_code == 200
    assert admin.browser.delete(f"/v1/me/agents/{own.agent.agent_id}").status_code == 200
    assert desk.state(root["header"]["id"]) == "failed"  # the revocation ends what its agent signed (ADR-4880)
    assert answer(desk.send(own.actor, desk.request(own.actor, device, kind))) == REVOKED
    follow = desk.request(own.actor, device, kind, follows=root["header"]["id"])
    assert answer(desk.send(own.actor, follow)) == REVOKED
    assert answer(desk.send(own.actor, root)) == REVOKED  # the repeat of the stored request as well
    assert len(stored(desk, kind)) == 1


@BOTH
def test_an_agent_revoked_between_its_admission_and_the_act_stores_nothing(
    desk: Desk, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate verified the request while the agent was active; the check inside the transaction reads the row again.
    Red before the check: the request was stored."""
    admin, device = desk.scene.admin, desk.scene.device
    own = admin_agent(desk)
    root = desk.request(own.actor, device, kind)
    assert desk.send(own.actor, root).status_code == 200
    before = (stored(desk, kind), pending(desk, kind), told(desk, admin.id))
    revoked = revoke_after_gate(monkeypatch)
    assert answer(desk.send(own.actor, desk.request(own.actor, device, kind))) == REVOKED
    assert revoked == [own.agent.agent_id]
    follow = desk.request(own.actor, device, kind, follows=root["header"]["id"])
    assert answer(desk.send(own.actor, follow)) == REVOKED
    assert answer(desk.send(own.actor, root)) == REVOKED  # a replay asks the same check and starts nothing
    assert (stored(desk, kind), pending(desk, kind), told(desk, admin.id)) == before


@BOTH
def test_a_replayed_request_starts_nothing_and_an_altered_one_fails(desk: Desk, kind: str) -> None:
    admin, device = desk.scene.admin, desk.scene.device
    own = admin_agent(desk)
    agent = own.actor
    root = desk.request(agent, device, kind)
    request_id = root["header"]["id"]
    assert desk.send(agent, root).status_code == 200
    counted = (len(stored(desk, kind)), len(pending(desk, kind)), len(told(desk, admin.id)))
    replay = {"request_id": request_id, "state": "pending", "replayed": True}
    assert answer(desk.send(agent, copy.deepcopy(root))) == (200, replay)
    assert (len(stored(desk, kind)), len(pending(desk, kind)), len(told(desk, admin.id))) == counted
    # the same ID with another sealed body: a request of its own right that the stored one refuses
    other = desk.request(agent, device, kind, request_id=request_id, body={"callback": "http://127.0.0.1:1/"})
    assert answer(desk.send(agent, other)) == (409, {"error": "id_conflict"})
    # an envelope changed after it was signed no longer verifies
    for field, value in (("kind", "github.connect"), ("device", desk.scene.other_device.id), ("follows", request_id)):
        altered = copy.deepcopy(desk.request(agent, device, kind))
        altered["header"][field] = value
        assert answer(desk.send(agent, altered)) == (401, {"error": "signature_invalid"}), field
    assert (len(stored(desk, kind)), len(pending(desk, kind)), len(told(desk, admin.id))) == counted
    assert desk.state(request_id) == "pending"


@BOTH
def test_a_follow_up_belongs_to_a_root_of_its_kind(desk: Desk, kind: str) -> None:
    admin, device = desk.scene.admin, desk.scene.device
    own = admin_agent(desk)
    agent = own.actor
    connect = desk.request(agent, device, "github.connect")
    assert desk.send(agent, connect).status_code == 200
    crossed = desk.request(agent, device, kind, follows=connect["header"]["id"])
    assert answer(desk.send(agent, crossed)) == (400, {"error": "params_invalid"})
    root = desk.request(agent, device, kind)
    assert desk.send(agent, root).status_code == 200
    back = desk.request(agent, device, "github.connect", follows=root["header"]["id"])
    assert answer(desk.send(agent, back)) == (400, {"error": "params_invalid"})
    follow = desk.request(agent, device, kind, follows=root["header"]["id"])
    assert desk.send(agent, follow).status_code == 200
    chained = desk.request(agent, device, kind, follows=follow["header"]["id"])
    assert answer(desk.send(agent, chained)) == (400, {"error": "params_invalid"})
    assert len(stored(desk, kind)) == 2
    assert admin.browser.get(f"/v1/device-requests/{root['header']['id']}").json()["kind"] == kind
