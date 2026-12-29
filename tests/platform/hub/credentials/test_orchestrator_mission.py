"""U-HUB-credentials: the mission every orchestrator of a user shares (03-api.md section 4.8, 04-crypto.md section 4.4).

The four kinds `orchestrator_*` are read and written by the user, the user's own agents and the user's hosted
orchestrator. An agent that acts as a session of a task is refused (`orchestrator_only`), another user finds only its
own records, and a device never reads, writes or hears of them. The versions of a record are listed by the account
audit with who wrote them, never with content.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.support import TestAgent, stored_agent
from tests.platform.hub.credentials.support import CANARY, Desk, database_dump
from tests.platform.hub.orgs.support import Actor

NO_CONTRACT = {"contract": False}
KINDS = sorted(records.ORCHESTRATOR_KINDS)
MISSION = "orchestrator_mission"
STATE = "orchestrator_state"
REFUSED = {"error": "forbidden", "detail": {"reason": "orchestrator_only"}}


def _agent(desk: Desk, user: Actor) -> tuple[TestAgent, Actor]:
    """A local agent of `user`, and the user whose requests it signs."""
    agent = stored_agent(desk.hub, uuid.UUID(user.id))
    return agent, replace(user, client=agent.client(desk.hub))


def _in_session(desk: Desk, *, hosted: bool) -> Actor:
    """An agent of the writer paired to a session of a task, or to the session of the hosted orchestrator: its task
    has the built-in profile `orchestrator` (`agent_hub.agents.keys.resolve_agent`)."""
    agent, acting = _agent(desk, desk.scene.writer)
    task, session = desk.scene.start_session()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
            (session, desk.scene.device.id, bytes(64), agent.agent_id),
        )
        if hosted:
            connection.execute(
                "UPDATE hub.task SET agent_profile = %s WHERE id = %s", (Jsonb(BUILTIN[ORCHESTRATOR].as_json()), task)
            )
    return acting


def _listed(actor: Actor) -> list[str]:
    return sorted(item["kind"] for item in actor.browser.get("/v1/me/credentials").json()["credentials"])


def _read_and_write(desk: Desk, actor: Actor, kind: str) -> None:
    """`actor` creates, reads, replaces and deletes the writer's record of `kind`."""
    writer = desk.scene.writer
    first = desk.record(writer, kind)
    assert desk.put(actor, first, 0).json() == {"version": 1}
    assert actor.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": first}
    second = desk.record(writer, kind, version=2, record_id=first["header"]["id"])
    assert desk.put(actor, second, 1).json() == {"version": 2}
    assert _listed(actor) == [kind]
    assert actor.browser.delete(f"/v1/me/credentials/{kind}").json() == {}
    assert actor.browser.get(f"/v1/me/credentials/{kind}").status_code == 404


@pytest.mark.parametrize("kind", KINDS)
def test_the_user_the_own_agents_and_the_hosted_orchestrator_read_and_write(desk: Desk, kind: str) -> None:
    writer = desk.scene.writer
    agent, local = _agent(desk, writer)
    for actor in (writer, local, _in_session(desk, hosted=True)):
        _read_and_write(desk, actor, kind)
    # every write names who acted and which version, never the content
    found = desk.world.rows(
        "SELECT actor_id::text, agent_id, detail FROM hub.audit WHERE action = 'credential.put' ORDER BY seq"
    )
    assert [row[0] for row in found] == [writer.id] * 6
    assert [row[1] for row in found[:4]] == [None, None, agent.agent_id, agent.agent_id]
    assert found[4][1] not in (None, agent.agent_id)
    assert [row[2] for row in found] == [
        {"kind": kind, "version": version, "owner_kind": "user"} for version in (1, 2) * 3
    ]
    assert not any(CANARY in text for text in database_dump(desk))


