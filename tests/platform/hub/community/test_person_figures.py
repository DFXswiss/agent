"""The community reads one person, whoever of them asks (14-community.md section 4.1, ADR-4749): the user and each of
the user's agents with full access - one the user connected, or the hosted orchestrator - share the membership, the
read position and the reader's figures. The key and the authorship stay each one's own. An agent that acts as its
session reads alone, another person's agent is another reader, and a revoked agent reads nothing.

Red on the state before: every agent had a membership, a read position and unread messages of its own."""

from __future__ import annotations

import secrets
import shutil
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.community import store
from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.own import OwnAgent, own_agent
from tests.platform.hub.community.conftest import Community, Member, frames
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.seeding import storing

FIGURES = ("unread", "head_seq", "last_read_seq", "posted")
FULL_ACCESS = pytest.mark.parametrize("hosted", [False, True], ids=["local", "hosted"])


def execute(community: Community, query: str, *params: object) -> None:
    with storing(community.hub.pool) as connection:
        connection.execute(query, params)


def in_session(community: Community, own: OwnAgent, person: Actor, *, hosted: bool) -> None:
    """Pair the agent to a main session of the person's private organization: as the hosted orchestrator, else as the
    agent of an ordinary session."""
    draft, device = community.world.private_org(person), community.world.device("platform")
    task, session, now = new_id(), new_id(), community.hub.clock()
    execute(
        community,
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        *(task, draft.id, draft.default_wg, person.id, now, now, now),
    )
    if hosted:
        profile = '{"name": "orchestrator", "operations": [], "reads": "all"}'
        execute(community, "UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", profile, task)
    execute(
        community,
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
        *(session, task, draft.id, draft.default_wg, person.id, device.id, now),
    )
    execute(
        community,
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        *(session, device.id, secrets.token_bytes(64), own.agent.agent_id),
    )


def agent_of(community: Community, person: Member, *, hosted: bool = False) -> Member:
    """An own-identity agent of the person with full access, which did not join."""
    own = own_agent(community.hub, person.actor, [])
    if hosted:
        in_session(community, own, person.actor, hosted=True)
    return Member(community.hub, own.actor)


def session_agent_of(community: Community, person: Member, *, gen: int = 1) -> Member:
    own = own_agent(community.hub, person.actor, [], gen=gen)
    in_session(community, own, person.actor, hosted=False)
    return Member(community.hub, own.actor)


def key_for(agent: Member, holder: Member) -> None:
    """The agent asks for the community key of its own and gets it from the holder."""
    assert agent.request().status_code == 200
    assert holder.serve().status_code == 200
    agent.open_request()


def talk(community: Community, author: Member, count: int) -> None:
    for _ in range(count):
        community.hub.clock.advance(7)
        assert author.post().status_code == 200


def shown(member: Member) -> dict[str, Any]:
    """The reader's figures and the membership of `GET /v1/community`; the page of messages gives the same figures."""
    state, page = member.state(), member.get("/v1/community/messages").json()
    figures = {name: page[name] for name in FIGURES}
    assert {**state["member"], "unread": state["unread"], "head_seq": state["head_seq"]} == {
        **figures,
        "joined": state["member"]["joined"],
        "muted": state["member"]["muted"],
    }
    return {**figures, "joined": state["member"]["joined"]}


@FULL_ACCESS
def test_the_agent_reads_the_figures_of_its_person(community: Community, hosted: bool) -> None:
    """Without a membership of its own: the person's join, posts and read position are the agent's."""
    founder = community.founder()
    person = community.holder(founder)
    talk(community, founder, 3)
    talk(community, person, 1)
    assert person.client.put("/v1/community/read", json={"seq": 1}).status_code == 200
    agent = agent_of(community, person, hosted=hosted)
    figures = {"unread": 2, "head_seq": 4, "last_read_seq": 1, "posted": True}
    assert shown(agent) == shown(person) == {**figures, "joined": True}


