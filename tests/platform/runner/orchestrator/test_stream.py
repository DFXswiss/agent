"""U-RUN-orchestrator stream: a WebSocket of the hosted orchestrator's tool at the hub (`orchestrator.stream`, the
`upgrade` form of `hub.relay`, the guest calls `relay_stream_down|up`; 05-runner.md section 17.2a, ADR-5546).

The hub is a socket double that records what reached it, the guest a double that records what it was handed. No store
is needed: the admission of a record is the one of every relay (`test_relay`), and the rules here are what follows it.

Attack cases: an `upgrade` that is no plain `GET`, a target that is no tunnel of a screen, a record that was not
admitted and more streams than a session may hold never reach the hub; a hub that was not reached is answered
`hub_unreachable`, never a refusal.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import Any

import httpx
import pytest
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK, InvalidStatus
from websockets.frames import Close
from websockets.http11 import Response

from agent_guest import relaystream
from agent_runner.encoding import b64u_encode
from agent_runner.guestlink.client import GuestClient
from agent_runner.guestlink.errors import GuestProtocolError, GuestRefused
from agent_runner.orchestrator import journal, stream
from agent_runner.sessions.journal import JournalRecordInvalid

ROOT = Path(__file__).resolve().parents[4]
FIXTURES = ROOT / "contracts" / "fixtures" / "guest" / "journal" / "hub.relay"
PENDING = "0193000a-0000-7000-8000-00000000000a"
SCREEN = "0193000a-0000-7000-8000-0000000000aa"
TARGET = f"/v1/vnc/{SCREEN}"
SESSION = "0193000a-0000-7000-8000-00000000000c"
HEADERS = {
    "Agent-Key": "agent.0193000a00007000800000000000000b",
    "Agent-Time": "2026-11-25T10:00:00Z",
    "Agent-Nonce": "AAECAwQFBgcICQoLDA0ODw",
    "Agent-Signature": "A" * 86,
}
OPENED = {"status": 101, "headers": {}, "body": ""}
CLOSED = ConnectionClosedOK(Close(1000, ""), None)
LOST = ConnectionClosedError(None, None)
Json = dict[str, Any]


def upgrade_body(**over: Any) -> Json:
    body: Json = {
        "pending_id": PENDING,
        "method": "GET",
        "target": TARGET,
        "headers": dict(HEADERS),
        "body": "",
        "upgrade": "websocket",
    }
    body.update(over)
    return body


# -- parse -------------------------------------------------------------------------------------------------------


def test_parse_takes_the_upgrade_of_a_stream() -> None:
    relay = journal.parse(upgrade_body())
    assert (relay.pending_id, relay.method, relay.target, relay.body, relay.upgrade) == (
        PENDING,
        "GET",
        TARGET,
        b"",
        True,
    )
    assert relay.headers == HEADERS
    plain = upgrade_body()
    del plain["upgrade"]
    assert journal.parse(plain).upgrade is False


@pytest.mark.parametrize(
    "over",
    [{"upgrade": "h2c"}, {"upgrade": True}, {"method": "POST"}, {"body": "e30"}, {"extra": 1}, {"target": "/v2/vnc"}],
    ids=str,
)
def test_parse_refuses_every_other_upgrade(over: Json) -> None:
    with pytest.raises(JournalRecordInvalid):
        journal.parse(upgrade_body(**over))


def test_parse_agrees_with_the_contract_fixtures_of_an_upgrade() -> None:
    valid = json.loads((FIXTURES / "valid" / "upgrade.json").read_text(encoding="utf-8"))
    assert journal.parse(valid).upgrade is True
    with pytest.raises(JournalRecordInvalid):
        journal.parse(json.loads((FIXTURES / "invalid" / "upgrade-other.json").read_text(encoding="utf-8")))


def test_only_the_tunnel_of_a_screen_is_a_stream() -> None:
    assert stream.allowed_target(TARGET)
    for target in (
        "/v1/vnc",
        f"/v1/vnc/{SCREEN}/passes",
        f"/v1/vnc/{SCREEN}?x=1",
        f"/v1/sessions/{SCREEN}/terminal/{SCREEN}",
        "/v1/devices/socket",
        f"/v1/vnc/{SCREEN}\n",
    ):
        assert not stream.allowed_target(target), target


def test_the_bounds_fit_the_guests() -> None:
    assert stream.BATCH == relaystream.MAX_BATCH
    assert stream.UP_WAIT_S < relaystream.WAIT_SECONDS
    assert stream.MAX_STREAMS_PER_SESSION == relaystream.MAX_STREAMS


# -- the doubles ---------------------------------------------------------------------------------------------------


class HubSocket:
    """The hub's end: `incoming` is what the hub says (an exception ends the socket), `sent` what reached it."""

    def __init__(self, *incoming: Any) -> None:
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        for item in incoming:
            self.incoming.put_nowait(item)
        self.sent: list[Any] = []
        self.closed = False

    async def recv(self) -> Any:
        item = await self.incoming.get()
        if isinstance(item, Exception):
            self.incoming.put_nowait(item)
            raise item
        return item

    async def send(self, message: Any) -> None:
        if self.closed:
            raise LOST
        self.sent.append(message)