@pytest.mark.parametrize("kind", KINDS)
def test_the_session_of_a_task_is_refused(desk: Desk, kind: str) -> None:
    writer = desk.scene.writer
    record = desk.record(writer, kind)
    assert desk.put(writer, record, 0).status_code == 200
    assert desk.put(writer, desk.record(writer, "github"), 0).status_code == 200
    session = _in_session(desk, hosted=False)
    newer = desk.record(writer, kind, version=2, record_id=record["header"]["id"])
    for response in (
        session.browser.get(f"/v1/me/credentials/{kind}"),
        desk.put(session, newer, 1),
        session.browser.delete(f"/v1/me/credentials/{kind}"),
    ):
        assert (response.status_code, response.json()) == (403, REFUSED)
    # its list leaves the mission out and keeps the rest; the user's record is as before
    assert _listed(session) == ["github"]
    assert _listed(writer) == sorted(["github", kind])
    assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": record}
    # another kind is no matter of this rule
    assert session.browser.get("/v1/me/credentials/github").status_code == 200


def test_the_refusal_does_not_tell_whether_a_document_is_stored(desk: Desk) -> None:
    session = _in_session(desk, hosted=False)
    response = session.browser.get(f"/v1/me/credentials/{MISSION}")
    assert (response.status_code, response.json()) == (403, REFUSED)


def test_another_user_finds_only_the_own_mission(desk: Desk) -> None:
    writer, admin, stranger = desk.scene.writer, desk.scene.admin, desk.scene.stranger
    record = desk.record(writer, MISSION)
    assert desk.put(writer, record, 0).status_code == 200
    for other in (admin, stranger, _agent(desk, admin)[1]):
        assert other.browser.get(f"/v1/me/credentials/{MISSION}").json() == {"error": "not_found"}
        assert other.browser.delete(f"/v1/me/credentials/{MISSION}").json() == {"error": "not_found"}
        assert _listed(other) == []
        # a record of the writer is no record of the caller
        assert desk.put(other, record, 0).json()["error"] == "signature_invalid"
    own = desk.record(stranger, MISSION)
    assert desk.put(stranger, own, 0).status_code == 200
    assert writer.browser.get(f"/v1/me/credentials/{MISSION}").json() == {"record": record}