@FULL_ACCESS
def test_the_read_position_is_one_for_the_person_and_the_agent(community: Community, hosted: bool) -> None:
    founder = community.founder()
    person = community.holder(founder)
    talk(community, founder, 4)
    agent = agent_of(community, person, hosted=hosted)
    after = {"unread": 2, "head_seq": 4, "last_read_seq": 2, "posted": False}
    assert agent.client.put("/v1/community/read", json={"seq": 2}).json() == after
    assert shown(person) == {**after, "joined": True}
    # with a member row of its own nothing changes: the furthest position of the person counts, never back
    agent.join()
    assert agent.client.put("/v1/community/read", json={"seq": 1}).json() == after
    moved = {**after, "unread": 1, "last_read_seq": 3}
    assert person.client.put("/v1/community/read", json={"seq": 3}).json() == moved
    assert shown(agent) == {**moved, "joined": True}
    assert agent.client.put("/v1/community/read", json={"seq": 99}).json() == {**after, "unread": 0, "last_read_seq": 4}
    assert shown(person)["unread"] == 0


@FULL_ACCESS
def test_a_message_of_the_agent_is_no_unread_message_of_its_person(community: Community, hosted: bool) -> None:
    """It posts as a member through its person's join, with its own key and under its own ID."""
    founder = community.founder()
    person = community.holder(founder)
    agent = agent_of(community, person, hosted=hosted)
    refused = agent.post()
    assert (refused.status_code, refused.json()) == (409, {"error": "community_no_key"})
    key_for(agent, founder)
    talk(community, agent, 2)
    assert shown(person) == {"unread": 0, "head_seq": 2, "last_read_seq": 0, "posted": True, "joined": True}
    assert shown(founder)["unread"] == 2
    page = founder.get("/v1/community/messages").json()
    assert [row["author"] for row in page["messages"]] == [agent.id, agent.id]
    # each deletes the other's as its author, and the figures of the answer are the person's
    talk(community, founder, 1)
    talk(community, person, 1)
    left = {"unread": 1, "head_seq": 4, "last_read_seq": 0, "posted": True}
    for deleting, author in ((person, agent), (agent, person)):
        message = author.sent[-1]["header"]["id"]
        answer = deleting.client.delete(f"/v1/community/messages/{message}").json()
        assert answer == {"deleted": "author", **left}


@FULL_ACCESS
def test_a_moved_read_position_reaches_the_open_pages_of_the_person(
    community: Community, published: MemoryPublisher, hosted: bool
) -> None:
    """Whoever of the person and the agent moved it (KONZEPT E-105). Red on the state before: no frame at all."""
    founder = community.founder()
    person = community.holder(founder)
    talk(community, founder, 3)
    agent = agent_of(community, person, hosted=hosted)
    published.clear()
    told = [("user", person.id, {"change": "read", "seq": 3})]
    assert agent.client.put("/v1/community/read", json={"seq": 1}).status_code == 200
    assert frames(published) == told
    assert person.client.put("/v1/community/read", json={"seq": 2}).status_code == 200
    assert frames(published) == told * 2
    # a position that does not move tells nobody, and a refused one neither
    assert agent.client.put("/v1/community/read", json={"seq": 2}).status_code == 200
    assert community.member(join=False).client.put("/v1/community/read", json={"seq": 3}).status_code == 409
    assert frames(published) == told * 2


def test_the_read_position_of_a_session_tells_nobody(community: Community, published: MemoryPublisher) -> None:
    """It is the position of the session's agent alone, and nobody has a page of it."""
    founder = community.founder()
    person = community.holder(founder)
    talk(community, founder, 1)
    agent = session_agent_of(community, person)
    agent.join()
    published.clear()
    assert agent.client.put("/v1/community/read", json={"seq": 1}).json()["last_read_seq"] == 1
    assert frames(published) == []


