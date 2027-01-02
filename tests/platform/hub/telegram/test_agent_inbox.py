"""ADR-5556: the messages of the linked Telegram account for the person's agent with full access.

The serving device seals each message to the key of the agent and hands it over (`POST
/v1/device/telegram/{owner}/inbox`); the agent reads its envelopes (`GET /v1/me/telegram/inbox`) and sends a text with
the device request `telegram.message`. The hub carries what it cannot read.

Who passes: the person's active local agent with full access, end to end. Who does not: the person's browser session
(the envelopes open only with the agent's key), an agent of a session, a subagent, another person's agent and a revoked
agent. What the hub does not take: an envelope another device signed, one changed after its signature, one of another
kind, a hand-over of a device that does not serve the channel. A message goes seven days after the hub stored it and
with the revocation of its agent, in the transaction of the revocation. A person without a bot or without a serving
device is answered that (`channel`), never refused."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest

from agent_hub.agents import store as agent_store
from agent_hub.crypto import request as request_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.requests import store as requests_store
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.telegram import inbox, jobs
from tests.platform.hub.agents.support import TestAgent, stored_agent
from tests.platform.hub.agents.test_orchestrator import execute, insert_session, refused
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.telegram.support import NO_CONTRACT, Bot

Json = dict[str, Any]
CANARY = "CANARY-text-of-a-telegram-message"
"""A text of a message: it is in no row, audit detail, notification or answer of the hub."""
MESSAGE = "telegram.message"
PATH = "/v1/me/telegram/inbox"
ROWS = "SELECT agent_id::text, id::text, device_id::text FROM hub.telegram_inbox ORDER BY seq"
AUDITED = "SELECT actor_kind, target_id, detail FROM hub.audit WHERE action = 'telegram.inbox' ORDER BY seq"


def local(bot: Bot) -> TestAgent:
    """An active local agent of the owner: paired from a computer of the person, with full access."""
    return stored_agent(bot.hub, uuid.UUID(bot.user.id))


def of_session(bot: Bot, *, parent: str | None = None) -> TestAgent:
    """An agent of an ordinary session of the owner (with `parent`: of a subagent's session)."""
    _task, session = insert_session(bot.hub, bot.scene.draft, bot.user, bot.device, parent=parent)
    agent = local(bot)
    execute(
        bot.hub,
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        bot.device.id,
        bytes(64),
        agent.agent_id,
    )
    return agent


def entry(text: str | None = CANARY, kind: str = "text") -> Json:
    return {"kind": kind, "text": text, "truncated": False, "chat_id": 555, "user_id": 555, "date": 1795000000}


def sealed(  # noqa: PLR0913 - the parts of one envelope, each of which a test changes
    bot: Bot,
    agent: TestAgent,
    body: Json | None = None,
    *,
    device: Actor | None = None,
    signer: Actor | None = None,
    kind: str = inbox.KIND,
    event: str | None = None,
) -> Json:
    """One inbox envelope of the serving device for `agent`, as the runner seals it."""
    named, event_id = device or bot.device, event or uuid7()
    header: Json = {
        "v": 1,
        "id": event_id,
        "user": str(agent.agent_id),
        "device": named.id,
        "kind": kind,
        "in_reply_to": event_id,
        "seq": 1,
        "final": True,
        "ts": format_time(bot.hub.clock()),
        "enc_alg": request_format.ENC_ALG,
    }
    plaintext = json.dumps(body or entry(), sort_keys=True).encode()
    return request_format.seal_response(header, agent.identity.kem_public(), plaintext, (signer or named).identity.sig)


def hand_over(
    bot: Bot, *messages: tuple[TestAgent, Json], device: Actor | None = None, **options: Any
) -> httpx.Response:
    sent = {
        "session_id": bot.serving_session() or bot.scene.session,
        "messages": [{"agent_id": str(agent.agent_id), "envelope": envelope} for agent, envelope in messages],
    }
    return bot.client(device).post(f"/v1/device/telegram/{bot.user.id}/inbox", json=sent, **options)


def read(bot: Bot, agent: TestAgent, **params: int) -> Json:
    response = agent.client(bot.hub).get(PATH, params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def served(bot: Bot) -> None:
    """The owner has a bot and the scene's device serves its channel."""
    bot.created()
    assert bot.status().status_code == 200


def message(bot: Bot, device: Actor | None = None, *, follows: str = "") -> Json:
    """A `telegram.message` of the owner to the device, signed with the owner's key."""
    target = device or bot.device
    header: Json = {
        "v": 1,
        "id": uuid7(),
        "user": bot.user.id,
        "device": target.id,
        "kind": MESSAGE,
        "follows": follows,
        "ts": format_time(bot.hub.clock()),
        "enc_alg": request_format.ENC_ALG,
    }
    plaintext = json.dumps({"text": CANARY}).encode()
    return request_format.seal_request(header, target.identity.kem_public(), plaintext, bot.user.identity.sig)


# --- the agent with full access receives ------------------------------------------------------------------------------


def test_the_local_agent_with_full_access_receives_what_the_device_sealed(bot: Bot, published: MemoryPublisher) -> None:
    agent = local(bot)
    bot.created()
    status = bot.status()
    assert status.status_code == 200, status.text
    # the hub names the owner's local agents with full access to the device that serves the channel
    assert status.json()["inbox_agents"] == [str(agent.agent_id)]
    assert read(bot, agent) == {
        "messages": [],
        "next": None,
        "channel": {"state": "served", "device_id": bot.device.id},
    }
    first, second = sealed(bot, agent), sealed(bot, agent, entry(None, "voice"))
    published.clear()
    response = hand_over(bot, (agent, first), (agent, second))
    assert response.status_code == 200, response.text
    assert response.json() == {"stored": 2, "known": 0, "dropped": 0}
    page = read(bot, agent)
    assert [item["envelope"] for item in page["messages"]] == [first, second]
    assert [item["id"] for item in page["messages"]] == [first["header"]["id"], second["header"]["id"]]
    assert {item["device_id"] for item in page["messages"]} == {bot.device.id}
    assert page["next"] is None
    # the agent verifies the device's signature and opens the entry with its own key
    device_sig = bot.device.identity.sig_public()
    opened = [
        json.loads(request_format.open_response(agent.identity.kem, item["envelope"], device_sig))
        for item in page["messages"]
    ]
    assert opened == [entry(), entry(None, "voice")]
    # the person is told once, with the agent and the device and no text
    told = bot.rows("SELECT kind, ref FROM hub.notification WHERE recipient_id = %s", bot.user.id)
    assert told == [("agent.account_change", f"agent_act:{agent.agent_id}:telegram_inbox:{bot.device.id}")]
    assert hand_over(bot, (agent, sealed(bot, agent))).json() == {"stored": 1, "known": 0, "dropped": 0}
    assert len(bot.rows("SELECT 1 FROM hub.notification WHERE recipient_id = %s", bot.user.id)) == 1
    assert bot.rows(AUDITED) == [
        ("device", str(agent.agent_id), {"event": "stored", "messages": 2}),
        ("device", str(agent.agent_id), {"event": "stored", "messages": 1}),
    ]


def test_the_hub_stores_and_serves_only_what_it_cannot_read(bot: Bot, published: MemoryPublisher) -> None:
    agent = local(bot)
    served(bot)
    envelope = sealed(bot, agent)
    assert hand_over(bot, (agent, envelope)).status_code == 200
    (stored,) = bot.rows("SELECT envelope FROM hub.telegram_inbox")
    assert json.loads(stored[0]) == envelope
    # no key the hub or anybody but the agent holds opens it: not the person's, not the device's
    device_sig = bot.device.identity.sig_public()
    for other in (bot.user.identity.kem, bot.device.identity.kem):
        with pytest.raises(CryptoError):
            request_format.open_response(other, envelope, device_sig)
    page = agent.client(bot.hub).get(PATH)
    everything = [
        stored[0],
        page.text,
        *(json.dumps(row[0]) for row in bot.rows("SELECT detail FROM hub.audit")),
        *(str(row) for row in bot.rows("SELECT * FROM hub.notification")),
        *(json.dumps(item.data, default=str) for item in published.items()),
    ]
    assert all(CANARY not in text for text in everything)
    assert all("chat_id" not in text for text in everything)


def test_a_page_ends_where_the_next_begins(bot: Bot) -> None:
    agent = local(bot)
    served(bot)
    envelopes = [sealed(bot, agent) for _ in range(3)]
    assert hand_over(bot, *((agent, envelope) for envelope in envelopes)).json()["stored"] == 3
    first = read(bot, agent, limit=2)
    assert [item["envelope"] for item in first["messages"]] == envelopes[:2]
    assert first["next"] == first["messages"][-1]["seq"]
    rest = read(bot, agent, after=first["next"], limit=2)
    assert ([item["envelope"] for item in rest["messages"]], rest["next"]) == (envelopes[2:], None)
    for params in ({"after": "-1"}, {"limit": "0"}, {"limit": "101"}, {"after": "x"}):
        refused(agent.client(bot.hub).get(PATH, params=params, extensions=NO_CONTRACT), 400, "request_invalid")


# --- who does not -----------------------------------------------------------------------------------------------------


def test_nobody_but_the_agent_with_full_access_reads_the_inbox(world: World, fleet: Fleet, bot: Bot) -> None:
    agent = local(bot)
    served(bot)
    assert hand_over(bot, (agent, sealed(bot, agent))).status_code == 200
    # the person's browser session holds no key that opens an envelope
    refused(bot.user.browser.get(PATH, extensions=NO_CONTRACT), 403, "forbidden")
    # an agent of a session and the agent of a subagent's session
    session_agent = of_session(bot)
    refused(session_agent.client(bot.hub).get(PATH, extensions=NO_CONTRACT), 403, "forbidden")
    subagent = of_session(bot, parent=bot.scene.session)
    refused(subagent.client(bot.hub).get(PATH, extensions=NO_CONTRACT), 403, "forbidden")
    # another local agent of the same person reads its own envelopes only, another person's agent its own person's
    assert read(bot, local(bot))["messages"] == []
    other = Bot.build(world, fleet)
    foreign = read(other, local(other))
    assert foreign == {"messages": [], "next": None, "channel": {"state": "no_bot", "device_id": None}}
    # a revoked agent
    with transaction(bot.hub.pool) as connection:
        agent_store.revoke(connection, uuid.UUID(bot.user.id), agent.agent_id, bot.hub.clock())
    refused(agent.client(bot.hub).get(PATH, extensions=NO_CONTRACT), 401, "key_revoked")


def test_a_message_is_stored_only_for_an_active_local_agent_with_full_access(
    world: World, fleet: Fleet, bot: Bot
) -> None:
    agent = local(bot)
    served(bot)
    other = Bot.build(world, fleet)
    revoked = stored_agent(bot.hub, uuid.UUID(bot.user.id), state="revoked")
    strangers = [of_session(bot), of_session(bot, parent=bot.scene.session), local(other), revoked]
    status = bot.status()
    assert status.json()["inbox_agents"] == [str(agent.agent_id)]
    response = hand_over(bot, *((found, sealed(bot, found)) for found in strangers))
    assert response.status_code == 200, response.text
    assert response.json() == {"stored": 0, "known": 0, "dropped": len(strangers)}
    assert bot.rows(ROWS) == []
    assert bot.rows(AUDITED) == []
    assert bot.rows("SELECT 1 FROM hub.notification WHERE recipient_id = %s", bot.user.id) == []


def test_an_envelope_the_hub_cannot_verify_is_not_taken(bot: Bot) -> None:
    agent = local(bot)
    served(bot)
    good = sealed(bot, agent)
    stranger = bot.other_device()
    altered = {**good, "ct": good["ct"][:-4] + ("AAAA" if not good["ct"].endswith("AAAA") else "BBBB")}
    renamed = {**good, "header": {**good["header"], "user": str(local(bot).agent_id)}}
    cases = {
        "signed by another device": sealed(bot, agent, signer=stranger),
        "of another device": sealed(bot, agent, device=stranger),
        "changed after its signature": altered,
        "addressed anew after its signature": renamed,
        "of another kind": sealed(bot, agent, kind="telegram.link"),
    }
    for name, envelope in cases.items():
        response = hand_over(bot, (agent, good), (agent, envelope), extensions=NO_CONTRACT)
        refused(response, 400, "request_invalid")
        assert response.json()["detail"]["pointers"] == ["/messages/1/envelope"], name
    # an envelope sealed for one agent and handed over for another
    refused(hand_over(bot, (local(bot), good), extensions=NO_CONTRACT), 400, "request_invalid")
    assert bot.rows(ROWS) == []  # nothing of a hand-over with such an envelope is stored


def test_a_replayed_envelope_is_stored_once(bot: Bot) -> None:
    agent = local(bot)
    served(bot)
    envelope = sealed(bot, agent)
    assert hand_over(bot, (agent, envelope)).json() == {"stored": 1, "known": 0, "dropped": 0}
    assert hand_over(bot, (agent, envelope)).json() == {"stored": 0, "known": 1, "dropped": 0}
    # the same event sealed again (a device that started anew) is the same message
    again = sealed(bot, agent, event=envelope["header"]["id"])
    assert hand_over(bot, (agent, again)).json() == {"stored": 0, "known": 1, "dropped": 0}
    assert [item["envelope"] for item in read(bot, agent)["messages"]] == [envelope]
    assert len(bot.rows(AUDITED)) == 1


def test_only_the_device_that_serves_the_channel_hands_over(world: World, fleet: Fleet, bot: Bot) -> None:
    agent = local(bot)
    served(bot)
    stranger = bot.other_device()
    envelope = sealed(bot, agent, device=stranger)
    refused(hand_over(bot, (agent, envelope), device=stranger, extensions=NO_CONTRACT), 403, "device_not_assigned")
    other = Bot.build(world, fleet)
    sent = {"session_id": bot.scene.session, "messages": [{"agent_id": str(agent.agent_id), "envelope": envelope}]}
    response = other.client().post(f"/v1/device/telegram/{bot.user.id}/inbox", json=sent, extensions=NO_CONTRACT)
    refused(response, 403, "device_not_assigned")
    assert bot.rows(ROWS) == []


# --- a person without a bot or a serving device -----------------------------------------------------------------------


def test_an_agent_whose_person_has_no_serving_device_is_told_that_and_not_refused(bot: Bot) -> None:
    agent = local(bot)
    assert read(bot, agent)["channel"] == {"state": "no_bot", "device_id": None}
    bot.created()
    assert read(bot, agent)["channel"] == {"state": "served", "device_id": bot.device.id}
    bot.forget()  # no hosted orchestrator: nothing reads the bot
    assert read(bot, agent) == {"messages": [], "next": None, "channel": {"state": "no_device", "device_id": None}}
    # a text for the chats is answered with that state of the account as well: not `forbidden`, and the agent keeps
    # its right (the next read passes)
    for client in (agent.client(bot.hub), bot.user.browser):
        refused(bot.send(message(bot), client, extensions=NO_CONTRACT), 409, "conflict", "no_orchestrator")
    assert read(bot, agent)["channel"]["state"] == "no_device"
    assert bot.rows("SELECT count(*) FROM hub.device_request WHERE kind = %s", MESSAGE) == [(0,)]


# --- a message goes ---------------------------------------------------------------------------------------------------


def test_a_message_goes_seven_days_after_the_hub_stored_it(bot: Bot) -> None:
    agent = local(bot)
    served(bot)
    old = sealed(bot, agent)
    assert hand_over(bot, (agent, old)).status_code == 200
    bot.hub.clock.advance(3600)
    young = sealed(bot, agent)
    assert hand_over(bot, (agent, young)).status_code == 200
    assert inbox.KEEP == timedelta(days=7)
    bot.hub.clock.advance(7 * 24 * 3600 - 3601)
    with transaction(bot.hub.pool) as connection:
        assert inbox.expire(connection, bot.hub.clock()) == 0
    bot.hub.clock.advance(1)
    assert [job.name for job in jobs.JOBS] == ["telegram.inbox_expire"]
    with transaction(bot.hub.pool) as connection:
        assert inbox.expire(connection, bot.hub.clock()) == 1
    assert [item["envelope"] for item in read(bot, agent)["messages"]] == [young]
    assert bot.rows(AUDITED)[-1] == ("hub", str(agent.agent_id), {"event": "expired", "messages": 1})
    # what the removed row was stays without its envelope
    kept = bot.rows("SELECT old_values::text FROM hub.row_history WHERE table_name = 'telegram_inbox'")
    assert len(kept) == 1
    assert old["ct"] not in kept[0][0]


class Stop(Exception):
    """Ends a transaction that is to roll back."""


def test_the_messages_of_an_agent_go_in_the_transaction_of_its_revocation(bot: Bot) -> None:
    agent, stays = local(bot), local(bot)
    served(bot)
    assert hand_over(
        bot, (agent, sealed(bot, agent)), (agent, sealed(bot, agent)), (stays, sealed(bot, stays))
    ).json() == {
        "stored": 3,
        "known": 0,
        "dropped": 0,
    }
    user, held = uuid.UUID(bot.user.id), "SELECT count(*) FROM hub.telegram_inbox WHERE agent_id = %s"
    # a revocation that does not commit removes nothing
    with pytest.raises(Stop), transaction(bot.hub.pool) as connection:
        agent_store.revoke(connection, user, agent.agent_id, bot.hub.clock())
        assert connection.execute(held, (agent.agent_id,)).fetchone() == (0,)
        raise Stop
    assert bot.rows(held, agent.agent_id) == [(2,)]
    with transaction(bot.hub.pool) as connection:
        agent_store.revoke(connection, user, agent.agent_id, bot.hub.clock())
    assert bot.rows(held, agent.agent_id) == [(0,)]
    assert bot.rows(held, stays.agent_id) == [(1,)]
    assert bot.rows(AUDITED)[-1] == ("user", str(agent.agent_id), {"event": "revoked", "messages": 2})
    # the device that still seals for the revoked agent stores nothing, and the hub names it no longer
    assert hand_over(bot, (agent, sealed(bot, agent))).json() == {"stored": 0, "known": 0, "dropped": 1}
    assert bot.status(refused=1).json()["inbox_agents"] == [str(stays.agent_id)]


# --- the agent with full access sends ---------------------------------------------------------------------------------


def test_the_person_and_its_agent_with_full_access_send_a_text_to_the_serving_device(bot: Bot) -> None:
    agent = local(bot)
    served(bot)
    assert MESSAGE in requests_store.FULL_ACCESS_KINDS
    own = message(bot)
    assert bot.send(own).status_code == 200
    by_agent = message(bot)
    response = bot.send(by_agent, agent.client(bot.hub))
    assert response.status_code == 200, response.text
    stored = "SELECT user_id::text, kind, slot::text, state FROM hub.device_request WHERE id = %s"
    # each message is a root of its own: the second ends no first
    for envelope in (own, by_agent):
        request_id = envelope["header"]["id"]
        assert bot.rows(stored, request_id) == [(bot.user.id, MESSAGE, request_id, "pending")]
        assert bot.client().get(f"/v1/device/requests/{request_id}").json() == {"envelope": envelope}
    # the same request again is a repetition, another content under its ID a conflict
    assert bot.send(by_agent, agent.client(bot.hub)).json()["replayed"] is True
    changed = {**by_agent, "ct": by_agent["ct"][:-4] + "AAAA"}
    assert bot.send(changed, agent.client(bot.hub), extensions=NO_CONTRACT).status_code in (400, 401, 409)
    assert bot.rows("SELECT count(*) FROM hub.device_request WHERE kind = %s", MESSAGE) == [(2,)]
    # a follow-up has no meaning for the kind
    follow = message(bot, follows=own["header"]["id"])
    assert bot.send(follow, extensions=NO_CONTRACT).status_code == 400
    # the text of a request is in no audit row
    assert all(CANARY not in json.dumps(row[0]) for row in bot.rows("SELECT detail FROM hub.audit"))


def test_no_other_agent_sends_a_text(world: World, fleet: Fleet, bot: Bot) -> None:
    served(bot)
    count = "SELECT count(*) FROM hub.device_request WHERE kind = %s"
    # an agent of a session and a subagent's, each with an envelope the person's key signed
    for agent in (of_session(bot), of_session(bot, parent=bot.scene.session)):
        refused(bot.send(message(bot), agent.client(bot.hub), extensions=NO_CONTRACT), 403, "forbidden")
    # a revoked agent
    revoked = stored_agent(bot.hub, uuid.UUID(bot.user.id), state="revoked")
    assert bot.send(message(bot), revoked.client(bot.hub), extensions=NO_CONTRACT).status_code == 401
    # another person's agent cannot address this person's device, with whatever envelope
    other = Bot.build(world, fleet)
    foreign = local(other)
    refused(
        other.send(message(other, bot.device), foreign.client(other.hub), extensions=NO_CONTRACT),
        403,
        "device_not_assigned",
    )
    assert bot.send(message(bot), foreign.client(other.hub), extensions=NO_CONTRACT).status_code in (401, 403)
    assert bot.rows(count, MESSAGE) == [(0,)]
    # only the device that serves the channel takes it
    refused(bot.send(message(bot, bot.other_device()), extensions=NO_CONTRACT), 403, "device_not_assigned")
    assert bot.rows(count, MESSAGE) == [(0,)]


def test_an_agent_revoked_before_the_row_is_written_sends_nothing(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    """The decision is taken in the transaction that stores the request, not when the request was admitted."""
    from tests.platform.hub.agents.support import revoke_after_gate  # noqa: PLC0415 - only this test needs it

    agent = local(bot)
    served(bot)
    revoked = revoke_after_gate(monkeypatch)
    refused(bot.send(message(bot), agent.client(bot.hub), extensions=NO_CONTRACT), 401, "key_revoked")
    assert revoked == [agent.agent_id]
    assert bot.rows("SELECT count(*) FROM hub.device_request WHERE kind = %s", MESSAGE) == [(0,)]
