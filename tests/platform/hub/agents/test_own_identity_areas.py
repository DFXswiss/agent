"""U-HUB-agents (own identity in the other areas, ADR-082 sections 1 and 9.5, 9.12): the confirmation wraps the user's
credential key to the agent; an own-identity agent writes and rotates its user's credential records as their author,
writes its user's GitHub identities and, for an admin, company accounts, sends device requests under its own ID
(follow-ups and responses compare through its user), and is a community author of its own while it is its user's
active agent - moderation stays its user's, its user's mute and community limits bind it, and a mute named through it
binds its user."""

from __future__ import annotations

import threading
import uuid

import httpx
import pytest

from agent_hub.agents import store
from agent_hub.community import store as community_store
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.stream.publish import Audience, MemoryPublisher
from tests.platform.hub.agents.own import OwnAgent, add_batch, own_agent, paired, submitted, user_uuid
from tests.platform.hub.agents.support import STEP_CONFIRMATION_OFF, gesture_client, handover, rows
from tests.platform.hub.community.conftest import Community, Member
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor, World


@pytest.fixture
def community(hub: HubHarness) -> Community:
    return Community(hub)


@pytest.fixture
def desk(hub: HubHarness, published: MemoryPublisher) -> Desk:
    built = Desk.build(World(hub))
    published.clear()
    return built


def admin_agent(desk: Desk) -> OwnAgent:
    """The scene admin's own-identity agent, with the admin's CK epoch 1 wrapped to it."""
    hub, admin, draft = desk.hub, desk.scene.admin, desk.scene.draft
    agent = paired(hub)
    recipient = Actor(str(agent.agent_id), "agent", agent.identity)
    batch = add_batch(draft, admin, agent)
    confirm = handover(
        agent, admin.id, admin.identity, batches=[batch], cred_wraps=[desk.wrap(admin, admin, 1, recipient)]
    )
    response = gesture_client(hub, user_uuid(admin), agent.agent_id).post("/v1/me/agents", json=confirm.body)
    assert response.status_code == 200, response.text
    submitted(draft)
    agent.user_id = user_uuid(admin)
    assert agent.client(hub).post("/v1/agent/claim", json=confirm.claim_body).status_code == 200
    return OwnAgent(agent, admin, Actor(recipient.id, "agent", agent.identity, agent.client(hub)), confirm)


def test_the_confirmation_wraps_the_users_credential_key_to_the_agent(desk: Desk) -> None:
    hub, admin, draft = desk.hub, desk.scene.admin, desk.scene.draft
    agent = paired(hub)
    recipient = Actor(str(agent.agent_id), "agent", agent.identity)
    session = gesture_client(hub, user_uuid(admin), agent.agent_id)
    # the current CK epoch is required once the agent is in a log of its user
    batch = add_batch(draft, admin, agent)
    draft.drop_pending()
    response = session.post("/v1/me/agents", json=handover(agent, admin.id, admin.identity, batches=[batch]).body)
    assert (response.status_code, response.json()) == (
        409,
        {"error": "agent_batches_incomplete", "detail": {"expected": 1}},
    )
    # a wrap of another scope or for another recipient is no credential-key wrap of the confirmation
    for wrap, index in ((draft.wrap(admin, "org", draft.id, 1, recipient), 0), (desk.wrap(admin, admin, 1, admin), 0)):
        body = handover(agent, admin.id, admin.identity, batches=[batch], cred_wraps=[wrap]).body
        response = session.post("/v1/me/agents", json=body)
        assert response.json() == {"error": "request_invalid", "detail": {"pointers": [f"/cred_wraps/{index}"]}}
    own = admin_agent(desk)
    found = rows(
        hub,
        "SELECT epoch, wrapped_by FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s",
        admin.id,
        own.agent.agent_id,
    )
    assert found == [(1, uuid.UUID(admin.id))]
    listed = own.agent.client(hub).get("/v1/wraps", params={"scope": "cred"}).json()["wraps"]
    assert [(item["scope_id"], item["epoch"]) for item in listed] == [(admin.id, 1)]


