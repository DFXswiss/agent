"""The runner's end of a stream over the relay process of the hub (`agent_runner.runplace.relay`, `.stream`), with two
channels, the hub's own way of choosing and signing (`agent_hub.relay.paths`) and the real relay on a loopback port."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from websockets.exceptions import InvalidStatus

from agent_core.signing import HubSigner
from agent_hub.relay import server
from agent_hub.relay.paths import Paths
from agent_runner.runplace import relay, stream

PRIVATE = Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
DEVICES = {
    "source": UUID("0193002d-0000-7000-8000-0000000000a1"),
    "target": UUID("0193002d-0000-7000-8000-0000000000b1"),
}
PLACEMENT = "0193002d-0000-7000-8000-0000000000d1"


class Relay(server.Relay):
    """The relay, which also counts the renewals it took."""

    renewals = 0

    def _renew(self, text: str, ticket: Any, pair: server.Pair) -> None:
        super()._renew(text, ticket, pair)
        self.renewals += not pair.ended.is_set()


class Hub:
    """The device sockets of two channels: every admitted `run.open` is answered with a ticket for the relay."""

    def __init__(self, relay_: Relay, port: int) -> None:
        self.relay = relay_
        relay_.origin = f"ws://127.0.0.1:{port}"
        self.paths = Paths(relay_.origin, HubSigner("hub-test", PRIVATE).sign)
        self.channels = {role: stream.Channel(plain=True) for role in DEVICES}
        self.frames: list[dict[str, Any]] = []
        self.refuse = False
        for role in DEVICES:
            self.attach(role)

    def attach(self, role: str) -> None:
        self.channels[role].attach(lambda text: self._take(role, text))

    async def _take(self, role: str, text: str) -> None:
        frame = json.loads(text)
        self.frames.append(frame)
        if frame["type"] not in ("run.open", "run.renew"):
            return
        if self.refuse:
            self.channels[role].deliver({**frame, "type": "run.closed", "reason": "not_found"})
            return
        opening = frame["type"] == "run.open"
        peer = None if opening else DEVICES["target" if role == "source" else "source"]
        answer = self.paths.frame(DEVICES[role], UUID(frame["placement"]), frame["phase"], role, renewing=peer)
        self.channels[role].deliver(json.loads(answer))

    def kinds(self) -> list[tuple[str, str]]:
        return [(frame["type"], frame["role"]) for frame in self.frames]

    def end(self, role: str, phase: str = "workspace") -> Any:
        return stream.opened(self.channels[role], PLACEMENT, phase, role)

    @asynccontextmanager
    async def pair(self, phase: str = "workspace") -> AsyncIterator[tuple[Any, Any]]:
        ends = {role: self.end(role, phase) for role in DEVICES}
        source, target = await asyncio.gather(*(ends[role].__aenter__() for role in ("source", "target")))
        try:
            yield source, target
        finally:
            await asyncio.gather(*(end.__aexit__(None, None, None) for end in ends.values()))


def run(body: Callable[[Hub], Awaitable[None]]) -> None:
    async def bounded() -> None:
        relay_ = Relay(key=PRIVATE.public_key(), origin="")
        running = await server.start(relay_, "127.0.0.1", 0)
        try:
            await asyncio.wait_for(body(Hub(relay_, next(iter(running.sockets)).getsockname()[1])), 30)
        finally:
            running.close()
            await running.wait_closed()

    asyncio.run(bounded())


def test_records_of_every_size_pass_both_ways_and_none_over_the_device_socket() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, target):
            for size in (1, stream.FRAGMENT_BYTES, stream.FRAGMENT_BYTES + 1, stream.RECORD_MAX):
                sent = os.urandom(size)
                _, got = await asyncio.gather(source.send(sent), target.recv())
                assert got == sent
                _, back = await asyncio.gather(target.send(sent), source.recv())
                assert back == sent
        assert sorted(hub.kinds()) == [
            ("run.began", "source"),
            ("run.ended", "source"),
            ("run.open", "source"),
            ("run.open", "target"),
        ]

    run(body)


def test_the_source_tells_the_hub_how_the_stream_ended_and_what_passed() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, target):
            await source.send(b"12345")
            assert await target.recv() == b"12345"
            await target.send(b"123")
            assert await source.recv() == b"123"
        ended = next(frame for frame in hub.frames if frame["type"] == "run.ended")
        assert (ended["bytes"], ended["seconds"]) == (8, 0)
        assert ended["reason"] in ("source_left", "target_left")

    run(body)


def test_a_sender_waits_for_a_reader_that_takes_nothing() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, target):
            record = bytes(stream.FRAGMENT_BYTES)
            sending = asyncio.ensure_future(_send_all(source, [record] * 60))
            await asyncio.sleep(0.5)
            assert not sending.done()
            assert len(target.raw.records) <= stream.WINDOW + stream.HELD_RECORDS
            for _ in range(60):
                assert await target.recv() == record
            await sending

    run(body)


async def _send_all(end: Any, records: list[bytes]) -> None:
    for record in records:
        await end.send(record)


def test_what_was_sent_last_arrives_before_the_end() -> None:
    async def body(hub: Hub) -> None:
        async def source() -> None:
            async with hub.end("source") as end:
                await _send_all(end, [b"first", bytes(100_000), b"last"])

        async def target() -> list[bytes]:
            async with hub.end("target") as end:
                got = [await end.recv() for _ in range(3)]
                with pytest.raises(stream.StreamBroken, match="source_left"):
                    await end.recv()
                return got

        _, got = await asyncio.gather(source(), target())
        assert got == [b"first", bytes(100_000), b"last"]

    run(body)


def test_a_paired_stream_goes_on_while_the_device_socket_is_away() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair("calls") as (source, target):
            for channel in hub.channels.values():
                channel.detach()
            await source.send(b"still here")
            assert await target.recv() == b"still here"

    run(body)


def test_an_end_that_is_not_paired_breaks_with_the_device_socket() -> None:
    async def body(hub: Hub) -> None:
        async def lose() -> None:
            while not hub.relay.pairs:
                await asyncio.sleep(0.01)
            hub.channels["source"].detach()

        losing = asyncio.ensure_future(lose())
        with pytest.raises(stream.StreamBroken, match="socket_closed"):
            async with hub.end("source"):
                pass
        await losing

    run(body)


def test_the_report_of_an_ended_stream_waits_for_the_device_socket() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, _):
            hub.channels["source"].detach()
            await source.send(b"123")
        assert "run.ended" not in [kind for kind, _ in hub.kinds()]
        hub.attach("source")
        async with hub.pair():
            pass
        kinds = [kind for kind, role in hub.kinds() if role == "source"]
        assert kinds == ["run.open", "run.began", "run.ended", "run.open", "run.began", "run.ended"]

    run(body)


def test_a_relay_that_redirects_gets_no_second_request_with_the_ticket() -> None:
    asked: list[str] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked.append((await reader.readuntil(b"\r\n\r\n")).decode())
        port = writer.get_extra_info("sockname")[1]
        writer.write(
            f"HTTP/1.1 302 Found\r\nLocation: ws://127.0.0.1:{port}/else\r\nContent-Length: 0\r\n\r\n".encode()
        )
        await writer.drain()
        writer.close()

    async def body() -> None:
        listening = await asyncio.start_server(answer, "127.0.0.1", 0)
        url = f"ws://127.0.0.1:{listening.sockets[0].getsockname()[1]}/v1/relay"
        with pytest.raises(InvalidStatus):
            async with relay.connect(url, "ticket"):
                pass
        listening.close()

    asyncio.run(asyncio.wait_for(body(), 30))
    assert len(asked) == 1


@pytest.mark.parametrize("phase", ["workspace", "result", "calls"])
def test_every_stream_gets_fresh_tickets(phase: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "RENEW_SECONDS", 0.1)

    async def body(hub: Hub) -> None:
        async with hub.pair(phase) as (source, target):
            while hub.relay.renewals < 2:
                await asyncio.sleep(0.01)
            await source.send(b"on")
            assert await target.recv() == b"on"

    run(body)


def test_a_renewal_without_an_answer_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "RENEW_SECONDS", 0.1)
    monkeypatch.setattr(stream, "RENEW_AGAIN_SECONDS", 0.1)

    async def body(hub: Hub) -> None:
        async with hub.pair("calls"):
            for channel in hub.channels.values():
                channel.detach()
            await asyncio.sleep(0.4)
            assert hub.relay.renewals == 0
            for role in DEVICES:
                hub.attach(role)
            while hub.relay.renewals < 2:
                await asyncio.sleep(0.01)

    run(body)


def test_a_second_answer_to_a_renewal_is_not_used_for_the_next_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "RENEW_SECONDS", 0.2)

    async def body(hub: Hub) -> None:
        async with hub.pair("calls") as (source, target):
            source.raw.take({"type": "run.relay", "url": f"{hub.relay.origin}/v1/relay", "ticket": "a.b"})
            while hub.relay.renewals < 4:
                await asyncio.sleep(0.01)
            await source.send(b"on")
            assert await target.recv() == b"on"

    run(body)


def test_a_hub_that_does_not_know_the_relay_any_more_closes_two_sockets_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "RENEW_SECONDS", 0.05)
    monkeypatch.setattr(stream, "RENEW_AGAIN_SECONDS", 0.1)
    closed: list[str] = []

    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]

        async def older(text: str) -> None:
            closed.append(json.loads(text)["type"])
            channel.detach(refused=True)
            channel.attach(older)

        async with hub.pair("calls") as (source, target):
            channel.attach(older)
            while len(closed) < 2:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.5)
            await source.send(b"on")
            assert await target.recv() == b"on"
        assert closed == ["run.renew", "run.renew"]
        hub.frames.clear()
        hub.attach("source")
        await asyncio.sleep(0.1)
        assert hub.frames == []  # the report waits: only a run.relay says that the hub knows it
        async with hub.pair():
            pass
        assert [kind for kind, role in hub.kinds() if role == "source"].count("run.ended") == 2

    run(body)


def test_a_report_that_waited_is_dropped_when_its_phase_opened_again() -> None:
    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        async with hub.pair("workspace"), hub.pair("result"):
            channel._older_hub = True  # a rollback of the hub: the end of both streams waits
        hub.frames.clear()
        async with hub.pair("workspace"):  # the hub is back, and only its `run.relay` says so
            pass
        ended = [frame["phase"] for frame in hub.frames if frame["type"] == "run.ended"]
        assert sorted(ended) == ["result", "workspace"]  # the second one is that of the stream just opened
        began = [frame["phase"] for frame in hub.frames if frame["type"] == "run.began"]
        assert began == ["workspace"]

    run(body)


def test_reports_that_waited_are_dropped_when_two_phases_open_again_at_once() -> None:
    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        async with hub.pair("workspace"), hub.pair("result"):
            channel._older_hub = True
        hub.frames.clear()
        ends = [hub.end(role, phase) for phase in ("workspace", "result") for role in DEVICES]
        await asyncio.gather(*(end.__aenter__() for end in ends))
        assert [kind for kind, _ in hub.kinds() if kind == "run.ended"] == []  # none behind the new `run.open`
        await asyncio.gather(*(end.__aexit__(None, None, None) for end in ends))
        ended = [frame["phase"] for frame in hub.frames if frame["type"] == "run.ended"]
        assert sorted(ended) == ["result", "workspace"]

    run(body)


async def _swallow(_text: str) -> None:
    """A device socket whose hub does not answer in time."""


@pytest.mark.parametrize("offline", [False, True])
def test_a_report_that_waited_is_dropped_when_the_end_that_opened_again_left_already(offline: bool) -> None:
    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        async with hub.pair("workspace"):
            channel._older_hub = True
        assert [end.phase for end, _ in channel._unsent] == ["workspace"]
        send, channel._send = channel._send, None if offline else _swallow
        with pytest.raises((stream.StreamBroken, TimeoutError)):  # the end leaves before the hub answers it
            async with asyncio.timeout(0.05), hub.end("source", "workspace"):
                pass
        hub.frames.clear()
        channel._send = send
        async with hub.pair("result"):  # `run.relay` for another phase lets the waiting reports go
            pass
        ended = [frame["phase"] for frame in hub.frames if frame["type"] == "run.ended"]
        # an opening that never went out leaves the hub with the stream the report is about
        assert sorted(ended) == (["result", "workspace"] if offline else ["result"])

    run(body)


def test_a_frame_that_was_not_sent_counts_as_none_the_hub_could_refuse() -> None:
    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        channel.detach()
        with pytest.raises(stream.StreamBroken):
            await channel.tell({"type": "run.renew"})
        assert channel._told is None

    run(body)


def test_a_frame_that_fails_after_its_socket_ended_leaves_no_time_to_the_next_one() -> None:
    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        channel._told = time.monotonic()  # an earlier frame on the same socket, not answered

        async def ends(_text: str) -> None:
            channel.detach()
            raise ConnectionError

        channel.attach(ends)
        with pytest.raises(stream.StreamBroken):
            await channel.tell({"type": "run.renew"})
        assert channel._told is None

    run(body)


@pytest.mark.parametrize(
    ("kind", "phase", "older"),
    [("closed", "result", True), ("closed", "workspace", True), ("closed", "calls", False), ("relay", "calls", False)],
)
def test_only_a_word_about_a_relayed_stream_counts_the_refusals_anew(kind: str, phase: str, older: bool) -> None:
    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]

        def refused() -> None:
            channel._told = time.monotonic()
            channel.detach(refused=True)
            hub.attach("source")

        async with hub.pair("calls"):
            refused()
            # an open stream on the device sockets; `result` has no open end at all
            channel.ends[PLACEMENT, "workspace", "source"] = stream.End(channel, PLACEMENT, "workspace", "source")
            channel.deliver({"type": f"run.{kind}", "placement": PLACEMENT, "phase": phase, "role": "source"})
            refused()
            assert channel._older_hub is older

    run(body)


@pytest.mark.parametrize(("refused", "ago"), [(True, stream.RENEW_AGAIN_SECONDS + 1), (False, 0), (True, 0)])
def test_a_socket_that_ends_for_another_reason_changes_nothing(
    refused: bool, ago: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused long after the last frame about a relayed stream, lost right after one, or refused once right after one,
    such as for a missed heartbeat."""
    monkeypatch.setattr(stream, "RENEW_SECONDS", 0.1)

    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        async with hub.pair("calls"):
            channel._told = time.monotonic() - ago
            channel.detach(refused=refused)
            hub.attach("source")
            hub.relay.renewals = 0
            while hub.relay.renewals < 4:
                await asyncio.sleep(0.01)

    run(body)