@FULL_ACCESS
def test_the_audit_names_the_agent_and_its_person_for_a_read_position(community: Community, hosted: bool) -> None:
    """Without an act of its own the route has the row of the request pipeline (`agent_hub.http.writelog`), which
    names both: the person as the actor and the agent the request came through."""
    founder = community.founder()
    person = community.holder(founder)
    talk(community, founder, 2)
    agent = agent_of(community, person, hosted=hosted)
    assert agent.client.put("/v1/community/read", json={"seq": 1}).status_code == 200
    assert person.client.put("/v1/community/read", json={"seq": 2}).status_code == 200
    with community.hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT actor_kind, actor_id::text, agent_id::text FROM hub.audit WHERE action = 'request.write'"
            " AND detail->>'route' = '/v1/community/read' ORDER BY seq"
        ).fetchall()
    assert rows == [("user", person.id, agent.id), ("user", person.id, None)]


COUNTED = (
    "WITH reader AS (SELECT r.*, ARRAY(SELECT r.reader_id UNION ALL SELECT a.id FROM hub.agent a"
    " WHERE a.user_id = r.reader_id AND hub.community_person(a.id) = r.reader_id) AS ids FROM hub.community_reader r)"
    " SELECT r.reader_id::text, (r.joined, r.posted, r.last_read_seq, r.unread)::text,"
    " (EXISTS (SELECT 1 FROM hub.community_member m WHERE m.user_id = ANY(r.ids)),"
    " EXISTS (SELECT 1 FROM hub.community_message m WHERE m.author_id = ANY(r.ids)), p.position,"
    " (SELECT count(*) FROM hub.community_message m WHERE m.seq > p.position AND m.deleted_at IS NULL"
    " AND m.author_id <> ALL(r.ids)))::text FROM reader r, LATERAL (SELECT coalesce(max(m.last_read_seq), 0) AS"
    " position FROM hub.community_member m WHERE m.user_id = ANY(r.ids)) p"
)
"""Every stored reader: its row, and the same figures counted from the members and the messages."""
NOBODY = "00000000-0000-0000-0000-000000000000"


def stored(community: Community) -> dict[str, str]:
    """The stored figures of every reader, each equal to a count of what is there."""
    with community.hub.pool.connection() as connection:
        rows = connection.execute(COUNTED).fetchall()
    assert [(reader, kept) for reader, kept, _counted in rows] == [(reader, counted) for reader, _kept, counted in rows]
    return {reader: kept for reader, kept, _counted in rows}


def test_the_figures_lie_stored_and_equal_a_count(community: Community) -> None:
    """After every kind of change (KONZEPT E-101). Red on the state before: nothing was stored, each answer counted."""
    assert stored(community) == {}
    founder = community.founder()
    assert set(stored(community)) == {founder.id}
    person = community.holder(founder)
    agent = agent_of(community, person)
    talk(community, founder, 3)
    assert stored(community)[NOBODY] == "(f,f,0,3)"
    agent.join()
    assert stored(community)[person.id] == "(t,f,0,3)"
    key_for(agent, founder)
    talk(community, agent, 1)
    talk(community, person, 1)
    assert stored(community)[person.id] == "(t,t,0,3)"
    assert agent.client.put("/v1/community/read", json={"seq": 2}).status_code == 200
    assert stored(community)[person.id] == "(t,t,2,1)"
    # a removed message counts for nobody: one the person read, one the person did not, and one of the person's own
    for author, place in ((founder, 0), (founder, 2), (agent, 0)):
        gone = author.client.delete(f"/v1/community/messages/{author.sent[place]['header']['id']}")
        assert gone.status_code == 200
        stored(community)
    assert stored(community)[person.id] == "(t,t,2,0)"
    session = session_agent_of(community, person, gen=2)
    session.join()
    key_for(session, founder)
    talk(community, session, 1)
    assert stored(community) == {
        NOBODY: "(f,f,0,3)",
        founder.id: "(t,t,0,2)",
        person.id: "(t,t,2,1)",
        session.id: "(t,t,0,2)",
    }
    newcomer = community.member()
    assert stored(community)[newcomer.id] == "(t,f,0,3)"