# a step of the person as built without the person's confirmation (ADR-1750 G1, switch off)
@STEP_CONFIRMATION_OFF
def test_the_agent_writes_and_rotates_its_users_records_as_their_author(desk: Desk, published: MemoryPublisher) -> None:
    hub, admin = desk.hub, desk.scene.admin
    own = admin_agent(desk)
    agent = own.actor
    record = desk.record(admin, "github", author=agent)
    response = agent.browser.put("/v1/me/credentials/github", json={"record": record, "expected_version": 0})
    assert (response.status_code, response.json()) == (200, {"version": 1})
    assert rows(hub, "SELECT actor_kind, actor_id, agent_id FROM hub.audit WHERE action = 'credential.put'") == [
        ("user", uuid.UUID(admin.id), own.agent.agent_id)
    ]
    # a record signed by the agent but naming its user as author is refused
    forged = desk.record(admin, "mailbox", author=agent, header={"author": admin.id})
    response = agent.browser.put("/v1/me/credentials/mailbox", json={"record": forged, "expected_version": 0})
    assert (response.status_code, response.json()) == (400, {"error": "header_invalid"})
    # the rotation by the agent: records and wraps by the agent, the user's self-wrap included
    rotated = desk.record(admin, "github", version=2, epoch=2, author=agent, record_id=record["header"]["id"])
    recipients = [admin, agent, desk.scene.device, desk.scene.other_device]
    wraps = [desk.wrap(agent, admin, 2, recipient) for recipient in recipients]
    published.clear()
    response = agent.browser.post("/v1/me/credentials/rotate", json={"epoch": 2, "wraps": wraps, "records": [rotated]})
    assert (response.status_code, response.json()) == (200, {})
    assert rows(hub, "SELECT DISTINCT wrapped_by FROM hub.key_wrap WHERE scope = 'cred' AND epoch = 2") == [
        (own.agent.agent_id,)
    ]
    audiences = sorted((item.audience for item in published.items() if item.frame == "wraps"), key=str)
    assert audiences == sorted(
        [
            Audience("user", uuid.UUID(admin.id)),
            Audience("user", uuid.UUID(admin.id)),
            Audience("device", uuid.UUID(desk.scene.device.id)),
            Audience("device", uuid.UUID(desk.scene.other_device.id)),
        ],
        key=str,
    )
    assert rows(hub, "SELECT actor_id, agent_id FROM hub.audit WHERE action = 'credential.rotate'") == [
        (uuid.UUID(admin.id), own.agent.agent_id)
    ]
    # an agent whose certificate does not verify is no author
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.agent SET cert = %s WHERE id = %s", (bytes(64), own.agent.agent_id))
    third = desk.record(admin, "github", version=3, epoch=2, author=agent, record_id=record["header"]["id"])
    response = agent.browser.put("/v1/me/credentials/github", json={"record": third, "expected_version": 2})
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})


def test_the_agent_writes_its_users_github_identities_and_company_accounts(desk: Desk) -> None:
    studio, admin = Studio(desk), desk.scene.admin
    agent = admin_agent(desk).actor
    record = studio.personal(admin, author=agent)
    response = studio.put(agent, record, 0)
    assert (response.status_code, response.json()) == (200, {"version": 1})
    assert studio.primary_of(admin) == [record["header"]["id"]]
    # the admin's agent writes a company record as the admin does, its wraps for the org's devices included (KM-35)
    response = studio.put_company(studio.company(author=agent), 0, caller=agent, key=studio.key(1, wrapper=agent))
    assert (response.status_code, response.json()) == (200, {"version": 1})
    assert studio.rows(
        "SELECT DISTINCT wrapped_by FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s", studio.org
    ) == [(uuid.UUID(agent.id),)]


def test_the_agent_sends_device_requests_under_its_own_id(desk: Desk, published: MemoryPublisher) -> None:
    admin, device = desk.scene.admin, desk.scene.device
    own = admin_agent(desk)
    agent = own.actor
    root = desk.request(agent, device, "claude.login")
    response = desk.send(agent, root)
    assert response.status_code == 200, response.text
    request_id = root["header"]["id"]
    assert desk.world.rows("SELECT user_id FROM hub.device_request WHERE id = %s", request_id) == [
        (uuid.UUID(admin.id),)
    ]
    # an envelope that names its user but is signed by the agent, or names the agent from the user, is refused
    assert desk.send(agent, desk.request(admin, device, signer=agent)).json() == {"error": "forbidden"}
    assert desk.send(admin, desk.request(agent, device, signer=admin)).json() == {"error": "forbidden"}
    # the user's follow-up of the agent's request: requesters compare through the user (ADR-082 section 9.12)
    follow = desk.request(admin, device, "claude.login", follows=request_id)
    assert desk.send(admin, follow).status_code == 200
    # the device answers the agent (its key from the log) or the user; anybody else is refused
    client = desk.client(device)
    assert client.get(f"/v1/device/requests/{request_id}").status_code == 200
    published.clear()
    answer = desk.response(device, agent, request_id, "claude.login", seq=1)
    assert client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": answer}).status_code == 200
    assert [item.audience for item in published.items() if item.frame == "device_response"] == [
        Audience("user", uuid.UUID(admin.id))
    ]
    stranger = desk.response(device, desk.scene.reader, request_id, "claude.login", seq=2)
    refused = client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": stranger})
    assert refused.json() == {"error": "header_invalid"}