@pytest.mark.parametrize("kind", KINDS)
def test_a_device_never_reads_writes_or_hears_of_the_mission(desk: Desk, published: MemoryPublisher, kind: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    record = desk.record(writer, kind)
    assert desk.put(writer, record, 0).status_code == 200
    client = desk.client(device)
    url = f"/v1/device/credentials/{writer.id}/{kind}"
    read = client.get(url, extensions=NO_CONTRACT)
    assert (read.status_code, read.json()) == (404, {"error": "not_found"})
    newer = desk.record(writer, kind, version=2, record_id=record["header"]["id"], author=device)
    body = {"record": newer, "expected_version": 1, "request_id": uuid7()}
    written = client.put(url, json=body, extensions=NO_CONTRACT)
    assert written.status_code == 403, written.text
    assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": record}
    assert writer.browser.delete(f"/v1/me/credentials/{kind}").json() == {}
    assert desk.world.rows("SELECT count(*) FROM hub.credential_notice") == [(0,)]
    assert [item for item in published.items() if item.frame == "credentials"] == []


def test_a_write_on_an_older_version_names_the_present_one(desk: Desk) -> None:
    """Two orchestrators read version 1; the second write is refused and the first one's text stays."""
    writer = desk.scene.writer
    first = desk.record(writer, STATE)
    record_id = first["header"]["id"]
    assert desk.put(writer, first, 0).status_code == 200
    local, hosted = _agent(desk, writer)[1], _in_session(desk, hosted=True)
    stored = desk.record(writer, STATE, version=2, record_id=record_id)
    assert desk.put(local, stored, 1).json() == {"version": 2}
    late = desk.put(hosted, desk.record(writer, STATE, version=2, record_id=record_id), 1)
    assert (late.status_code, late.json()) == (409, {"error": "version_conflict", "detail": {"expected": 2}})
    fresh = desk.put(hosted, desk.record(writer, STATE), 0)
    assert (fresh.status_code, fresh.json()["detail"]) == (400, {"pointers": ["/record/header/id"]})
    assert writer.browser.get(f"/v1/me/credentials/{STATE}").json() == {"record": stored}


@pytest.mark.parametrize("kind", KINDS)
def test_a_write_on_a_deleted_record_never_replaces_the_one_created_after_it(desk: Desk, kind: str) -> None:
    """One orchestrator read version 1, the other deletes the document and creates it again, which is version 1 again:
    the first one's write names the deleted record and changes nothing."""
    writer = desk.scene.writer
    local, hosted = _agent(desk, writer)[1], _in_session(desk, hosted=True)
    first = desk.record(writer, kind)
    assert desk.put(writer, first, 0).status_code == 200
    assert hosted.browser.delete(f"/v1/me/credentials/{kind}").status_code == 200
    again = desk.record(writer, kind)
    assert desk.put(hosted, again, 0).json() == {"version": 1}
    late = desk.put(local, desk.record(writer, kind, version=2, record_id=first["header"]["id"]), 1)
    assert (late.status_code, late.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/record/header/id"]}},
    )
    assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": again}


@pytest.mark.parametrize("kind", KINDS)
def test_the_id_of_a_deleted_record_is_never_used_again(desk: Desk, kind: str) -> None:
    """A document created again under the ID of the deleted one would be at version 1 of that record again, so a write
    based on the deleted text would pass both checks and replace it. The hub refuses the ID to every writer, also a
    repeat of the very bytes stored before and another document, and the versions of the two never mix."""
    writer = desk.scene.writer
    local, hosted = _agent(desk, writer)[1], _in_session(desk, hosted=True)
    first = desk.record(writer, kind)
    record_id = first["header"]["id"]
    assert desk.put(writer, first, 0).status_code == 200
    based_on_first = desk.record(writer, kind, version=2, record_id=record_id)
    assert hosted.browser.delete(f"/v1/me/credentials/{kind}").status_code == 200
    another = next(found for found in KINDS if found != kind)
    for actor, record in (
        (hosted, desk.record(writer, kind, record_id=record_id)),
        (writer, first),
        (local, desk.record(writer, another, record_id=record_id)),
    ):
        refused = desk.put(actor, record, 0)
        assert (refused.status_code, refused.json()) == (409, {"error": "id_conflict"})
    assert _listed(writer) == []
    late = desk.put(local, based_on_first, 1)
    assert (late.status_code, late.json()) == (409, {"error": "version_conflict", "detail": {"expected": 0}})
    # a new ID creates the document, and the write on the deleted one still changes nothing
    again = desk.record(writer, kind)
    assert desk.put(hosted, again, 0).json() == {"version": 1}
    assert desk.put(local, based_on_first, 1).json()["error"] == "request_invalid"
    assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": again}
    for found in (record_id, again["header"]["id"]):
        rows = writer.browser.get("/v1/me/audit", params={"credential": found}).json()["rows"]
        assert [row["detail"]["version"] for row in rows] == [1]


VERSIONS = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, target_kind, target_id, detail, prev_hash, hash)
SELECT s.base + i, date_trunc('milliseconds', now()), %(user)s::uuid, 'user', 'credential.put', 'ok', 'credential',
  CASE WHEN i %% 10 = 0 THEN %(record)s::text ELSE gen_random_uuid()::text END, '{}',
  md5('p' || i) || md5('q' || i), md5('h' || i) || md5('j' || i)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s, generate_series(1, 1000) i
"""
"""1,000 writes of credential records of a user in the audit, every tenth one a version of the same record."""


def test_the_look_for_the_id_of_a_deleted_record_is_one_probe_of_its_index(
    desk: Desk, owner: psycopg.Connection[Any]
) -> None:
    """`records.written_before` asks the partial index `audit_account_credential` for the record's newest version,
    whose order it returns: no sort, whatever the number of versions. The answer is the user's own: an ID the user
    never wrote is free, and so is one only another user wrote."""
    user, other, record = uuid.UUID(desk.scene.writer.id), uuid.UUID(desk.scene.admin.id), uuid.uuid4()
    owner.execute(VERSIONS, {"user": user, "record": str(record)})
    owner.execute("ANALYZE hub.audit")
    with desk.hub.pool.connection() as connection:
        rows = connection.execute(f"EXPLAIN {records.WRITTEN_BEFORE}", (user, str(record))).fetchall()
        assert records.written_before(connection, user, record)
        assert not records.written_before(connection, user, uuid.uuid4())
        assert not records.written_before(connection, other, record)
    plan = "\n".join(str(row[0]) for row in rows)
    assert "using audit_account_credential" in plan, plan
    # by the user and the record: by the user alone it would read every credential write of the user
    key = f"Index Cond: ((actor_id = '{user}'::uuid) AND (target_id = '{record}'::text))"
    assert key in plan, plan
    assert "Sort" not in plan, plan


def test_the_id_of_a_deleted_record_of_another_kind_may_be_written_again(desk: Desk) -> None:
    """The rule is the mission's alone: every other kind is stored as before."""
    writer = desk.scene.writer
    record = desk.record(writer, "github")
    for _ in range(2):
        assert desk.put(writer, record, 0).json() == {"version": 1}
        assert writer.browser.delete("/v1/me/credentials/github").status_code == 200


