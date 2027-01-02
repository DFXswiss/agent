"""ADR-5556 on the device, from end to end: a message of the linked account reaches the owner's local agent with full
access through the real poller, and the agent's `telegram.message` reaches the linked chat through the real request
service.

As `test_inbound`: the poller runs for real (`bridge.poll_once`) against the Bot API double through the runner's own
Telegram client, the store is a real PostgreSQL, the logs are verified by the device, and the hub double checks every
body against its contract (`support.TelegramHub`). The sender matrix and the inbox rules without a store are in
`test_agent_messages`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest

from agent_runner.crypto import request as request_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log import vectors as v
from agent_runner.requests.service import RequestClosed, RequestService, service_for
from agent_runner.telegram import agentinbox, bridge, inbound, outbox

from ..credentials.kit import ALICE, BOB, DEVICE, pid, seal_request
from ..reconcile.rig import World
from ..settle import until
from . import support
from .support import BOB_ORG, CHAT, MAIN, ORG, SECOND_CHAT, SECOND_USER, USER, Rig, bot_body, bot_of, guest, run
from .test_files import PNG, photo
from .test_forwarded import DATE, own, poll, ready
from .test_voice import AUDIO, voice

AGENT, SECOND, BOB_AGENT = "alice/agent", "alice/agent2", "bob/agent"
CANARY = "canary-7f3e the text of the message"
Json = dict[str, Any]
Step = Callable[[World], object]
PLAIN = support.world


def agent(label: str = AGENT, access: str | None = "full", owner: str = "alice", gen: int = 1) -> Step:
    """The private organization of `owner` names the agent `label` with the kind of access `access`."""
    org = ORG if owner == "alice" else BOB_ORG
    return lambda found: found.orgs[org].log.agent_add(owner, label, owner, gen, alongside=True, access=access)


def removed(label: str = AGENT) -> Step:
    return lambda found: found.orgs[ORG].log.add("remove", "alice", subject=pid(label))


def world_of(monkeypatch: pytest.MonkeyPatch, *steps: Step) -> None:
    """The world of the rig (`support.world`) with `steps` applied to its logs."""

    def build() -> World:
        found = PLAIN()
        for step in steps:
            step(found)
        return found

    monkeypatch.setattr(support, "world", build)


def opened(rig: Rig, envelope: Json, label: str = AGENT) -> tuple[Json, Json]:
    header = request_format.verify_response(envelope, rig.hub.device_public)
    plain = request_format.open_response(v.identity(label).kem, envelope, rig.hub.device_public)
    return cast(Json, header), cast(Json, parse_json(plain))


def inbox(rig: Rig, label: str = AGENT) -> list[Json]:
    """The entries the hub took for the agent, opened with the agent's own key, in order."""
    return [opened(rig, envelope, label)[1] for _owner, found, envelope in rig.hub.inbox if found == pid(label)]


# --- receiving -------------------------------------------------------------------------------------------------------


def test_a_message_of_the_linked_account_reaches_the_agent_with_full_access(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The text goes to the orchestrator as before and, sealed to the agent's own key, to the hub's inbox route; the
    hub, the log and the orchestrator's hand-over see no other copy."""
    world_of(monkeypatch, agent())

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [own(1, CANARY)]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, CANARY)]  # the orchestrator's hand-over is as it was
        [(owner, found, envelope)] = rig.hub.inbox
        assert (owner, found, rig.hub.inbox_sessions) == (ALICE, pid(AGENT), [MAIN])
        header, plain = opened(rig, envelope)
        event = inbound.prompt_id(bot_of(), own(1, CANARY))
        assert (header["id"], header["in_reply_to"], header["user"], header["device"]) == (
            event,
            event,
            pid(AGENT),
            pid(DEVICE),
        )
        assert (header["kind"], header["seq"], header["final"]) == (agentinbox.KIND, 1, True)
        assert plain == {
            "kind": "text",
            "text": CANARY,
            "truncated": False,
            "chat_id": CHAT,
            "user_id": USER,
            "date": DATE,
        }
        for other in ("alice", DEVICE, "bob"):  # only the agent's own key opens it
            with pytest.raises(CryptoError):
                opened(rig, envelope, other)
        assert "canary" not in str(envelope)
        assert "canary" not in rig.env.log()
        assert f"inbox_stored owner={ALICE} stored=1 known=0 dropped=0" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_voice_message_and_a_file_leave_an_entry_of_their_kind(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry is written for every kind, so the agent learns that something came: a voice message without a text
    (the device holds no transcript), a picture with its caption; their content is not carried."""
    world_of(monkeypatch, agent())

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files.update({"v1": AUDIO, "p1": PNG})
        rig.bot.updates = [
            voice(1, size=len(AUDIO)),
            photo(2, ("p1", len(PNG)), caption="the caption"),
            photo(3, ("p1", len(PNG))),
        ]
        assert await poll(rig) == 0.0
        assert (len(delivery.env.voices), len(delivery.env.files)) == (1, 2)
        assert [(item["kind"], item["text"]) for item in inbox(rig)] == [
            ("voice", None),
            ("file", "the caption"),
            ("file", None),
        ]
        sealed = str([envelope for _owner, _agent, envelope in rig.hub.inbox])
        assert AUDIO.hex() not in sealed
        assert "the caption" not in sealed
        assert "the caption" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    "steps",
    [
        (agent(access="session"),),
        (agent(access=None),),
        (agent(), removed()),
        (agent(BOB_AGENT, owner="bob"),),
        (),
    ],
    ids=["session", "no_kind", "revoked", "other_person", "no_agent"],
)
def test_an_agent_the_device_does_not_prove_gets_no_message(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, steps: tuple[Step, ...]
) -> None:
    """The device seals only to the agents its own verified log proves to be agents with full access of the owner:
    without one nothing leaves the device. The orchestrator's hand-over is untouched."""
    world_of(monkeypatch, *steps)

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [own(1, CANARY)]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, CANARY)]
        assert (rig.hub.inbox, rig.hub.inbox_sessions) == ([], [])

    run(store_dsn, monkeypatch, body)