# --- community --------------------------------------------------------------------------------------------------------


def community_agent(community: Community, person: Member) -> tuple[OwnAgent, Member]:
    """An own-identity agent of `person` as a community member of its own."""
    own = own_agent(community.hub, person.actor, [])
    return own, Member(community.hub, own.actor)


def test_the_agent_is_a_community_author_of_its_own(community: Community, published: MemoryPublisher) -> None:
    hub = community.hub
    founder = community.founder()
    person = community.member()
    own, agent = community_agent(community, person)
    agent.join()
    assert agent.request().status_code == 200
    served = founder.serve()
    assert served.status_code == 200, served.text
    # the key frame of the agent's request reaches its user's channel
    assert Audience("user", uuid.UUID(person.id)) in [item.audience for item in published.items()]
    agent.open_request()
    assert agent.post(agent.message("Ich bin der Agent")).status_code == 200
    page = founder.get("/v1/community/messages").json()
    assert page["messages"][0]["author"] == own.actor.id
    described = page["authors"][own.actor.id]
    assert described["sig_pub"] == own.agent.identity.public()["sig"]
    assert described["agent"] == {
        "user": person.id,
        "user_sig_pub": person.actor.identity.public()["sig"],
        "kem_pub": own.agent.identity.public()["kem"],
        "gen": 1,
        "cert": own.confirm.body["cert"],
    }
    audit = rows(hub, "SELECT actor_id, agent_id FROM hub.audit WHERE action = 'community.post'")
    assert audit == [(uuid.UUID(person.id), own.agent.agent_id)]
    assert described["moderator"] is False
    assert agent.state()["moderator"] is False
    # the agent of a moderator moderates with its user's right; its own messages it deletes as their author
    community.moderator(person)
    assert agent.state()["moderator"] is True
    # and it is described with its user's role, so no client offers to mute it (the hub refuses that)
    assert founder.get("/v1/community/messages").json()["authors"][own.actor.id]["moderator"] is True
    founder_post = founder.post()
    assert founder_post.status_code == 200
    message_id = founder.sent[-1]["header"]["id"]
    # the hub names the agent's actions: its own message, and moderation by its user's right
    seen = agent.get("/v1/community/messages").json()["messages"]
    assert [row["actions"] for row in seen] == [["remove", "mute"], ["delete"]]
    deleted = agent.client.delete(f"/v1/community/messages/{message_id}")
    assert deleted.status_code == 200, deleted.text
    assert community.world.rows("SELECT deleted_as FROM hub.community_message WHERE id = %s", message_id) == [
        ("moderator",)
    ]
    # a revoked agent's messages stay readable with its keys; it is no community principal any more
    session = person.actor.browser
    assert session.delete(f"/v1/me/agents/{own.agent.agent_id}").status_code == 200
    with hub.pool.connection() as connection:
        assert community_store.identity(connection, uuid.UUID(own.actor.id)) is None
    assert own.actor.id in founder.get("/v1/community/messages").json()["authors"]


def test_an_agent_and_its_user_delete_each_others_messages_as_their_author(community: Community) -> None:
    """An agent is never more and never less than its user (11-agent-access.md section 6): the agent deletes its
    user's message as the user may, and the user the agent's; a stranger without moderation may not."""
    founder = community.founder()
    person = community.holder(founder)
    own, agent = community_agent(community, person)
    agent.join()
    assert agent.request().status_code == 200
    assert founder.serve().status_code == 200
    agent.open_request()
    assert person.post().status_code == 200
    by_person = person.sent[-1]["header"]["id"]
    assert agent.post().status_code == 200
    by_agent = agent.sent[-1]["header"]["id"]
    stranger = community.holder(founder)
    # the hub names `delete` exactly where it grants the author role: on each other's messages, never a stranger's
    for member in (person, agent):
        seen = {row["id"]: row["actions"] for row in member.get("/v1/community/messages").json()["messages"]}
        assert seen == {by_person: ["delete"], by_agent: ["delete"]}
    offered = [row["actions"] for row in stranger.get("/v1/community/messages").json()["messages"]]
    assert offered == [[], []]
    refused = stranger.client.delete(f"/v1/community/messages/{by_agent}")
    assert refused.status_code == 403, refused.text
    for client, message_id in ((agent.client, by_person), (person.client, by_agent)):
        deleted = client.delete(f"/v1/community/messages/{message_id}")
        assert deleted.status_code == 200, deleted.text
        assert community.world.rows("SELECT deleted_as FROM hub.community_message WHERE id = %s", message_id) == [
            ("author",)
        ]
    assert own.actor.id == agent.id