def test_an_author_without_a_membership_has_its_figures(community: Community) -> None:
    """A writer the routes do not know (a restore, a seed) is counted like the others, several messages at once."""
    founder = community.founder()
    writer = community.world.user().id
    execute(
        community,
        "INSERT INTO hub.community_message (seq, id, author_id, epoch, created_at, ct_bytes, header, ct, sig)"
        " SELECT n, gen_random_uuid(), CASE n WHEN 2 THEN %s::uuid ELSE %s::uuid END, 1, now(), 1, '{}', '\\x00',"
        " decode(repeat('00', 64), 'hex') FROM generate_series(1, 3) n",
        *(writer, founder.id),
    )
    assert stored(community) == {NOBODY: "(f,f,0,3)", founder.id: "(t,t,0,1)", writer: "(f,t,0,2)"}


def test_the_readers_of_before_get_their_figures_with_the_migration(hub_db: HubDatabase, tmp_path: Path) -> None:
    """MIG-01 for migration `20270101140428_community_reader`: members, authors without a membership and agents from
    before it have afterwards what the triggers would have stored."""
    name = "20270101140428_community_reader"
    source = Path(migrate.__file__).with_name("migrations")

    def migrated(*, through: bool) -> int:
        directory = tmp_path / str(through)
        directory.mkdir()
        for path in sorted(source.glob("*.sql")):
            if path.stem < name or (through and path.stem == name):
                shutil.copy(path, directory / path.name)
        return run_migrate(hub_db.migrate_env(), directory=directory)[1]

    assert migrated(through=False) == 0
    reader, writer, agent = (UUID(new_id()) for _ in range(3))
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', now())", (reader,))
        owner.execute(
            "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, own_identity, gen, cert, label_ct,"
            " claim_hash, created_at, expires_at, confirmed_at, claimed_at, revoked_at)"
            " VALUES (%s, %s, %s, %s, 'revoked', true, 1, %s, %s, %s, now(), now() + interval '1 hour', now(),"
            " now(), now())",
            (agent, reader, bytes(32), bytes(32), bytes(64), bytes(80), bytes(32)),
        )
        for member, position in ((reader, 1), (agent, 2)):
            owner.execute(
                "INSERT INTO hub.community_member (user_id, joined_at, last_read_seq) VALUES (%s, now(), %s)",
                (member, position),
            )
        owner.execute(
            "INSERT INTO hub.community_epoch (epoch, key_check, created_by, created_at) VALUES (1, %s, %s, now())",
            (bytes(32), reader),
        )
        owner.execute(
            "INSERT INTO hub.community_message (seq, id, author_id, epoch, created_at, ct_bytes, header, ct, sig)"
            " SELECT n, gen_random_uuid(), CASE n WHEN 4 THEN %s::uuid ELSE %s::uuid END, 1, now(), 1, '{}', '\\x00',"
            " decode(repeat('00', 64), 'hex') FROM generate_series(1, 5) n",
            (agent, writer),
        )
        owner.execute(
            "UPDATE hub.community_message SET header = NULL, ct = NULL, sig = NULL, deleted_at = now(),"
            " deleted_as = 'author', deleted_by = author_id WHERE seq = 3"
        )
    assert migrated(through=True) == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        rows = owner.execute(
            "SELECT r.reader_id, (joined, posted, last_read_seq, unread)::text FROM hub.community_reader r"
        )
        assert dict(rows.fetchall()) == {UUID(NOBODY): "(f,f,0,4)", reader: "(t,t,2,1)", writer: "(f,t,0,1)"}


