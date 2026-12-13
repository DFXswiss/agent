"""Direct messages between members (ADR-1050 C4-C6): send, read, reply, the hub's checks, notifications, frames, the
switch and the hub's blindness - with real PostgreSQL and signed requests."""

from __future__ import annotations

import json
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_hub.community.limits import PostLimiter
from agent_hub.crypto import directmessage
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.directmessages import routes, store
from agent_hub.orgs.append import Appender
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.community.conftest import unchecked
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.directmessages.conftest import Scene

Json = dict[str, Any]


def open_row(scene: Scene, row: Json, reader: Any) -> Json:
    """The reader opens a listed message with the author's key from the org's log."""
    agents = [agent for listed in scene.agents.values() for agent in listed]
    author = {a.id: a for a in [scene.alice, scene.bob, scene.carol, *agents]}[row["author"]]
    return directmessage.open_message(reader.identity.kem, reader.id, row["message"], author.identity.sig_public())


def frames(recorder: MemoryPublisher, name: str) -> list[tuple[str, Json]]:
    return [(str(i.audience.id), dict(i.data)) for i in recorder.items() if i.frame == name]


def test_send_read_and_reply(scene: Scene, published: MemoryPublisher) -> None:
    message = scene.seal(scene.alice, scene.bob, text="Grüezi Bob")
    response = scene.send(scene.alice, message)
    assert response.status_code == 200, response.text
    sent = response.json()
    message_id = message["header"]["id"]
    assert sent == {
        "id": message_id,
        "org": scene.org.id,
        "thread": message_id,
        "created_at": sent["created_at"],
        "replayed": False,
    }
    # the recipient gets the notification and both persons the content-free frame
    [note] = frames(published, "notification")
    assert note[0] == scene.bob.id
    assert (note[1]["kind"], note[1]["detail"], note[1]["target"]) == (
        "message.direct",
        {"from": scene.alice.id, "message": message_id},
        {"kind": "messages", "org": scene.org.id, "with": scene.alice.id},
    )
    assert note[1]["unread"] == 1
    assert sorted(frames(published, "direct_message")) == sorted(
        [
            (scene.alice.id, {"org": scene.org.id, "id": message_id, "with": scene.bob.id}),
            (scene.bob.id, {"org": scene.org.id, "id": message_id, "with": scene.alice.id}),
        ]
    )
    # Bob reads the conversation and opens the message
    assert scene.bob.client is not None
    page = scene.bob.client.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.alice.id}).json()
    assert (page["unread"], page["next_before"]) == (1, None)
    [row] = page["messages"]
    assert (row["from"], row["author"], row["to"], row["reply_to"], row["read_at"]) == (
        scene.alice.id,
        scene.alice.id,
        scene.bob.id,
        None,
        None,
    )
    assert open_row(scene, row, scene.bob)["text"] == "Grüezi Bob"
    # Bob replies; the thread is Alice's message
    reply = scene.seal(scene.bob, scene.alice, text="Hoi Alice", reply_to=message_id)
    answer = scene.send(scene.bob, reply).json()
    assert (answer["thread"], answer["replayed"]) == (message_id, False)
    page = scene.alice.client.get(  # type: ignore[union-attr]
        "/v1/direct-messages", params={"org": scene.org.id, "with": scene.bob.id}
    ).json()
    assert [m["id"] for m in page["messages"]] == [reply["header"]["id"], message_id]
    assert page["messages"][0]["reply_to"] == message_id
    assert open_row(scene, page["messages"][0], scene.alice)["text"] == "Hoi Alice"
    # the audit holds the sends, without any text
    audit = scene.rows("SELECT actor_id, detail FROM hub.audit WHERE action = 'direct_message.send' ORDER BY seq")
    assert [(str(a), d) for a, d in audit] == [
        (scene.alice.id, {"ct_bytes": len(b64u_decode(message["ct"])), "reply": False}),
        (scene.bob.id, {"ct_bytes": len(b64u_decode(reply["ct"])), "reply": True}),
    ]