def test_a_renewal_over_a_connection_that_is_gone_ends_quietly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "RENEW_SECONDS", 0.01)

    class Gone:
        async def send(self, _message: bytes | str) -> None:
            raise OSError("the network is gone")

        async def recv(self) -> bytes | str:
            raise OSError("the network is gone")

    async def body(hub: Hub) -> None:
        end = stream.End(hub.channels["source"], PLACEMENT, "calls", "source")
        renewing = asyncio.ensure_future(end._renew(Gone()))
        while ("run.renew", "source") not in hub.kinds():
            await asyncio.sleep(0.01)
        end.tickets.put_nowait("a.b")
        await renewing

    run(body)


def test_a_break_of_the_sources_own_end_is_reported_as_one() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, _):
            source.raw.fail("stalled")
        assert [frame["reason"] for frame in hub.frames if frame["type"] == "run.ended"] == ["broken"]

    run(body)


def test_a_refused_renewal_ends_the_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "RENEW_SECONDS", 0.1)

    async def body(hub: Hub) -> None:
        async with hub.pair("calls") as (source, _):
            hub.refuse = True
            with pytest.raises(stream.StreamBroken, match=r"not_found|target_left"):
                await source.recv()

    run(body)


def test_a_relay_that_cannot_be_reached_or_refuses_breaks_the_end() -> None:
    async def body(hub: Hub) -> None:
        hub.paths.origin = "ws://127.0.0.1:1"
        with pytest.raises(stream.StreamBroken, match="relay_unreachable"):
            async with hub.end("source"):
                pass
        hub.paths.origin = hub.relay.origin
        hub.relay.origin = "ws://another.example.test"
        with pytest.raises(stream.StreamBroken, match="relay_refused_401"):
            async with hub.end("source"):
                pass
        assert {kind for kind, _ in hub.kinds()} == {"run.open"}  # no stream began, so none ended

    run(body)