def test_an_agent_s_write_notifies_the_user_except_for_the_state(desk: Desk) -> None:
    """The state is written in every pass of an orchestrator: it is audited, and no notification is left."""
    writer = desk.scene.writer
    agent, acting = _agent(desk, writer)
    for kind in KINDS:
        assert desk.put(acting, desk.record(writer, kind), 0).status_code == 200
        assert acting.browser.delete(f"/v1/me/credentials/{kind}").status_code == 200
    refs = [
        ref
        for (ref,) in desk.world.rows("SELECT ref FROM hub.notification WHERE recipient_id = %s ORDER BY id", writer.id)
    ]
    noticed = [kind for kind in KINDS if kind != STATE]
    assert sorted(refs) == sorted(f"credential_changed:{agent.agent_id}:{kind}" for kind in noticed for _ in range(2))
    assert len(desk.audit("credential.put")) == len(desk.audit("credential.delete")) == len(KINDS)


def test_the_rotation_seals_the_mission_again_and_must_hold_it(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    stored = {kind: desk.record(writer, kind) for kind in KINDS}
    for record in stored.values():
        assert desk.put(writer, record, 0).status_code == 200
    key = desk.key_only(writer, 2)
    rotated = [
        desk.record(writer, kind, version=2, epoch=2, record_id=record["header"]["id"], key=key)
        for kind, record in stored.items()
    ]
    wraps = [desk.wrap(writer, writer, 2, recipient) for recipient in (writer, device, desk.scene.other_device)]
    # a client that does not know a kind leaves it out: the rotation is refused and nothing is lost
    short = writer.browser.post("/v1/me/credentials/rotate", json={"epoch": 2, "wraps": wraps, "records": rotated[1:]})
    assert (short.status_code, short.json()["error"]) == (409, "version_conflict")
    for kind, record in stored.items():
        assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": record}
    body = {"epoch": 2, "wraps": wraps, "records": rotated}
    assert writer.browser.post("/v1/me/credentials/rotate", json=body).status_code == 200
    for record in rotated:
        kind = record["header"]["kind"]
        assert writer.browser.get(f"/v1/me/credentials/{kind}").json() == {"record": record}
    # no device is told of a kind it never gets
    assert desk.world.rows("SELECT count(*) FROM hub.credential_notice") == [(0,)]


def test_the_audit_lists_who_wrote_which_version(desk: Desk) -> None:
    writer = desk.scene.writer
    agent, acting = _agent(desk, writer)
    first = desk.record(writer, MISSION)
    record_id = first["header"]["id"]
    assert desk.put(writer, first, 0).status_code == 200
    assert desk.put(acting, desk.record(writer, STATE), 0).status_code == 200
    assert desk.put(acting, desk.record(writer, MISSION, version=2, record_id=record_id), 1).status_code == 200
    path = "/v1/me/audit"
    found = acting.browser.get(path, params={"credential": record_id}).json()
    assert [(row["detail"]["version"], row.get("agent_id")) for row in found["rows"]] == [
        (2, str(agent.agent_id)),
        (1, None),
    ]
    assert found["next_before"] is None
    # another person's record finds nothing
    other = desk.scene.admin.browser.get(path, params={"credential": record_id}).json()
    assert other == {"rows": [], "next_before": None}