def test_conversations_unread_and_read(scene: Scene) -> None:
    for number in range(3):
        scene.hub.clock.advance(1)
        assert scene.send(scene.alice, scene.seal(scene.alice, scene.bob, text=f"Nummer {number}")).status_code == 200
    scene.hub.clock.advance(1)
    last = scene.seal(scene.carol, scene.bob, text="von Carol")
    assert scene.send(scene.carol, last).status_code == 200
    bob = scene.bob.client
    assert bob is not None
    listed = bob.get("/v1/direct-messages/conversations", params={"org": scene.org.id}).json()
    assert (listed["unread"], listed["total"], listed["complete"], listed["next_before"]) == (4, 2, True, None)
    assert [(c["with"], c["unread"], c["messages"]) for c in listed["conversations"]] == [
        (scene.carol.id, 1, 1),
        (scene.alice.id, 3, 3),
    ]
    # paging of the conversations: total counts all of them, before starts after the named conversation
    one = bob.get("/v1/direct-messages/conversations", params={"org": scene.org.id, "limit": "1"}).json()
    assert (len(one["conversations"]), one["total"], one["complete"]) == (1, 2, False)
    assert one["next_before"] == scene.carol.id
    following = {"org": scene.org.id, "limit": "1", "before": one["next_before"]}
    second = bob.get("/v1/direct-messages/conversations", params=following).json()
    assert [c["with"] for c in second["conversations"]] == [scene.alice.id]
    assert (second["total"], second["complete"], second["next_before"], second["unread"]) == (2, True, None, 4)
    past = {"org": scene.org.id, "before": scene.alice.id}
    assert bob.get("/v1/direct-messages/conversations", params=past).json()["conversations"] == []
    # Alice has one conversation; Carol's with Bob is none of hers
    alice_list = scene.alice.client.get(  # type: ignore[union-attr]
        "/v1/direct-messages/conversations", params={"org": scene.org.id}
    ).json()
    assert (alice_list["total"], [c["with"] for c in alice_list["conversations"]]) == (1, [scene.bob.id])
    # paging of one conversation, newest first
    first = bob.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.alice.id, "limit": "2"}).json()
    assert len(first["messages"]) == 2
    assert first["next_before"] == first["messages"][1]["id"]
    assert first["total"] == 3  # the whole conversation, whatever the page
    carol_page = bob.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.carol.id}).json()
    assert carol_page["total"] == 1
    rest = bob.get(
        "/v1/direct-messages",
        params={"org": scene.org.id, "with": scene.alice.id, "before": first["next_before"], "limit": "2"},
    ).json()
    assert (len(rest["messages"]), rest["next_before"]) == (1, None)
    # Bob reads up to the middle message: two marked, one unread
    middle = first["messages"][1]["id"]
    marked = bob.put("/v1/direct-messages/read", json={"org": scene.org.id, "with": scene.alice.id, "until": middle})
    assert marked.json() == {"org": scene.org.id, "with": scene.alice.id, "unread": 1, "marked": 2}
    again = bob.put("/v1/direct-messages/read", json={"org": scene.org.id, "with": scene.alice.id, "until": middle})
    assert again.json()["marked"] == 0
    # the sender cannot mark its own message as read, nor a message of another conversation
    alice = scene.alice.client
    assert alice is not None
    refused = alice.put("/v1/direct-messages/read", json={"org": scene.org.id, "with": scene.bob.id, "until": middle})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    # Alice sees her sent messages with Bob's read time
    sent = alice.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.bob.id}).json()
    assert [m["read_at"] is not None for m in sent["messages"]] == [False, True, True]
    assert sent["unread"] == 0
    # one message by its ID, for each of the two persons
    found = bob.get(f"/v1/direct-messages/{middle}").json()["message"]
    assert found["id"] == middle
    assert found["read_at"] is not None
    assert alice.get(f"/v1/direct-messages/{middle}").status_code == 200


def test_a_third_person_gets_nothing(scene: Scene) -> None:
    message = scene.seal(scene.alice, scene.bob, text="nur für Bob")
    scene.send(scene.alice, message)
    carol = scene.carol.client
    assert carol is not None
    message_id = message["header"]["id"]
    assert carol.get(f"/v1/direct-messages/{message_id}").status_code == 404
    page = carol.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.alice.id}).json()
    assert page["messages"] == []
    listed = carol.get("/v1/direct-messages/conversations", params={"org": scene.org.id}).json()
    assert listed["conversations"] == []
    # even with the stored bytes, Carol has no wrap: the message does not open for her
    [stored] = scene.rows("SELECT header, ct, sig FROM hub.direct_message")
    raw = {"header": stored[0], "ct": b64u_encode(bytes(stored[1])), "sig": b64u_encode(bytes(stored[2]))}
    with pytest.raises(Exception, match="decrypt_failed"):
        directmessage.open_message(scene.carol.identity.kem, scene.carol.id, raw, scene.alice.identity.sig_public())