@pytest.mark.parametrize(
    ("url", "ticket", "plain", "good"),
    [
        ("wss://relay.example.test/v1/relay", "a.b", False, True),
        ("ws://relay.example.test/v1/relay", "a.b", False, False),
        ("ws://relay.example.test/v1/relay", "a.b", True, True),
        ("https://relay.example.test/v1/relay", "a.b", True, False),
        (None, "a.b", True, False),
        ("wss://relay.example.test/v1/relay", "", True, False),
        ("wss://relay.example.test/v1/relay", 1, True, False),
    ],
)
def test_only_a_protected_address_is_used(url: Any, ticket: Any, plain: bool, good: bool) -> None:
    assert relay.usable(url, ticket, plain=plain) is good


def test_an_unusable_address_breaks_the_end() -> None:
    async def body(hub: Hub) -> None:
        hub.channels["source"].plain = False
        with pytest.raises(stream.StreamBroken, match="relay_invalid"):
            async with hub.end("source"):
                pass

    run(body)


@pytest.mark.parametrize("message", [b"", b"\x09x", relay.CREDIT, relay.CREDIT + b"ab"])
def test_a_message_of_another_form_breaks_the_end(message: bytes) -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, target):
            await source.raw.wire.send(message)
            with pytest.raises(stream.StreamBroken, match="record_invalid"):
                await target.recv()

    run(body)