def test_only_the_agents_with_full_access_among_several_get_the_message(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world_of(monkeypatch, agent(), agent(SECOND, "session", gen=2), agent(BOB_AGENT, owner="bob"))

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.updates = [own(1, CANARY)]
        assert await poll(rig) == 0.0
        assert [(owner, found) for owner, found, _envelope in rig.hub.inbox] == [(ALICE, pid(AGENT))]

    run(store_dsn, monkeypatch, body)


def test_the_hub_decides_again_when_it_stores(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub no longer holds the agent as a local agent with full access (revoked there, the device's log not yet
    at that entry): the message is dropped and counted, and the device does not send it again."""
    world_of(monkeypatch, agent())

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.hub.inbox_local = set()
        rig.bot.updates = [own(1, CANARY)]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, CANARY)]
        assert (rig.hub.inbox, rig.hub.inbox_sessions) == ([], [MAIN])
        assert f"inbox_stored owner={ALICE} stored=0 known=0 dropped=1" in rig.env.log()
        rig.bot.updates = [own(2, "second")]
        assert await poll(rig) == 0.0
        assert len(rig.hub.inbox_sessions) == 2  # only the new message went out

    run(store_dsn, monkeypatch, body)


def test_a_hub_that_cannot_be_reached_gets_the_message_later(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """No answer of the hub is no refusal: the sealed message waits and goes out with the next one; a decision of the
    hub drops it, and the orchestrator's hand-over never waits for either."""
    world_of(monkeypatch, agent())

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await poll(rig)  # the hub took the status: no status goes out with the passes below
        rig.hub.inbox_refusals = [(503, {"error": "unavailable"})]
        rig.bot.updates = [own(1, "first")]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "first")]
        assert rig.hub.inbox == []
        assert f"inbox_unreachable owner={ALICE} waiting=1 code=unavailable" in rig.env.log()
        assert "inbox_refused" not in rig.env.log()
        rig.hub.inbox_refusals = [(0, {})]  # an answer that does not verify
        rig.bot.updates = [own(2, "second")]
        assert await poll(rig) == 0.0
        assert rig.hub.inbox == []
        rig.bot.updates = [own(3, "third")]
        assert await poll(rig) == 0.0
        assert [item["text"] for item in inbox(rig)] == ["first", "second", "third"]
        rig.hub.inbox_refusals = [(403, {"error": "device_not_assigned"})]
        rig.bot.updates = [own(4, "fourth")]
        assert await poll(rig) == 0.0
        assert f"inbox_refused owner={ALICE} code=device_not_assigned count=1" in rig.env.log()
        rig.bot.updates = [own(5, "fifth")]
        assert await poll(rig) == 0.0
        assert [item["text"] for item in inbox(rig)] == ["first", "second", "third", "fifth"]
        assert [text for _session, text in delivery.env.handed] == ["first", "second", "third", "fourth", "fifth"]

    run(store_dsn, monkeypatch, body)


# --- sending ---------------------------------------------------------------------------------------------------------


async def serving(rig: Rig, accounts: list[Json] | None = None) -> RequestService:
    """This device serves the owner's channel: the record, the session, the bridge's row, the hub's taken status."""
    await rig.record(bot_body(accounts=accounts))
    await rig.session()
    assert await bridge.targets(rig.context) == [ALICE]
    await rig.served()
    service = service_for(rig.context)
    assert service is not None
    return service


async def sent(rig: Rig, service: RequestService, label: str = "alice", text: str = CANARY) -> list[Json]:
    """The answers to a `telegram.message` signed by `label`, opened with its key."""
    request_id = rig.hub.add_request(seal_request(outbox.KIND, {"text": text}, user=label))
    await service.process(request_id)
    await until(lambda: rig.hub.stored_requests[request_id].closed, "the request is answered")
    return rig.hub.bodies(request_id, user=label)