def test_a_person_outside_the_org_is_refused(scene: Scene) -> None:
    # Dave is no member: he can neither send into the org nor list it
    response = scene.send(scene.dave, scene.seal(scene.dave, scene.bob, readers=[scene.dave, scene.bob]))
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    dave = scene.dave.client
    assert dave is not None
    # reads answer `404 not_found` when refused (rights.require, 03-api.md section 1); the read position is a write
    assert dave.get("/v1/direct-messages/conversations", params={"org": scene.org.id}).status_code == 404
    assert dave.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.bob.id}).status_code == 404
    body = {"org": scene.org.id, "with": scene.bob.id, "until": uuid7()}
    assert dave.put("/v1/direct-messages/read", json=body).status_code == 403
    assert dave.put("/v1/direct-messages/read", json={**body, "org": uuid7()}).status_code == 404
    # and Alice cannot write to Dave, who is no member of her org
    refused = scene.send(scene.alice, scene.seal(scene.alice, scene.dave, readers=[scene.alice, scene.dave]))
    assert (refused.status_code, refused.json()) == (404, {"error": "not_found"})


def test_a_former_member_reads_nothing_of_the_org(scene: Scene) -> None:
    message = scene.seal(scene.alice, scene.bob)
    scene.send(scene.alice, message)
    with scene.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
            (scene.org.id, scene.bob.id),
        )
    assert scene.bob.client is not None
    assert scene.bob.client.get(f"/v1/direct-messages/{message['header']['id']}").status_code == 404


def test_a_device_member_reads_nothing(scene: Scene) -> None:
    """`org:member` of the rights API admits an admin and a member only: a principal whose membership is a device's
    gets no read and no read position, also for a message it is named in."""
    message = scene.seal(scene.alice, scene.bob)
    scene.send(scene.alice, message)
    with scene.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.org_member SET kind = 'device', role = 'device' WHERE org_id = %s AND principal_id = %s",
            (scene.org.id, scene.bob.id),
        )
    bob = scene.bob.client
    assert bob is not None
    assert bob.get(f"/v1/direct-messages/{message['header']['id']}").status_code == 404
    assert bob.get("/v1/direct-messages/conversations", params={"org": scene.org.id}).status_code == 404
    assert bob.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.alice.id}).status_code == 404
    body = {"org": scene.org.id, "with": scene.alice.id, "until": message["header"]["id"]}
    assert (bob.put("/v1/direct-messages/read", json=body).json()) == {"error": "forbidden"}


def test_send_checks_in_order(scene: Scene) -> None:
    alice = scene.alice
    # the author is the request's actor: Alice cannot send as Bob
    assert scene.send(alice, scene.seal(scene.bob, scene.carol)).json() == {"error": "forbidden"}
    # an unknown org
    unknown = scene.seal(alice, scene.bob, org=uuid7())
    assert scene.send(alice, unknown).status_code == 404
    # to herself
    itself = scene.send(alice, scene.seal(alice, alice, readers=[alice, scene.bob]))
    assert (itself.status_code, itself.json()["detail"]) == (400, {"pointers": ["/message/header/to"]})
    # a reply to a message that is not between the two persons
    other = scene.seal(scene.carol, scene.bob)
    scene.send(scene.carol, other)
    stray = scene.send(alice, scene.seal(alice, scene.bob, reply_to=other["header"]["id"]))
    assert stray.json()["detail"] == {"pointers": ["/message/header/reply_to"]}
    missing = scene.send(alice, scene.seal(alice, scene.bob, reply_to=uuid7()))
    assert missing.json()["detail"] == {"pointers": ["/message/header/reply_to"]}
    # readers: Carol added, or Bob left out
    for readers in ([alice, scene.bob, scene.carol], [alice, scene.carol]):
        wrong = scene.send(alice, scene.seal(alice, scene.bob, readers=readers))
        assert (wrong.status_code, wrong.json()) == (
            409,
            {"error": "conflict", "detail": {"reason": "readers_changed", "readers": sorted([alice.id, scene.bob.id])}},
        )
    # a signature that does not match
    forged = scene.seal(alice, scene.bob)
    forged["sig"] = b64u_encode(bytes(64))
    response = scene.send(alice, forged)
    assert (response.status_code, response.json()) == (401, {"error": "signature_invalid"})
    # a header out of form (the contract would refuse it before the hub)
    broken = scene.seal(alice, scene.bob)
    broken["header"] = {**broken["header"], "v": 2}
    with unchecked(scene.hub):
        assert scene.send(alice, broken).json() == {"error": "header_invalid"}
        huge = scene.seal(alice, scene.bob)
        huge["ct"] = "A" * (store.MAX_CT_CHARS + 1)
        assert scene.send(alice, huge).status_code == 413
    assert scene.rows("SELECT count(*) FROM hub.direct_message WHERE sender_id = %s", alice.id) == [(0,)]