class Hub:
    """`connect` of the environment: records the upgrade and opens `socket`, or fails with `failure`."""

    def __init__(self, socket: HubSocket | None = None, failure: Exception | None = None) -> None:
        self.socket = socket or HubSocket()
        self.failure = failure
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.left = False

    def __call__(self, url: str, headers: dict[str, str]) -> Hub:
        self.asked.append((url, dict(headers)))
        return self

    async def __aenter__(self) -> HubSocket:
        if self.failure is not None:
            raise self.failure
        return self.socket

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.left = True
        self.socket.closed = True


class Guest:
    """The guest's control client: `pages` is what the tool sends (an exception is the guest's refusal)."""

    def __init__(self, *pages: Any) -> None:
        self.pages: asyncio.Queue[Any] = asyncio.Queue()
        for page in pages:
            self.pages.put_nowait(page)
        self.answers: list[tuple[str, Json]] = []
        self.down: list[tuple[str, list[Json], str | None]] = []
        self.ended = asyncio.Event()

    async def __aenter__(self) -> Guest:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        return None

    async def answer_relay(self, pending_id: str, answer: Json) -> None:
        self.answers.append((pending_id, dict(answer)))

    async def relay_stream_down(self, pending_id: str, messages: list[Json], end: str | None = None) -> None:
        self.down.append((pending_id, list(messages), end))
        if end is not None:
            self.ended.set()

    async def relay_stream_up(self, pending_id: str, wait: int) -> Json:
        page = await self.pages.get()
        if isinstance(page, Exception):
            raise page
        return dict(page)


def environment(hub: Hub, guest: Guest) -> tuple[Any, list[str]]:
    lines: list[str] = []

    async def client(vm: Any) -> Guest:
        return guest

    sessions = SimpleNamespace(client=client, log=lines.append)
    env = SimpleNamespace(connect=hub, hub_url="https://hub.example", sessions=sessions, line=lines.append)
    return env, lines


async def served(hub: Hub, guest: Guest, *, target: str = TARGET, allowed: bool = True) -> list[str]:
    """One admitted `upgrade` record through `Relays`, until its stream ended; the log lines."""
    env, lines = environment(hub, guest)
    relays = journal.Relays()
    relay = journal.parse(upgrade_body(target=target))
    vm: Any = SimpleNamespace(id="vm-1")
    task = relays.spawn(env, vm, relay, session_id=SESSION, sessions=env.sessions, allowed=allowed)
    assert task is not None
    await asyncio.wait_for(task, 10)
    assert relays.streaming.get(SESSION, 0) == 0
    return lines


def messages_of(guest: Guest) -> list[Json]:
    return [message for _, batch, _ in guest.down for message in batch]


# -- the stream ------------------------------------------------------------------------------------------------------


def test_a_stream_reaches_the_hub_unchanged_and_carries_both_ways_in_order() -> None:
    async def body() -> None:
        records = [bytes([index]) * 40 for index in range(200)]
        hub = Hub(HubSocket('{"type":"paired"}', *records, CLOSED))
        release = asyncio.Event()

        class Waiting(Guest):
            async def relay_stream_up(self, pending_id: str, wait: int) -> Json:
                if self.pages.empty():
                    await release.wait()  # the tool says nothing more: the long poll stays open
                return await super().relay_stream_up(pending_id, wait)

        guest = Waiting(
            {"messages": [{"b": b64u_encode(b"one")}, {"t": "two"}], "end": None},
            {"messages": [{"b": b64u_encode(b"three")}], "end": None},
        )
        lines = await served(hub, guest)
        assert hub.asked == [(f"wss://hub.example{TARGET}", HEADERS)]  # this device's hub only, the tool's headers
        assert guest.answers == [(PENDING, OPENED)]
        assert messages_of(guest) == [{"t": '{"type":"paired"}'}, *({"b": b64u_encode(record)} for record in records)]
        assert all(pending == PENDING and len(batch) <= stream.BATCH for pending, batch, _ in guest.down)
        assert [end for _, _, end in guest.down if end is not None] == ["closed"]
        assert guest.down[-1][2] == "closed"
        assert hub.socket.sent == [b"one", "two", b"three"]
        assert hub.left
        assert any(f"stream_ended pending_id={PENDING} by=hub" in line for line in lines)
        assert not any("one" in line or "paired" in line for line in lines)  # no message of a stream is logged

    asyncio.run(body())


def test_a_hub_connection_that_breaks_is_told_as_unreachable() -> None:
    async def body() -> None:
        hub = Hub(HubSocket(b"record", LOST))
        guest = Guest()
        await served(hub, guest)
        assert messages_of(guest) == [{"b": b64u_encode(b"record")}]
        assert [end for _, _, end in guest.down if end is not None] == ["unreachable"]
        assert guest.down[-1][2] == "unreachable"

    asyncio.run(body())