def test_a_mute_of_the_user_binds_its_agent(community: Community) -> None:
    """An agent is never more than its user: while the user is muted, its agent - also one paired after the mute -
    neither posts nor serves key requests, and its state says it is muted; the unmute frees both."""
    founder = community.founder()
    community.moderator(founder)
    person = community.holder(founder)
    assert founder.client.put(f"/v1/community/mutes/{person.id}", json={}).json() == {"muted": True}
    _own, agent = community_agent(community, person)
    agent.join()
    assert agent.request().status_code == 200
    assert founder.serve().status_code == 200
    agent.open_request()
    assert agent.state()["member"]["muted"] is True
    refused = agent.post()
    assert (refused.status_code, refused.json()) == (403, {"error": "community_muted"})
    newcomer = community.member()
    assert newcomer.request().status_code == 200
    listed = agent.client.get("/v1/community/requests")
    assert (listed.status_code, listed.json()) == (403, {"error": "forbidden"})
    wrap = {"request": newcomer.request_id, "epoch": 1, "wrap": b64u_encode(bytes(80)), "sig": b64u_encode(bytes(64))}
    wrapped = agent.client.post("/v1/community/requests/wraps", json={"wraps": [wrap]})
    assert (wrapped.status_code, wrapped.json()) == (403, {"error": "forbidden"})
    assert founder.client.delete(f"/v1/community/mutes/{person.id}").json() == {"muted": False}
    assert agent.state()["member"]["muted"] is False
    assert agent.post().status_code == 200
    served = agent.serve()
    assert (served.status_code, served.json()) == (200, {"stored": 1, "skipped": 0})


def test_a_mute_named_through_an_agent_binds_its_user(community: Community, published: MemoryPublisher) -> None:
    """A mute binds the person: named through its agent, it mutes the user and the user's next agent as well and is
    announced on the user's channel; an unmute through the user frees them; a moderator's agent is not muted."""
    founder = community.founder()
    community.moderator(founder)
    person = community.holder(founder)
    _own, agent = community_agent(community, person)
    agent.join()
    published.clear()
    assert founder.client.put(f"/v1/community/mutes/{agent.id}", json={}).json() == {"muted": True}
    assert [item.audience for item in published.items()] == [Audience("user", uuid.UUID(person.id))]
    refused = person.post()
    assert (refused.status_code, refused.json()) == (403, {"error": "community_muted"})
    assert person.state()["member"]["muted"] is True
    published.clear()
    assert founder.client.put(f"/v1/community/mutes/{person.id}", json={}).json() == {"muted": True}
    assert published.items() == []  # the person is muted already: nothing changes
    successor = Member(community.hub, own_agent(community.hub, person.actor, [], gen=2).actor)
    successor.join()
    assert successor.state()["member"]["muted"] is True
    assert founder.client.delete(f"/v1/community/mutes/{person.id}").json() == {"muted": False}
    assert successor.state()["member"]["muted"] is False
    assert person.post().status_code == 200
    assert founder.client.get("/v1/community/mutes").json() == {"mutes": []}
    _mine, deputy = community_agent(community, founder)
    deputy.join()
    assert founder.client.put(f"/v1/community/mutes/{deputy.id}", json={}).json() == {"error": "forbidden"}