def test_the_person_and_its_agent_with_full_access_write_to_the_linked_chats(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world_of(monkeypatch, agent())
    two = [
        {"user_id": USER, "chat_id": CHAT, "linked_at": support.LINKED_AT},
        {"user_id": SECOND_USER, "chat_id": SECOND_CHAT, "linked_at": support.LINKED_AT},
    ]

    async def body(rig: Rig) -> None:
        service = await serving(rig, two)
        assert await sent(rig, service) == [{"step": "sent", "chats": 2, "failed": 0}]
        assert rig.bot.sent == [(CHAT, CANARY), (SECOND_CHAT, CANARY)]
        assert await sent(rig, service, AGENT) == [{"step": "sent", "chats": 2, "failed": 0}]
        assert rig.bot.sent[2:] == [(CHAT, CANARY), (SECOND_CHAT, CANARY)]
        assert "canary" not in rig.env.log()
        assert rig.env.log().count(f"message sent owner={ALICE}") == 2

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("access", ["session", None], ids=["session", "no_kind"])
def test_an_agent_without_full_access_writes_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, access: str | None
) -> None:
    world_of(monkeypatch, agent(access=access))

    async def body(rig: Rig) -> None:
        service = await serving(rig)
        assert await sent(rig, service, AGENT) == [{"step": "failed", "code": "forbidden"}]
        assert rig.bot.sent == []
        assert f"message refused owner={ALICE}" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_revoked_agent_is_not_even_answered(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The request service takes no request of an agent its verified log shows removed."""
    world_of(monkeypatch, agent(), removed())

    async def body(rig: Rig) -> None:
        service = await serving(rig)
        request_id = rig.hub.add_request(seal_request(outbox.KIND, {"text": CANARY}, user=AGENT))
        await service.process(request_id)
        assert request_id not in service.flows
        assert rig.hub.stored_requests[request_id].responses == []
        assert rig.bot.sent == []
        assert "key_unknown" in [item.get("detail", {}).get("code") for item in await rig.env.audits()]

    run(store_dsn, monkeypatch, body)


def test_the_agent_of_another_person_never_reaches_the_persons_chats(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request acts for the person of the agent that signed it: another person's agent with full access writes to
    its own person's channel or to none."""
    world_of(monkeypatch, agent(), agent(BOB_AGENT, owner="bob"))

    async def body(rig: Rig) -> None:
        service = await serving(rig)
        assert await sent(rig, service, BOB_AGENT) == [{"step": "failed", "code": "credential_missing"}]
        assert rig.bot.sent == []
        assert f"message failed owner={BOB} " in rig.env.log()

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("code", "answer"),
    [
        ("key_revoked", "forbidden"),
        ("forbidden", "forbidden"),
        ("hub_unreachable", "upstream_unreachable"),
        ("unavailable", "upstream_unreachable"),
    ],
)
def test_the_hub_is_asked_once_more_before_the_send_of_an_agent(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, code: str, answer: str
) -> None:
    """An agent revoked since the device fetched the request sends nothing; a hub that gives no answer is reported as
    unreachable, never as a refusal, and nothing is sent either."""
    world_of(monkeypatch, agent())

    async def body(rig: Rig) -> None:
        service = await serving(rig)
        asked: list[str] = []

        async def confirm(request_id: str) -> None:
            asked.append(request_id)
            raise RequestClosed(code)

        monkeypatch.setattr(service, "confirm", confirm)
        assert await sent(rig, service, AGENT) == [{"step": "failed", "code": answer}]
        assert (rig.bot.sent, len(asked)) == ([], 1)
        assert ("message refused" in rig.env.log()) is False
        assert await sent(rig, service) == [{"step": "sent", "chats": 1, "failed": 0}]  # the person is not asked about
        assert len(asked) == 1

    run(store_dsn, monkeypatch, body)


def test_a_device_that_does_not_serve_the_channel_sends_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world_of(monkeypatch, agent())

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        assert await bridge.targets(rig.context) == [ALICE]  # the row exists, the hub took no status yet
        service = service_for(rig.context)
        assert service is not None
        assert await sent(rig, service, AGENT) == [{"step": "failed", "code": "credential_missing"}]
        assert await sent(rig, service) == [{"step": "failed", "code": "credential_missing"}]
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_telegram_decides_the_answer_of_a_send(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    world_of(monkeypatch, agent())

    async def body(rig: Rig) -> None:
        service = await serving(rig)
        rig.bot.scripted["sendMessage"] = [support.refusal(403, "Forbidden: bot was blocked by the user")]
        assert await sent(rig, service, AGENT) == [{"step": "failed", "code": "upstream_error"}]
        rig.bot.scripted["sendMessage"] = ["unreachable"]
        assert await sent(rig, service, AGENT) == [{"step": "failed", "code": "upstream_unreachable"}]
        assert rig.bot.sent == []
        assert await sent(rig, service, AGENT, "**bold** and `code`") == [{"step": "sent", "chats": 1, "failed": 0}]
        assert rig.bot.modes == ["HTML"]  # rendered as the mirror's messages

    run(store_dsn, monkeypatch, body)