def test_the_tools_end_closes_the_hubs_socket() -> None:
    async def body() -> None:
        hub = Hub(HubSocket())
        guest = Guest({"messages": [{"b": b64u_encode(b"last")}], "end": "closed"})
        lines = await served(hub, guest)
        assert hub.socket.sent == [b"last"]
        assert hub.left
        assert any("by=tool" in line for line in lines)

    asyncio.run(body())


@pytest.mark.parametrize(
    "refusal",
    [GuestRefused("relay", 404, "not_found"), GuestProtocolError("relay")],
    ids=["gone", "another-shape"],
)
def test_a_stream_the_guest_no_longer_knows_ends(refusal: Exception) -> None:
    async def body() -> None:
        hub = Hub(HubSocket())
        lines = await served(hub, Guest(refusal))
        assert hub.left
        assert any("by=guest" in line for line in lines)

    asyncio.run(body())


def test_a_message_of_another_form_ends_the_stream() -> None:
    async def body() -> None:
        hub = Hub(HubSocket())
        lines = await served(hub, Guest({"messages": [{"x": "AA"}], "end": None}))
        assert hub.socket.sent == []
        assert any("by=guest" in line for line in lines)

    asyncio.run(body())


def test_the_hubs_refusal_of_the_upgrade_is_answered_with_its_status() -> None:
    async def body() -> None:
        hub = Hub(failure=InvalidStatus(Response(403, "Forbidden", Headers())))
        guest = Guest()
        lines = await served(hub, guest)
        assert guest.answers == [(PENDING, {"status": 403, "headers": {}, "body": ""})]
        assert guest.down == []
        assert any("stream_refused" in line and "status=403" in line for line in lines)

    asyncio.run(body())


@pytest.mark.parametrize("failure", [OSError("no route"), TimeoutError(), RuntimeError("odd")], ids=repr)
def test_a_hub_that_was_not_reached_is_answered_as_that_never_as_a_refusal(failure: Exception) -> None:
    async def body() -> None:
        guest = Guest()
        lines = await served(Hub(failure=failure), guest)
        assert guest.answers == [(PENDING, {"error": "hub_unreachable"})]
        assert any(f"stream_failed pending_id={PENDING} error={type(failure).__name__}" in line for line in lines)
        assert not any("refused" in line for line in lines)

    asyncio.run(body())


@pytest.mark.parametrize(
    ("target", "allowed"),
    [(f"/v1/sessions/{SCREEN}/terminal/{SCREEN}", True), ("/v1/devices/socket", True), (TARGET, False)],
    ids=["terminal", "device-socket", "not-admitted"],
)
def test_a_stream_that_is_not_admitted_never_reaches_the_hub(target: str, allowed: bool) -> None:
    async def body() -> None:
        hub, guest = Hub(), Guest()
        lines = await served(hub, guest, target=target, allowed=allowed)
        assert hub.asked == []
        assert guest.answers == [(PENDING, {"error": "refused"})]
        assert any("relay_refused" in line for line in lines)

    asyncio.run(body())


def test_no_more_streams_of_a_session_than_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        monkeypatch.setattr(stream, "MAX_STREAMS_PER_SESSION", 0)
        hub, guest = Hub(), Guest()
        lines = await served(hub, guest)
        assert hub.asked == []
        assert guest.answers == [(PENDING, {"error": "refused"})]
        assert any("reason=busy" in line for line in lines)

    asyncio.run(body())


# -- the guest calls -----------------------------------------------------------------------------------------------


def test_the_guest_calls_of_a_stream() -> None:
    seen: list[tuple[str, str, Json]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/up"):
            return httpx.Response(200, json={"messages": [{"t": "x"}], "end": None})
        return httpx.Response(200, json={})

    async def body() -> None:
        async with GuestClient("/nonexistent.sock", "tok", transport=httpx.MockTransport(handler)) as client:
            await client.relay_stream_down(PENDING, [{"b": "AA"}])
            await client.relay_stream_down(PENDING, [], "unreachable")
            assert await client.relay_stream_up(PENDING, 99) == {"messages": [{"t": "x"}], "end": None}
            with pytest.raises(GuestProtocolError):
                await client.relay_stream_down("../x", [])

    asyncio.run(body())
    assert seen == [
        ("POST", f"/v1/relay/{PENDING}/stream/down", {"messages": [{"b": "AA"}]}),
        ("POST", f"/v1/relay/{PENDING}/stream/down", {"messages": [], "end": "unreachable"}),
        ("POST", f"/v1/relay/{PENDING}/stream/up", {"wait": 25}),
    ]


def test_an_answer_of_another_shape_is_a_protocol_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"messages": "x", "end": None})

    async def body() -> None:
        async with GuestClient("/nonexistent.sock", "tok", transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(GuestProtocolError):
                await client.relay_stream_up(PENDING, 1)

    asyncio.run(body())