def test_a_peer_that_sends_more_than_it_may_ends_the_stream() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, target):
            for _ in range(stream.WINDOW + stream.HELD_RECORDS + 1):
                await source.raw.wire.send(relay.LAST + b"x")
            while target.raw.broken is None:
                await asyncio.sleep(0.01)
            assert target.raw.broken == "flow"

    run(body)


def test_an_unknown_text_and_a_second_pairing_change_nothing() -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, _):
            end = source.raw
            credit, began = end.credit, end.began
            end._message("something new")
            end._message(relay.PAIRED)
            assert (end.credit, end.began, end.broken) == (credit, began, None)
            await asyncio.sleep(0.05)
            assert hub.kinds().count(("run.began", "source")) == 1

    run(body)


@pytest.mark.parametrize("amount", [0, 1, stream.WINDOW + 1])
def test_a_grant_beyond_the_window_or_of_nothing_ends_the_stream(amount: int) -> None:
    async def body(hub: Hub) -> None:
        async with hub.pair() as (source, target):
            while source.raw.credit < stream.WINDOW:
                await asyncio.sleep(0.01)
            await target.raw.wire.send(relay.CREDIT + bytes([amount]))
            with pytest.raises(stream.StreamBroken, match="flow"):
                await source.recv()
        assert [frame["reason"] for frame in hub.frames if frame["type"] == "run.ended"] == ["flow"]

    run(body)