def test_an_identical_repeat_is_replayed_and_other_bytes_conflict(scene: Scene, published: MemoryPublisher) -> None:
    message = scene.seal(scene.alice, scene.bob, text="einmal")
    assert scene.send(scene.alice, message).json()["replayed"] is False
    published.clear()
    again = scene.send(scene.alice, message).json()
    assert again["replayed"] is True
    assert published.items() == []
    other = scene.seal(scene.alice, scene.bob, text="anders", message_id=message["header"]["id"])
    assert scene.send(scene.alice, other).json() == {"error": "id_conflict"}
    assert scene.rows("SELECT count(*) FROM hub.notification WHERE kind = 'message.direct'") == [(1,)]


def test_the_message_object_is_checked_before_anything_is_stored_or_looked_up(scene: Scene) -> None:
    """ADR-1050 C4 step 1 (`common.json#/$defs/direct_message`): exactly header, ct and sig; ct base64url of at least
    the AES-GCM tag (16 bytes); sig base64url of 64 bytes - before a stored message under the ID is looked at."""
    alice = scene.alice

    def refused(message: Json) -> Any:
        with unchecked(scene.hub):
            response = scene.send(alice, message)
        return response.status_code, response.json()

    request_invalid = 400, "request_invalid"
    for ct in ("", b64u_encode(bytes(15)), 5, "A" * 21 + "="):
        message = scene.seal(alice, scene.bob)
        status, answer = refused({**message, "ct": ct})
        assert ((status, answer["error"]), answer["detail"]) == (request_invalid, {"pointers": ["/message/ct"]}), ct
    for sig in (b64u_encode(bytes(63)), None):
        status, answer = refused({**scene.seal(alice, scene.bob), "sig": sig})
        assert ((status, answer["error"]), answer["detail"]) == (request_invalid, {"pointers": ["/message/sig"]}), sig
    assert refused({**scene.seal(alice, scene.bob), "extra": 1})[1] == {
        "error": "request_invalid",
        "detail": {"pointers": ["/message"]},
    }
    # a stored message, sent again out of form, is refused as out of form: no replay, no id conflict
    stored = scene.seal(alice, scene.bob, text="einmal")
    assert scene.send(alice, stored).json()["replayed"] is False
    assert refused({**stored, "extra": 1})[0] == 400
    assert refused({**stored, "ct": 5})[1]["detail"] == {"pointers": ["/message/ct"]}
    assert scene.send(alice, stored).json()["replayed"] is True
    assert scene.rows("SELECT count(*) FROM hub.direct_message") == [(1,)]


def test_a_repeat_after_a_change_of_the_members_is_still_replayed(scene: Scene, published: MemoryPublisher) -> None:
    message = scene.seal(scene.alice, scene.bob, text="vor dem Agenten")
    assert scene.send(scene.alice, message).json()["replayed"] is False
    # Bob gets an agent: the reader set of a new message changes, the stored message stays what it was
    bob_agent = own_agent(scene.hub, scene.bob, [scene.org]).actor
    scene.agents[scene.bob.id] = [bob_agent]
    published.clear()
    again = scene.send(scene.alice, message)
    assert (again.status_code, again.json()["replayed"]) == (200, True)
    assert published.items() == []
    # other bytes under the stored ID stay an id conflict, not a changed reader set
    other = scene.seal(scene.alice, scene.bob, text="anders", message_id=message["header"]["id"])
    assert scene.send(scene.alice, other).json() == {"error": "id_conflict"}
    stale = scene.seal(scene.alice, scene.bob, readers=[scene.alice, scene.bob], message_id=message["header"]["id"])
    assert scene.send(scene.alice, stale).json() == {"error": "id_conflict"}
    # a repeat is the author's own: another actor naming the stored ID is refused before it learns anything
    assert scene.send(scene.carol, scene.seal(scene.alice, scene.bob, message_id=message["header"]["id"])).json() == {
        "error": "forbidden"
    }
    assert scene.rows("SELECT count(*) FROM hub.direct_message") == [(1,)]


