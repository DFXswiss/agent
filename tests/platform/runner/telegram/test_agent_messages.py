"""ADR-5556 on the device, without a store: who may send a text through the owner's bot (`telegram.outbox`) and to whom
an incoming message is sealed (`telegram.agentinbox`).

The logs are built and verified here (`crypto.log.vectors`), so "an agent with full access" is what the device itself
proves (`requests.service.full_agent_of`); the store, the record and the Bot API are replaced by what this module sets.
The paths through the real request service, the real poller and a real PostgreSQL are in
`test_agent_messages_store`.
"""

from __future__ import annotations

import asyncio
import functools
import io
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.crypto import request as request_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log import verify
from agent_runner.orgs.book import OrgBook
from agent_runner.requests.service import RequestClosed, full_agent_of
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.telegram import agentinbox, bot, mirror, outbox, store
from agent_runner.telegram.bot import Account, Bot
from agent_runner.telegram.client import TelegramError
from agent_runner.telegram.forms import INBOX_MAX_TEXT, MESSAGE_MAX_TEXT

from ..reconcile.rig import DEVICE, device_keys

pid = v.pid
OLGA, ZOE = pid("olga"), pid("zoe")
AGENT, SECOND, ZOE_AGENT = pid("olga/bot"), pid("olga/bot2"), pid("zoe/bot")
HOME, ZOE_HOME = pid("olga/home"), pid("zoe/home")
REQUEST = "0192f3a4-0000-7000-8000-0000000000f1"
EVENT = "0192f3a4-0000-7000-8000-0000000000e1"
SESSION = "0192f3a4-0000-7000-8000-0000000000a1"
CANARY = "canary-7f3e the text of the message"
CHAT, SECOND_CHAT = 5001, 5002
LINKED = "2026-11-21T12:00:00.000Z"
WALL = 1795000000.0
Json = dict[str, Any]