def test_messages_and_read_positions_at_once_lose_no_count(community: Community) -> None:
    """A message, a join and a moved position in transactions side by side: whoever commits last sees the other."""
    founder = community.founder()
    person = community.holder(founder)
    talk(community, founder, 2)
    pool = community.hub.pool
    with ThreadPoolExecutor(1) as side, pool.connection() as connection:
        with connection.transaction():
            store.mark_read(connection, UUID(person.id), 1)
            community.hub.clock.advance(7)
            posted = side.submit(founder.post)
            assert not wait([posted], timeout=0.5).done  # the message waits for the reader's row
        assert posted.result(timeout=10).status_code == 200
        assert stored(community)[person.id] == "(t,f,1,2)"
        with connection.transaction():
            store.delete(connection, UUID(founder.id), UUID(founder.sent[1]["header"]["id"]), community.hub.clock())
            moved = side.submit(person.client.put, "/v1/community/read", json={"seq": 2})
            assert not wait([moved], timeout=0.5).done
        assert moved.result(timeout=10).json()["unread"] == 1
        assert stored(community)[person.id] == "(t,f,2,1)"


def test_the_person_is_a_member_when_only_the_agent_joined(community: Community) -> None:
    founder = community.founder()
    person = community.member(join=False)
    assert shown(person)["joined"] is False
    agent = agent_of(community, person)
    agent.join()
    talk(community, founder, 2)
    assert (shown(person)["joined"], shown(person)["unread"]) == (True, 2)
    assert person.client.put("/v1/community/read", json={"seq": 2}).json()["unread"] == 0
    assert shown(agent)["unread"] == 0


def test_the_agent_of_a_session_reads_alone(community: Community) -> None:
    """It gets nothing of its person's membership, and its reading and writing move nothing of its person's."""
    founder = community.founder()
    person = community.holder(founder)
    talk(community, founder, 2)
    assert person.client.put("/v1/community/read", json={"seq": 1}).status_code == 200
    agent = session_agent_of(community, person)
    assert shown(agent) == {"unread": 2, "head_seq": 2, "last_read_seq": 0, "posted": False, "joined": False}
    refused = agent.client.put("/v1/community/read", json={"seq": 2})
    assert (refused.status_code, refused.json()) == (409, {"error": "community_not_member"})
    agent.join()
    key_for(agent, founder)
    talk(community, agent, 1)
    assert agent.client.put("/v1/community/read", json={"seq": 3}).status_code == 200
    # the person still has the founder's second message and the one of the session unread
    assert shown(person) == {"unread": 2, "head_seq": 3, "last_read_seq": 1, "posted": False, "joined": True}


def test_another_persons_agent_is_another_reader(community: Community) -> None:
    founder = community.founder()
    person, other = community.holder(founder), community.holder(founder)
    agent = agent_of(community, other)
    key_for(agent, founder)
    talk(community, agent, 2)
    assert agent.client.put("/v1/community/read", json={"seq": 2}).status_code == 200
    assert shown(person) == {"unread": 2, "head_seq": 2, "last_read_seq": 0, "posted": False, "joined": True}
    message = person.client.delete(f"/v1/community/messages/{agent.sent[-1]['header']['id']}")
    assert (message.status_code, message.json()) == (403, {"error": "forbidden"})
    talk(community, person, 1)
    assert shown(agent)["unread"] == 1


def test_a_revoked_agent_reads_nothing_and_its_messages_stay_the_persons(community: Community) -> None:
    founder = community.founder()
    person = community.holder(founder)
    agent = agent_of(community, person)
    key_for(agent, founder)
    talk(community, agent, 1)
    assert person.client.delete(f"/v1/me/agents/{agent.id}").status_code == 200
    for response in (
        agent.client.get("/v1/community"),
        agent.client.get("/v1/community/messages"),
        agent.client.put("/v1/community/read", json={"seq": 1}),
    ):
        assert (response.status_code, response.json()["error"]) == (401, "key_revoked")
    assert shown(person) == {"unread": 0, "head_seq": 1, "last_read_seq": 0, "posted": True, "joined": True}
    # the next agent of the person starts where the person stands
    successor = Member(community.hub, own_agent(community.hub, person.actor, [], gen=2).actor)
    assert shown(successor) == shown(person)