def test_agents_read_and_send_for_their_person(scene: Scene) -> None:
    bob_agent = own_agent(scene.hub, scene.bob, [scene.org]).actor
    scene.agents[scene.bob.id] = [bob_agent]
    # without the agent's wrap the hub refuses: the reader set changed
    stale = scene.send(scene.alice, scene.seal(scene.alice, scene.bob, readers=[scene.alice, scene.bob]))
    assert stale.json()["detail"]["readers"] == sorted([scene.alice.id, scene.bob.id, bob_agent.id])
    message = scene.seal(scene.alice, scene.bob, text="auch für den Agenten")
    assert scene.send(scene.alice, message).status_code == 200
    assert bob_agent.client is not None
    page = bob_agent.client.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.alice.id}).json()
    assert open_row(scene, page["messages"][0], bob_agent)["text"] == "auch für den Agenten"
    # the agent answers in Bob's name: the sender is Bob, the author the agent
    reply = scene.seal(bob_agent, scene.alice, sender=scene.bob, reply_to=message["header"]["id"], text="Antwort")
    answer = scene.send(bob_agent, reply)
    assert answer.status_code == 200, answer.text
    [row] = scene.rows("SELECT sender_id, author_id FROM hub.direct_message WHERE id = %s", reply["header"]["id"])
    assert (str(row[0]), str(row[1])) == (scene.bob.id, bob_agent.id)
    # an agent cannot sign as its user
    assert scene.send(bob_agent, scene.seal(scene.bob, scene.alice)).json() == {"error": "forbidden"}


def test_the_rate_limit_counts_per_person(scene: Scene) -> None:
    for _ in range(routes.BURST):
        assert scene.send(scene.alice, scene.seal(scene.alice, scene.bob)).status_code == 200
    limited = scene.send(scene.alice, scene.seal(scene.alice, scene.bob))
    assert (limited.status_code, limited.json(), limited.headers["Retry-After"]) == (
        429,
        {"error": "rate_limited"},
        "3",
    )
    # the refused send left nothing: the token is taken after the insert, whose transaction the refusal rolls back
    assert scene.rows("SELECT count(*) FROM hub.direct_message WHERE sender_id = %s", scene.alice.id) == [
        (routes.BURST,)
    ]
    assert scene.rows("SELECT count(*) FROM hub.notification WHERE kind = 'message.direct'") == [(routes.BURST,)]
    assert scene.send(scene.carol, scene.seal(scene.carol, scene.bob)).status_code == 200


def test_query_parameters_are_checked(scene: Scene) -> None:
    bob = scene.bob.client
    assert bob is not None
    with unchecked(scene.hub):
        assert bob.get("/v1/direct-messages/conversations").json() == {"error": "request_invalid"}
        assert bob.get("/v1/direct-messages", params={"org": scene.org.id}).status_code == 400
        before = {"org": scene.org.id, "with": scene.alice.id, "before": "x"}
        assert bob.get("/v1/direct-messages", params=before).status_code == 400
        limit = {"org": scene.org.id, "limit": "0"}
        assert bob.get("/v1/direct-messages/conversations", params=limit).status_code == 400
        wrong = {"org": scene.org.id, "before": "x"}
        assert bob.get("/v1/direct-messages/conversations", params=wrong).status_code == 400
    # a cursor that is no message of the conversation
    cursor = {"org": scene.org.id, "with": scene.alice.id, "before": uuid7()}
    assert bob.get("/v1/direct-messages", params=cursor).status_code == 400
    # a conversation cursor that names no conversation of the caller (Carol and Alice wrote nothing to each other)
    scene.send(scene.alice, scene.seal(scene.alice, scene.bob))
    carol = scene.carol.client
    assert carol is not None
    stray = carol.get("/v1/direct-messages/conversations", params={"org": scene.org.id, "before": scene.alice.id})
    assert (stray.status_code, stray.json()) == (400, {"error": "request_invalid"})
    assert bob.get("/v1/direct-messages/not-a-uuid").status_code == 404


def test_the_hub_stores_no_text(scene: Scene, published: MemoryPublisher) -> None:
    canary = "kanarientext-direkt-9X2Z"
    first = scene.seal(scene.alice, scene.bob, text=canary)
    scene.send(scene.alice, first)
    scene.send(scene.bob, scene.seal(scene.bob, scene.alice, text=canary + " zurück", reply_to=first["header"]["id"]))
    scene.hub.flush_read_log()
    with scene.hub.pool.connection() as connection:
        everything = _every_text_value(connection)
    assert "kanarien" not in everything.lower()
    for item in published.items():
        assert "kanarien" not in json.dumps(item.data, default=str).lower()