def synced(test: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    """An async test run to its end in a loop of its own (pytest takes the fixtures of `test`'s signature)."""

    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return run


@dataclass
class Book:
    """The part of `orgs.book.OrgBook` the decisions read: the verified logs of the organizations the device acts
    in."""

    logs: dict[str, verify.VerifiedLog] = field(default_factory=dict)

    def acting_orgs(self) -> list[str]:
        return sorted(self.logs)

    def log(self, org: str) -> verify.VerifiedLog | None:
        return self.logs.get(org)

    async def ensure_loaded(self, _conn: object) -> None:
        return None

    def put(self, log: v.LogBuilder, founder: str) -> Book:
        self.logs[log.org] = verify.verify_log(log.entries, v.sig_pk(founder))
        return self


def home(
    org: str = HOME, owner: str = "olga", agents: tuple[tuple[str, str | None], ...] = (("olga/bot", "full"),)
) -> v.LogBuilder:
    """The private organization of `owner` whose log names each agent with its kind of access (None: none proven)."""
    log = v.LogBuilder(org=org)
    log.genesis(owner, default_wg=pid(org + "/wg"), private=True)
    for generation, (agent, access) in enumerate(agents, start=1):
        log.agent_add(owner, agent, owner, generation, alongside=True, access=access)
    return log


def revoked() -> v.LogBuilder:
    log = home()
    log.add("remove", "olga", subject=AGENT)
    return log


def limited() -> v.LogBuilder:
    log = home()
    log.add("agent_access", "olga", subject=AGENT, access="session")
    return log


def context() -> Any:
    identity = SimpleNamespace(device=SimpleNamespace(device_id=pid(DEVICE)), keys=device_keys())
    return SimpleNamespace(identity=identity, log=io.StringIO(), pool=None)


@asynccontextmanager
async def no_session(_pool: object) -> AsyncIterator[None]:
    yield None


# --- telegram.message: who may send ---------------------------------------------------------------------------------


@dataclass
class Flow:
    """What the handler reads of `requests.service.Flow`; `full_agent` decides as the service does, from verified
    logs."""

    book: Book
    requester: str = AGENT
    user: str = OLGA
    person: bool = False
    body: Json = field(default_factory=lambda: {"text": CANARY})
    closed: str | None = None
    """The code the hub ended the request with, or the code of a hub that gave no answer (None: still served)."""
    id: str = REQUEST
    context: Any = field(default_factory=context)
    answers: list[Json] = field(default_factory=list)
    asked: int = 0

    def full_agent(self) -> bool:
        return full_agent_of(cast(OrgBook, self.book), self.requester, self.user)

    async def confirm(self) -> None:
        self.asked += 1
        if self.closed is not None:
            raise RequestClosed(self.closed)

    async def respond(self, body: Json, *, final: bool = False) -> None:
        assert final
        self.answers.append(dict(body))


@dataclass
class Channel:
    """The owner's channel as this device holds it: the bridge's row, the opened record and the Bot API."""

    poll: Any = field(default_factory=lambda: SimpleNamespace(served=True, confirmed_version=3, record_id="r1"))
    bot: Bot = field(
        default_factory=lambda: Bot(version=3, bot_id=1, accounts=(Account(1, CHAT, LINKED),), record_id="r1")
    )
    unavailable: str | None = None
    errors: dict[int, TelegramError] = field(default_factory=dict)
    sent: list[tuple[int, str]] = field(default_factory=list)
    opened: int = 0


@pytest.fixture
def channel(monkeypatch: pytest.MonkeyPatch) -> Channel:
    found = Channel()

    async def poll(_conn: object, _owner: str) -> Any:
        return found.poll

    @asynccontextmanager
    async def opened(_context: object, _owner: str) -> AsyncIterator[tuple[Bot, object]]:
        found.opened += 1
        if found.unavailable is not None:
            raise CredentialUnavailable(found.unavailable)
        yield found.bot, object()

    async def deliver(_context: object, _owner: str, _client: object, chat_id: int, part: Any) -> None:
        if chat_id in found.errors:
            raise found.errors[chat_id]
        found.sent.append((chat_id, part.plain))

    monkeypatch.setattr(outbox, "session", no_session)
    monkeypatch.setattr(store, "poll", poll)
    monkeypatch.setattr(bot, "opened", opened)
    monkeypatch.setattr(mirror, "_deliver", deliver)
    return found


async def handled(flow: Flow) -> tuple[list[Json], str]:
    await outbox.handle(flow)
    return flow.answers, flow.context.log.getvalue()


SENT = [{"step": "sent", "chats": 1, "failed": 0}]


def failed(code: str) -> list[Json]:
    return [{"step": "failed", "code": code}]


@synced
async def test_the_person_and_its_agent_with_full_access_send_to_every_linked_chat(channel: Channel) -> None:
    book = Book().put(home(), "olga")
    answers, log = await handled(Flow(book, requester=OLGA, person=True))
    assert answers == SENT
    assert channel.sent == [(CHAT, CANARY)]
    assert CANARY not in log
    flow = Flow(book)
    answers, log = await handled(flow)
    assert answers == SENT
    assert channel.sent == [(CHAT, CANARY)] * 2
    assert flow.asked == 1  # the hub is asked once more before the send of an agent's request
    assert f"message sent owner={OLGA} request_id={REQUEST} chats=1 failed=0" in log
    assert CANARY not in log
    channel.bot = Bot(3, 1, (Account(1, CHAT, LINKED), Account(2, SECOND_CHAT, LINKED)), record_id="r1")
    assert (await handled(Flow(book)))[0] == [{"step": "sent", "chats": 2, "failed": 0}]
    assert channel.sent[2:] == [(CHAT, CANARY), (SECOND_CHAT, CANARY)]


@synced
async def test_the_persons_own_request_asks_the_hub_nothing(channel: Channel) -> None:
    flow = Flow(Book().put(home(), "olga"), requester=OLGA, person=True, closed="hub_unreachable")
    assert (await handled(flow))[0] == SENT
    assert flow.asked == 0


@pytest.mark.parametrize(
    "book",
    [
        Book().put(home(agents=(("olga/bot", "session"),)), "olga"),  # an agent of a session
        Book().put(home(agents=(("olga/bot", None),)), "olga"),  # an agent whose log proves no kind of access
        Book().put(revoked(), "olga"),  # a revoked agent
        Book().put(limited(), "olga"),  # an agent taken back to the limits of a session
        Book().put(home(ZOE_HOME, "zoe", (("zoe/bot", "full"),)), "zoe"),  # no log of the person names the agent
        Book(),
    ],
    ids=["session", "no_kind", "revoked", "limited", "unknown_here", "no_log"],
)
@synced
async def test_any_other_agent_sends_nothing(channel: Channel, book: Book) -> None:
    flow = Flow(book)
    answers, log = await handled(flow)
    assert answers == failed("forbidden")
    assert (channel.sent, channel.opened, flow.asked) == ([], 0, 0)  # the record is not even opened
    assert f"message refused owner={OLGA} request_id={REQUEST}" in log
    assert CANARY not in log


@synced
async def test_the_agent_of_another_person_sends_nothing(channel: Channel) -> None:
    book = Book().put(home(), "olga").put(home(ZOE_HOME, "zoe", (("zoe/bot", "full"),)), "zoe")
    assert (await handled(Flow(book, requester=ZOE_AGENT)))[0] == failed("forbidden")
    assert (await handled(Flow(book, requester=AGENT, user=ZOE)))[0] == failed("forbidden")
    assert (await handled(Flow(book, requester=OLGA)))[0] == failed("forbidden")  # a person is no agent
    assert (channel.sent, channel.opened) == ([], 0)
    assert (await handled(Flow(book, requester=ZOE_AGENT, user=ZOE)))[0] == SENT  # its own person's channel


@pytest.mark.parametrize("code", ["key_revoked", "forbidden", "not_found", "state_conflict"])
@synced
async def test_a_request_the_hub_no_longer_serves_sends_nothing(channel: Channel, code: str) -> None:
    """The agent was revoked after the device fetched the request: the hub's answer ends it."""
    flow = Flow(Book().put(home(), "olga"), closed=code)
    assert (await handled(flow))[0] == failed("forbidden")
    assert (channel.sent, flow.asked) == ([], 1)


@pytest.mark.parametrize("code", ["hub_unreachable", "unavailable", "rate_limited", "backup_unhealthy"])
@synced
async def test_a_hub_that_gives_no_answer_is_reported_as_unreachable_never_as_a_refusal(
    channel: Channel, code: str
) -> None:
    flow = Flow(Book().put(home(), "olga"), closed=code)
    answers, log = await handled(flow)
    assert answers == failed("upstream_unreachable")
    assert channel.sent == []
    assert "message refused" not in log


@synced
async def test_without_a_served_channel_the_answer_is_a_missing_credential(channel: Channel) -> None:
    book = Book().put(home(), "olga")
    channel.poll = None  # this device has no row of the owner
    assert (await handled(Flow(book)))[0] == failed("credential_missing")
    channel.poll = SimpleNamespace(served=False, confirmed_version=3, record_id="r1")
    assert (await handled(Flow(book)))[0] == failed("credential_missing")
    assert channel.opened == 0
    channel.poll = SimpleNamespace(served=True, confirmed_version=2, record_id="r1")  # `getMe` confirmed another one
    assert (await handled(Flow(book)))[0] == failed("credential_missing")
    channel.poll = SimpleNamespace(served=True, confirmed_version=3, record_id="r0")
    assert (await handled(Flow(book)))[0] == failed("credential_missing")
    channel.poll = SimpleNamespace(served=True, confirmed_version=3, record_id="r1")
    channel.bot = Bot(version=3, bot_id=1, accounts=(), record_id="r1")  # no linked chat
    assert (await handled(Flow(book)))[0] == failed("credential_missing")
    channel.unavailable = "key_missing"
    assert (await handled(Flow(book)))[0] == failed("credential_missing")
    assert channel.sent == []


@pytest.mark.parametrize(
    "body",
    [{}, {"text": ""}, {"text": 7}, {"text": "x" * (MESSAGE_MAX_TEXT + 1)}, {"text": "x", "chat_id": CHAT}],
    ids=["empty", "no_text", "number", "too_long", "names_a_chat"],
)
@synced
async def test_a_body_outside_the_contract_sends_nothing(channel: Channel, body: Json) -> None:
    flow = Flow(Book().put(home(), "olga"), body=body)
    assert (await handled(flow))[0] == failed("upstream_error")
    assert (channel.sent, channel.opened) == ([], 0)


@synced
async def test_the_answer_counts_the_chats_and_tells_an_unreachable_telegram_from_a_refusal(channel: Channel) -> None:
    book = Book().put(home(), "olga")
    channel.bot = Bot(3, 1, (Account(1, CHAT, LINKED), Account(2, SECOND_CHAT, LINKED)), record_id="r1")
    channel.errors = {CHAT: TelegramError("forbidden")}
    answers, log = await handled(Flow(book))
    assert answers == [{"step": "sent", "chats": 1, "failed": 1}]
    assert channel.sent == [(SECOND_CHAT, CANARY)]
    assert f"message chat_failed owner={OLGA} kind=forbidden" in log
    channel.errors = {CHAT: TelegramError("forbidden"), SECOND_CHAT: TelegramError("unreachable")}
    assert (await handled(Flow(book)))[0] == failed("upstream_error")
    for kind in ("unreachable", "rate_limited", "server"):
        channel.errors = dict.fromkeys((CHAT, SECOND_CHAT), TelegramError(kind))
        assert (await handled(Flow(book)))[0] == failed("upstream_unreachable")
    channel.errors = {CHAT: TelegramError("unauthorized")}  # the token is refused: no further chat is tried
    assert (await handled(Flow(book)))[0] == failed("upstream_error")
    assert channel.sent == [(SECOND_CHAT, CANARY)]


# --- the inbox: to whom an incoming message is sealed ---------------------------------------------------------------


class Client:
    """The hub's client of the sync runtime: `answers` in order (an exception is raised), then the normal answer."""

    def __init__(self) -> None:
        self.posted: list[tuple[str, Json]] = []
        self.answers: list[object] = []

    async def request(self, method: str, path: str, body: Json) -> Json:
        assert method == "POST"
        self.posted.append((path, {"session_id": body["session_id"], "messages": list(body["messages"])}))
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
        return {"stored": len(body["messages"]), "known": 0, "dropped": 0}


@dataclass
class Device:
    context: Any
    client: Client
    book: Book

    def log(self) -> str:
        return str(self.context.log.getvalue())

    def pending(self) -> int:
        found = getattr(self.context, agentinbox.STATE, {})
        return len(found[OLGA].pending) if OLGA in found else 0


@pytest.fixture
def device(monkeypatch: pytest.MonkeyPatch) -> Device:
    found = Device(context(), Client(), Book().put(home(), "olga"))
    sync = SimpleNamespace(client=found.client, wall=lambda: WALL)
    monkeypatch.setattr(agentinbox, "runtime", lambda _context: sync)
    monkeypatch.setattr(agentinbox, "book_for", lambda _context: found.book)
    monkeypatch.setattr(agentinbox, "session", no_session)
    return found


def entry(text: str | None = CANARY, kind: str = agentinbox.TEXT) -> Json:
    return agentinbox.entry(kind, text, CHAT, 1, int(WALL))


async def offered(device: Device, event: str = EVENT, body: Json | None = None) -> None:
    await agentinbox.offer(device.context, OLGA, SESSION, event, body or entry())


def opened(envelope: Json, label: str = "olga/bot") -> tuple[Json, Json]:
    public = device_keys().signing_key().public_key().public_bytes_raw()
    header = request_format.verify_response(envelope, public)
    plain = request_format.open_response(v.identity(label).kem, envelope, public)
    return cast(Json, header), cast(Json, parse_json(plain))


@synced
async def test_a_message_is_sealed_to_the_agent_the_log_proves(device: Device) -> None:
    await offered(device)
    [(path, body)] = device.client.posted
    assert path == f"/v1/device/telegram/{OLGA}/inbox"
    assert body["session_id"] == SESSION
    [message] = body["messages"]
    assert message["agent_id"] == AGENT
    header, plain = opened(message["envelope"])
    assert header == {
        "v": 1,
        "id": EVENT,
        "user": AGENT,
        "device": pid(DEVICE),
        "kind": "telegram.inbox",
        "in_reply_to": EVENT,
        "seq": 1,
        "final": True,
        "ts": "2026-11-18T11:06:40.000Z",
        "enc_alg": request_format.ENC_ALG,
    }
    assert plain == {"kind": "text", "text": CANARY, "truncated": False, "chat_id": CHAT, "user_id": 1, "date": WALL}
    # only the agent's own key opens it: neither its person's nor the device's
    for other in ("olga", DEVICE, "zoe/bot"):
        with pytest.raises(CryptoError):
            opened(message["envelope"], other)
    assert CANARY not in str(message)
    assert CANARY not in device.log()
    assert f"inbox_stored owner={OLGA} stored=1 known=0 dropped=0" in device.log()


@pytest.mark.parametrize(
    "log",
    [home(agents=(("olga/bot", "session"),)), home(agents=(("olga/bot", None),)), revoked(), limited()],
    ids=["session", "no_kind", "revoked", "limited"],
)
@synced
async def test_an_agent_the_log_does_not_prove_gets_nothing(device: Device, log: v.LogBuilder) -> None:
    """The device's own log does not prove the agent to have full access: nothing is sealed and nothing leaves the
    device."""
    device.book = Book().put(log, "olga")
    await offered(device)
    assert (device.client.posted, device.pending()) == ([], 0)


@synced
async def test_without_the_persons_private_organization_nothing_is_sealed(device: Device) -> None:
    device.book = Book().put(home(ZOE_HOME, "zoe", (("zoe/bot", "full"),)), "zoe")
    await offered(device)
    device.book = Book()
    await offered(device)
    assert (device.client.posted, device.pending()) == ([], 0)


@synced
async def test_every_agent_with_full_access_of_the_person_and_no_other_gets_the_message(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    mixed = home(agents=(("olga/bot", "full"), ("olga/bot2", "full"), ("olga/bot3", "session")))
    device.book = Book().put(mixed, "olga").put(home(ZOE_HOME, "zoe", (("zoe/bot", "full"),)), "zoe")
    await offered(device)
    [(_path, body)] = device.client.posted
    assert [message["agent_id"] for message in body["messages"]] == [AGENT, SECOND]  # oldest first
    assert opened(body["messages"][1]["envelope"], "olga/bot2")[1]["text"] == CANARY
    with pytest.raises(CryptoError):  # each envelope opens with the key of its own agent alone
        opened(body["messages"][1]["envelope"], "olga/bot")
    monkeypatch.setattr(agentinbox, "MAX_AGENTS", 1)
    await offered(device, "0192f3a4-0000-7000-8000-0000000000e2")
    assert [message["agent_id"] for message in device.client.posted[1][1]["messages"]] == [AGENT]


def test_an_entry_is_written_for_every_kind() -> None:
    assert entry() == {
        "kind": "text",
        "text": CANARY,
        "truncated": False,
        "chat_id": CHAT,
        "user_id": 1,
        "date": int(WALL),
    }
    assert entry(None, agentinbox.VOICE)["text"] is None  # a voice message: the device holds no transcript
    assert entry("", agentinbox.FILE)["text"] is None  # a file without a caption
    assert entry("the caption", agentinbox.FILE)["text"] == "the caption"
    long = entry("x" * (INBOX_MAX_TEXT + 5))
    assert (len(long["text"]), long["truncated"]) == (INBOX_MAX_TEXT, True)
    assert agentinbox.entry(agentinbox.TEXT, "x", CHAT, 1, None)["date"] == 0
    assert agentinbox.entry(agentinbox.TEXT, "x", CHAT, 1, -5)["date"] == 0
    assert (agentinbox.TEXT, agentinbox.VOICE, agentinbox.FILE) == ("text", "voice", "file")


@synced
async def test_a_message_is_sealed_once_per_event(device: Device) -> None:
    await offered(device)
    await offered(device)  # the update is held and handled again
    assert len(device.client.posted) == 1


@pytest.mark.parametrize(
    "failure",
    [
        HubTransportError("connect"),
        HubRefusal(503, "unavailable"),
        HubRefusal(500, "internal"),
        HubRefusal(429, "rate_limited"),
    ],
    ids=["no_connection", "unavailable", "server", "rate_limited"],
)
@synced
async def test_a_hub_that_gives_no_answer_keeps_the_message_and_is_no_refusal(
    device: Device, failure: Exception
) -> None:
    device.client.answers = [failure]
    await offered(device)
    assert device.pending() == 1
    assert f"inbox_unreachable owner={OLGA} waiting=1" in device.log()
    assert "inbox_refused" not in device.log()
    await agentinbox.flush(device.context, OLGA, SESSION)  # the next status the hub takes
    assert device.pending() == 0
    assert device.client.posted[0] == device.client.posted[1]  # the same sealed envelope, not a new one
    assert opened(device.client.posted[1][1]["messages"][0]["envelope"])[1]["text"] == CANARY


@pytest.mark.parametrize(
    ("status", "code"), [(403, "device_not_assigned"), (400, "request_invalid"), (404, "not_found")]
)
@synced
async def test_a_decision_of_the_hub_drops_the_batch(device: Device, status: int, code: str) -> None:
    device.client.answers = [HubRefusal(status, code)]
    await offered(device)
    assert device.pending() == 0
    assert f"inbox_refused owner={OLGA} code={code} count=1" in device.log()
    await agentinbox.flush(device.context, OLGA, SESSION)
    assert len(device.client.posted) == 1  # not sent again


@synced
async def test_what_waits_is_bounded_and_goes_out_in_batches(device: Device, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agentinbox, "PENDING_MAX", 120)
    for number in range(125):
        device.client.answers = [HubTransportError("connect")]
        await offered(device, f"0192f3a4-0000-7000-8000-{number:012x}")
    assert device.pending() == 120
    assert device.log().count(f"inbox_dropped owner={OLGA} count=1") == 5
    posted = len(device.client.posted)
    await agentinbox.flush(device.context, OLGA, SESSION)
    sizes = [len(body["messages"]) for _path, body in device.client.posted[posted:]]
    assert sizes == [agentinbox.BATCH, agentinbox.BATCH, 20]
    assert device.pending() == 0


@synced
async def test_the_hand_over_to_the_agents_raises_nothing(device: Device, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(_context: object, _owner: str) -> list[tuple[str, bytes]]:
        raise RuntimeError(CANARY)

    monkeypatch.setattr(agentinbox, "recipients", broken)
    await offered(device)
    assert f"inbox_failed owner={OLGA} error=RuntimeError" in device.log()
    assert CANARY not in device.log()


@synced
async def test_an_owner_no_longer_served_is_forgotten(device: Device) -> None:
    device.client.answers = [HubTransportError("connect")]
    await offered(device)
    assert device.pending() == 1
    agentinbox.forget(device.context, OLGA)
    assert device.pending() == 0
    await agentinbox.flush(device.context, OLGA, SESSION)
    assert len(device.client.posted) == 1  # what waited is gone: nothing goes out for it later


@synced
async def test_without_an_enrolled_device_nothing_is_sealed(device: Device, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agentinbox, "runtime", lambda _context: None)
    await offered(device)
    assert (device.client.posted, device.pending()) == ([], 0)