@pytest.mark.parametrize("role", ["source", "target"])
def test_a_refusal_ends_the_connection_while_the_caller_is_busy(role: str) -> None:
    """The caller neither reads nor leaves: what waited is not handed out any more, and the peer loses the stream."""

    async def body(hub: Hub) -> None:
        async with hub.pair("calls") as ends:
            refused, peer = ends if role == "source" else ends[::-1]
            await peer.send(b"waiting")
            while not refused.raw.records:
                await asyncio.sleep(0.01)
            closed = {"type": "run.closed", "placement": PLACEMENT, "phase": "calls", "role": role}
            hub.channels[role].deliver({**closed, "reason": "not_found"})
            with pytest.raises(stream.StreamBroken, match=f"{role}_left"):
                await peer.recv()
            while hub.relay.pairs:
                await asyncio.sleep(0.01)
            assert refused.raw.relaying.done()
            with pytest.raises(stream.StreamBroken, match="not_found"):
                await refused.recv()
            with pytest.raises(stream.StreamBroken, match="not_found"):
                await refused.send(b"more")

    run(body)


def test_a_ticket_for_an_end_that_broke_opens_no_connection() -> None:
    async def body(hub: Hub) -> None:
        end = stream.End(hub.channels["source"], PLACEMENT, "calls", "source")
        end.fail("left")
        end.take({"type": "run.relay", "url": f"{hub.relay.origin}/v1/relay", "ticket": "a.b"})
        assert end.relaying is None

    run(body)


def test_a_connection_that_breaks_while_a_record_is_sent_breaks_the_end() -> None:
    class Broken:
        sent = 0

        async def send(self, _message: bytes | str) -> None:
            self.sent += 1
            raise OSError("the network is gone")

        async def recv(self) -> bytes | str:
            raise OSError("the network is gone")

    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        end, wire = stream.End(channel, PLACEMENT, "workspace", "source"), Broken()
        end.wire, end.credit = wire, 1
        with pytest.raises(stream.StreamBroken, match="relay_unreachable"):
            await end.send(b"x")
        end.wire = None
        channel.post_wire(end, wire, relay.CREDIT + b"\x01")  # the end left before its credit went out
        await asyncio.sleep(0.05)
        assert wire.sent == 1

    run(body)


def test_an_unknown_frame_changes_nothing_and_a_socket_that_fails_breaks_the_opening() -> None:
    async def fails(_text: str) -> None:
        raise OSError("the network is gone")

    async def body(hub: Hub) -> None:
        channel = hub.channels["source"]
        end = stream.End(channel, PLACEMENT, "calls", "source")
        end.take({"type": "run.something_new"})
        assert (end.broken, end.paired.is_set()) == (None, False)
        channel.attach(fails)
        with pytest.raises(stream.StreamBroken, match="OSError"):
            async with hub.end("source"):
                pass

    run(body)