def test_rows_are_never_removed_and_read_once(scene: Scene, owner: psycopg.Connection[Any]) -> None:
    message = scene.seal(scene.alice, scene.bob)
    scene.send(scene.alice, message)
    message_id = message["header"]["id"]
    with scene.hub.pool.connection() as connection:
        # the hub's role may not delete at all
        with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
            connection.execute("DELETE FROM hub.direct_message WHERE id = %s", (message_id,))
        for statement in (
            "UPDATE hub.direct_message SET ct_bytes = ct_bytes WHERE id = %s",
            "UPDATE hub.direct_message SET read_at = NULL WHERE id = %s",
        ):
            with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
                connection.execute(statement, (message_id,))
        connection.execute("UPDATE hub.direct_message SET read_at = now() WHERE id = %s", (message_id,))
        with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
            connection.execute("UPDATE hub.direct_message SET read_at = now() WHERE id = %s", (message_id,))
    # and the trigger refuses it also to the owner of the schema
    with pytest.raises(psycopg.errors.RaiseException):
        owner.execute("DELETE FROM hub.direct_message WHERE id = %s", (message_id,))
    with pytest.raises(psycopg.errors.RaiseException):
        owner.execute("TRUNCATE hub.direct_message")


def test_a_concurrent_identical_insert_is_a_repeat(scene: Scene) -> None:
    message = scene.seal(scene.alice, scene.bob)
    with scene.hub.pool.connection() as connection, connection.transaction():
        actor = Appender(scene.alice.id, "user")
        checked = store.check(connection, actor, message, scene.hub.config.platform_root_key)
        first = store.store(connection, checked, scene.hub.clock())
        second = store.store(connection, checked, scene.hub.clock())
    assert (first.replayed, second.replayed, second.id) == (False, True, first.id)


def test_a_send_that_loses_the_race_answers_the_repeat(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    message = scene.seal(scene.alice, scene.bob)
    assert scene.send(scene.alice, message).status_code == 200
    calls: list[int] = []

    def late(*_args: Any) -> store.Sent | None:
        calls.append(1)
        return None  # the route's look misses the concurrent row; the insert finds it

    tokens: list[str] = []
    real_acquire = PostLimiter.acquire

    def counted(self: PostLimiter, key: str) -> int | None:
        tokens.append(key)
        return real_acquire(self, key)

    monkeypatch.setattr(store, "repeat", late)
    monkeypatch.setattr(PostLimiter, "acquire", counted)
    again = scene.send(scene.alice, message)
    assert (again.status_code, again.json()["replayed"], len(calls)) == (200, True, 1)
    assert tokens == []  # a repeat found by the insert takes no token (ADR-1050 C4 step 11)


def test_a_failing_frame_never_fails_the_send(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("fan-out down")

    monkeypatch.setattr(routes, "publish", broken)
    assert scene.send(scene.alice, scene.seal(scene.alice, scene.bob)).status_code == 200


@switched_off
def test_switched_off_the_routes_do_not_exist(scene: Scene) -> None:
    alice = scene.alice.client
    assert alice is not None
    with unchecked(scene.hub):
        assert scene.send(scene.alice, scene.seal(scene.alice, scene.bob)).status_code == 404
        assert alice.get("/v1/direct-messages/conversations", params={"org": scene.org.id}).status_code == 404
        assert alice.get("/v1/direct-messages", params={"org": scene.org.id, "with": scene.bob.id}).status_code == 404
        assert alice.get(f"/v1/direct-messages/{uuid7()}").status_code == 404
        body = {"org": scene.org.id, "with": scene.bob.id, "until": uuid7()}
        assert alice.put("/v1/direct-messages/read", json=body).status_code == 404
    assert scene.hub.anon.get("/v1/config").json()["features"]["direct_messages"] is False


def test_switched_on_the_config_says_so(scene: Scene) -> None:
    assert scene.hub.anon.get("/v1/config").json()["features"]["direct_messages"] is True


def _every_text_value(connection: psycopg.Connection[Any]) -> str:
    tables = connection.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'hub' ORDER BY table_name"
    ).fetchall()
    parts: list[str] = []
    for (table,) in tables:
        rows = connection.execute(
            sql.SQL("SELECT row_to_json(t)::text FROM hub.{} t").format(sql.Identifier(table))
        ).fetchall()
        parts.extend(row[0] for row in rows)
    return "\n".join(parts)