def test_concurrent_mutes_of_one_person_through_different_ids_change_it_once(
    community: Community, published: MemoryPublisher
) -> None:
    """Two moderators who mute the user and its agent at the same moment change the person once: one audit row and
    one frame (KOR-26 decision 13: an idempotent repeat is not audited)."""
    founder = community.founder()
    community.moderator(founder)
    second = community.member()
    community.moderator(second)
    person = community.holder(founder)
    _own, agent = community_agent(community, person)
    agent.join()
    published.clear()
    start = threading.Barrier(2)
    answers: list[httpx.Response] = []

    def attempt(moderator: Member, target: str) -> None:
        start.wait()
        answers.append(moderator.client.put(f"/v1/community/mutes/{target}", json={}))

    threads = [
        threading.Thread(target=attempt, args=(founder, person.id)),
        threading.Thread(target=attempt, args=(second, agent.id)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [answer.json() for answer in answers] == [{"muted": True}, {"muted": True}]
    assert community.world.rows("SELECT count(*) FROM hub.audit WHERE action = 'community.mute'") == [(1,)]
    assert [item.audience for item in published.items()] == [Audience("user", uuid.UUID(person.id))]


def test_an_agent_shares_its_users_community_limits(community: Community) -> None:
    """The post limit and the key-request limit count per user: its agent takes from the same budget."""
    founder = community.founder()
    person = community.member()
    _own, agent = community_agent(community, person)
    agent.join()
    assert agent.request().status_code == 200  # the first of the user's three new requests
    assert person.request().status_code == 200
    assert person.request().status_code == 200
    limited = agent.request()
    assert (limited.status_code, limited.json()) == (429, {"error": "rate_limited"})
    assert founder.serve().status_code == 200
    person.open_request()
    for _ in range(community_store.LIMITS["burst"]):
        assert person.post().status_code == 200
    stranger = community.holder(founder)
    assert stranger.post().status_code == 200  # another user keeps a budget of its own
    refused = agent.post()
    assert (refused.status_code, refused.json()) == (429, {"error": "rate_limited"})


def test_a_user_granted_moderator_after_a_mute_through_its_agent_is_free(community: Community) -> None:
    """A moderator is never muted: a mute stored on its agent's row no longer binds the user once it is granted the
    role, nor the agent; the stored row stays and binds again when the role is revoked."""
    founder = community.founder()
    community.moderator(founder)
    person = community.holder(founder)
    _own, agent = community_agent(community, person)
    agent.join()
    assert founder.client.put(f"/v1/community/mutes/{agent.id}", json={}).json() == {"muted": True}
    assert person.state()["member"]["muted"] is True
    assert [item["user"] for item in founder.client.get("/v1/community/mutes").json()["mutes"]] == [agent.id]
    community.moderator(person)
    assert person.state()["member"]["muted"] is False
    assert agent.state()["member"]["muted"] is False
    assert person.post().status_code == 200
    assert founder.client.get("/v1/community/mutes").json() == {"mutes": []}  # the list names who is muted
    revoked = community.hub.root.post("/v1/community/moderators", json={"user": person.id, "granted": False})
    assert revoked.status_code == 200
    assert person.state()["member"]["muted"] is True
    assert [item["user"] for item in founder.client.get("/v1/community/mutes").json()["mutes"]] == [agent.id]


def test_a_mute_through_the_user_binds_when_only_its_agent_joined(community: Community) -> None:
    """The person is a member when any of its IDs joined: a mute and an unmute named through the user's ID work
    while only its agent is a member, and the mute is stored and listed on the agent's row."""
    founder = community.founder()
    community.moderator(founder)
    person = community.member(join=False)
    _own, agent = community_agent(community, person)
    assert founder.client.put(f"/v1/community/mutes/{person.id}", json={}).json() == {"error": "not_found"}
    assert founder.client.delete(f"/v1/community/mutes/{person.id}").json() == {"error": "not_found"}
    agent.join()
    assert founder.client.put(f"/v1/community/mutes/{person.id}", json={}).json() == {"muted": True}
    assert agent.state()["member"]["muted"] is True
    assert [item["user"] for item in founder.client.get("/v1/community/mutes").json()["mutes"]] == [agent.id]
    assert founder.client.delete(f"/v1/community/mutes/{person.id}").json() == {"muted": False}
    assert agent.state()["member"]["muted"] is False


def test_only_an_active_agent_with_a_valid_certificate_has_community_keys(community: Community) -> None:
    hub = community.hub
    person = community.member()
    own, _agent = community_agent(community, person)
    agent_id = own.agent.agent_id
    with hub.pool.connection() as connection:
        assert community_store.identity(connection, agent_id) == (
            own.agent.identity.kem_public(),
            own.agent.identity.sig_public(),
        )
        connection.execute("UPDATE hub.agent SET cert = %s WHERE id = %s", (bytes(64), agent_id))
        assert store.agent_keys(connection, agent_id) is None
        assert store.agent_authors(connection, [agent_id])[str(agent_id)]["agent"]["gen"] == 1
        assert store.acting_user(connection, agent_id) == uuid.UUID(person.id)
        assert store.acting_user(connection, uuid.UUID(person.id)) == uuid.UUID(person.id)
