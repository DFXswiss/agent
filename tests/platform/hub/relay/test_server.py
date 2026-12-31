"""The relay of the hub (`agent_hub.relay.server`), on a real server with real connections."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from agent_core.signing import HubSigner
from agent_hub.relay import server, ticket

PRIVATE = Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
SIGNER = HubSigner("hub-test", PRIVATE)
ORIGIN = "ws://relay.example.test"
SOURCE = UUID("0193002d-0000-7000-8000-0000000000a1")
TARGET = UUID("0193002d-0000-7000-8000-0000000000b1")
PLACEMENT = UUID("0193002d-0000-7000-8000-0000000000d1")
OTHER = UUID("0193002d-0000-7000-8000-0000000000d2")


class Scene:
    def __init__(self, relay: server.Relay, port: int) -> None:
        self.relay, self.port = relay, port

    def ticket(self, role: str, *, phase: str = "workspace", placement: UUID = PLACEMENT) -> str:
        return ticket.issue(
            SIGNER.sign,
            relay=ORIGIN,
            device=SOURCE if role == "source" else TARGET,
            placement=placement,
            phase=phase,
            role=role,
            now=self.relay.clock(),
        )

    async def end(self, role: str, *, phase: str = "workspace", placement: UUID = PLACEMENT) -> ClientConnection:
        text = self.ticket(role, phase=phase, placement=placement)
        return await self.open({"Authorization": f"Bearer {text}"})

    async def open(self, headers: dict[str, str], path: str = server.PATH) -> ClientConnection:
        return await connect(
            f"ws://127.0.0.1:{self.port}{path}",
            additional_headers=headers,
            compression=None,
            max_queue=64,  # as the runner's end: it reads on while it leaves (`agent_runner.runplace.relay.QUEUE`)
            proxy=None,
        )

    async def pair(self, phase: str = "workspace") -> tuple[ClientConnection, ClientConnection]:
        source, target = await self.end("source", phase=phase), await self.end("target", phase=phase)
        assert await source.recv() == server.PAIRED
        assert await target.recv() == server.PAIRED
        return source, target


@asynccontextmanager
async def scene(clock: Callable[[], float] = time.time) -> AsyncIterator[Scene]:
    relay = server.Relay(key=PRIVATE.public_key(), origin=ORIGIN, clock=clock)
    running = await server.start(relay, "127.0.0.1", 0)
    try:
        yield Scene(relay, next(iter(running.sockets)).getsockname()[1])
    finally:
        running.close()
        await running.wait_closed()


def run(body: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        await asyncio.wait_for(body(), 30)

    asyncio.run(bounded())


async def closed(end: ClientConnection) -> tuple[int, str]:
    while True:
        try:
            await end.recv()
        except ConnectionClosed:
            break
    assert end.close_code is not None
    return end.close_code, end.close_reason or ""


async def empty(relay: server.Relay) -> None:
    while relay.pairs or relay.devices:
        await asyncio.sleep(0.01)


async def empty_of(relay: server.Relay, phase: str) -> None:
    while (str(PLACEMENT), phase) in relay.pairs:
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("first", ["source", "target"])
def test_the_ends_pair_by_role_and_the_bytes_pass_unchanged_both_ways(first: str) -> None:
    async def body() -> None:
        async with scene() as here:
            second = "target" if first == "source" else "source"
            ends = {first: await here.end(first), second: await here.end(second)}
            assert [await ends[role].recv() for role in (first, second)] == [server.PAIRED] * 2
            for size in (0, 1, 40 * 1024, server.MAX_MESSAGE):
                sent = os.urandom(size)
                await ends["source"].send(sent)
                assert await ends["target"].recv() == sent
                await ends["target"].send(sent[::-1])
                assert await ends["source"].recv() == sent[::-1]

    run(body)


def test_what_an_end_sent_before_it_left_still_arrives_and_then_the_reason() -> None:
    async def body() -> None:
        async with scene() as here:
            source, target = await here.pair()
            sent = [bytes([index]) * 30_000 for index in range(40)]
            leaving = asyncio.ensure_future(_send_and_leave(source, sent))
            assert [await target.recv() for _ in sent] == sent
            assert await closed(target) == (server.ENDED, "source_left")
            await leaving
            await empty(here.relay)

    run(body)


async def _send_and_leave(end: ClientConnection, sent: list[bytes]) -> None:
    for item in sent:
        await end.send(item)
    await end.close()


def test_two_streams_never_mix() -> None:
    async def body() -> None:
        async with scene() as here:
            work_source, work_target = await here.pair("workspace")
            call_source, call_target = await here.pair("calls")
            await call_source.send(b"call")
            await work_source.send(b"work")
            assert await work_target.recv() == b"work"
            assert await call_target.recv() == b"call"

    run(body)


def test_a_receiver_that_reads_nothing_stops_only_its_own_sender() -> None:
    async def body() -> None:
        async with scene() as here:
            stuck, silent = await here.pair("workspace")
            free, reader = await here.pair("calls")
            block = bytes(60_000)

            async def push() -> None:
                while True:
                    await stuck.send(block)

            pushing = asyncio.ensure_future(push())
            carried = -1
            pair = here.relay.pairs[(str(PLACEMENT), "workspace")]
            while carried != pair.bytes:
                carried = pair.bytes
                await asyncio.sleep(0.5)
            assert not pushing.done()
            await free.send(b"on")
            assert await reader.recv() == b"on"
            pushing.cancel()
            for end in (stuck, silent):  # neither would answer a closing handshake
                end.transport.abort()
            await empty_of(here.relay, "workspace")

    run(body)


def test_two_ends_that_register_at_once_hear_of_their_pairing_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither end is served before both are registered."""
    serving = server.Relay._serve

    async def body() -> None:
        both, waiting = asyncio.Event(), []

        async def together(self: server.Relay, *given: Any, **named: Any) -> None:
            waiting.append(given)
            if len(waiting) == 2:
                both.set()
            await both.wait()
            await serving(self, *given, **named)

        monkeypatch.setattr(server.Relay, "_serve", together)
        async with scene() as here:
            source, target = await here.pair()
            for end, peer in ((source, target), (target, source)):
                await end.send(b"first")
                assert await peer.recv() == b"first"

    run(body)


def test_a_second_end_of_a_role_is_refused_and_the_first_one_stays() -> None:
    fixed = time.time()  # both tickets of the same moment: a later one would take the end over

    async def body() -> None:
        async with scene(lambda: fixed) as here:
            source = await here.end("source")
            assert await closed(await here.end("source")) == (server.ENDED, "role_taken")
            target = await here.end("target")
            assert await source.recv() == await target.recv() == server.PAIRED

    run(body)


@pytest.mark.parametrize("paired", [True, False])
def test_a_device_that_comes_back_takes_its_lost_end_over(paired: bool, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    clock = Clock()

    async def body() -> None:
        async with scene(clock) as here:
            lost = await here.end("source")
            target = await here.end("target") if paired else None
            clock.ahead += 2.0
            back = await here.end("source")
            assert await closed(lost) == (server.ENDED, "source_left")
            if target is not None:
                assert await closed(target) == (server.ENDED, "source_left")
            again = await here.end("target")
            assert await back.recv() == await again.recv() == server.PAIRED
            await back.send(b"on")
            assert await again.recv() == b"on"
            assert caplog.text.count("relay.closed") == 1

    run(body)


def test_a_copied_ticket_and_another_device_take_no_end_over() -> None:
    clock = Clock()

    async def body() -> None:
        async with scene(clock) as here:
            copied = {"Authorization": f"Bearer {here.ticket('source')}"}
            source, target = await here.open(copied), await here.end("target")
            assert await closed(await here.open(copied)) == (server.ENDED, "role_taken")
            clock.ahead += 2.0
            other = ticket.issue(
                SIGNER.sign,
                relay=ORIGIN,
                device=OTHER,
                placement=PLACEMENT,
                phase="workspace",
                role="source",
                now=clock(),
            )
            assert await closed(await here.open({"Authorization": f"Bearer {other}"})) == (server.ENDED, "role_taken")
            assert await source.recv() == await target.recv() == server.PAIRED

    run(body)


def test_an_end_waits_for_its_peer_only_so_long(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "PAIR_SECONDS", 0.2)

    async def body() -> None:
        async with scene() as here:
            waiting = await here.end("source")
            for _ in range(8):  # nobody takes them, and they do not hold up the closing
                await waiting.send(b"early")
            started = time.monotonic()
            assert await closed(waiting) == (server.ENDED, "unpaired")
            assert time.monotonic() - started < server.CLOSE_SECONDS / 2
            await empty(here.relay)

    run(body)


def test_an_end_that_leaves_before_its_peer_came_gives_its_role_back() -> None:
    async def body() -> None:
        async with scene() as here:
            await (await here.end("source")).close()
            await empty(here.relay)
            await here.pair()

    run(body)


@pytest.mark.parametrize("bound", ["ENDS", "ENDS_PER_DEVICE"])
def test_an_end_beyond_the_places_is_refused(bound: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, bound, 1)

    async def body() -> None:
        async with scene() as here:
            first = await here.end("source")
            assert await closed(await here.end("source", placement=OTHER)) == (server.ENDED, "busy")
            await first.close()
            await empty(here.relay)
            await here.end("source", placement=OTHER)

    run(body)


class Clock:
    def __init__(self) -> None:
        self.ahead = 0.0

    def __call__(self) -> float:
        return time.time() + self.ahead


def test_a_stream_ends_with_its_ticket_and_a_fresh_one_lets_it_run_on() -> None:
    clock = Clock()

    async def body() -> None:
        async with scene(clock) as here:
            source, target = await here.pair("calls")
            older = here.ticket("source", phase="calls")
            clock.ahead = ticket.OPEN_SECONDS
            await source.send(here.ticket("source", phase="calls"))
            await source.send(older)  # an older one that still opens shortens nothing
            await target.send(here.ticket("target", phase="calls"))
            for end, peer in ((source, target), (target, source)):
                await end.send(b"behind the tickets")
                assert await peer.recv() == b"behind the tickets"
            clock.ahead = ticket.RUN_SECONDS - 1.0
            await source.send(here.ticket("source", phase="calls"))
            await target.send(here.ticket("target", phase="calls"))
            await asyncio.sleep(1.5)
            await source.send(b"goes on")
            assert await target.recv() == b"goes on"
            clock.ahead += ticket.RUN_SECONDS
            here.relay.pairs[(str(PLACEMENT), "calls")].renewed.set()
            assert await closed(source) == await closed(target) == (server.ENDED, "expired")

    run(body)


@pytest.mark.parametrize("renewal", ["nonsense", "other"])
def test_a_text_that_is_no_fresh_ticket_of_the_same_end_ends_the_stream(renewal: str) -> None:
    async def body() -> None:
        async with scene() as here:
            source, target = await here.pair()
            await source.send(here.ticket("target") if renewal == "other" else renewal)
            assert await closed(target) == (server.ENDED, "expired")

    run(body)


@pytest.mark.parametrize("header", [None, "Basic abc", "Bearer", "Bearer abc"])
def test_without_a_valid_ticket_there_is_no_connection(header: str | None) -> None:
    async def body() -> None:
        async with scene() as here:
            with pytest.raises(InvalidStatus) as refused:
                await here.open({} if header is None else {"Authorization": header})
            assert refused.value.response.status_code == 401
            assert not here.relay.pairs

    run(body)


def test_a_message_beyond_the_bound_ends_its_stream() -> None:
    async def body() -> None:
        async with scene() as here:
            source, target = await here.pair()
            await source.send(bytes(server.MAX_MESSAGE + 1))
            assert await closed(target) == (server.ENDED, "source_left")

    run(body)


def _get(port: int, path: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def test_health_counts_and_every_other_path_is_not_found() -> None:
    async def body() -> None:
        async with scene() as here:
            await here.pair()
            status, text = await asyncio.to_thread(_get, here.port, server.HEALTH)
            assert (status, json.loads(text)) == (200, {"status": "ok", "ends": 2, "pairs": 1})
            assert await asyncio.to_thread(_get, here.port, "/") == (404, "not_found\n")

    run(body)


def test_the_log_names_the_end_of_a_stream_and_never_a_ticket(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)

    async def body() -> None:
        async with scene() as here:
            source, target = await here.pair()
            await source.send(b"12345")
            await target.recv()
            await source.close()
            await empty(here.relay)
            assert "paired=True reason=source_left" in caplog.text
            assert "bytes=5" in caplog.text
            assert here.ticket("source").split(".")[0] not in caplog.text

    run(body)


GOOD = {"AGENT_RELAY_ORIGIN": ORIGIN, "AGENT_RELAY_HUB_KEY": SIGNER.public_key.hex()}


def test_the_settings_have_defaults_only_for_the_address() -> None:
    found = server.settings(GOOD)
    assert (found.origin, found.host, found.port) == (ORIGIN, "0.0.0.0", 8790)
    assert found.key.public_bytes_raw() == SIGNER.public_key


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AGENT_RELAY_ORIGIN", ""),
        ("AGENT_RELAY_ORIGIN", "https://relay.example.test"),
        ("AGENT_RELAY_ORIGIN", "wss://relay.example.test/path"),
        ("AGENT_RELAY_HUB_KEY", ""),
        ("AGENT_RELAY_HUB_KEY", "AB" * 32),
        ("AGENT_RELAY_PORT", "0"),
        ("AGENT_RELAY_PORT", "70000"),
        ("AGENT_RELAY_PORT", "x"),
    ],
)
def test_a_missing_or_malformed_setting_stops_the_start(name: str, value: str) -> None:
    with pytest.raises(server.SettingInvalid, match=name):
        server.settings({**GOOD, name: value})


def _process(environ: dict[str, str]) -> subprocess.Popen[str]:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENT_RELAY_")}
    return subprocess.Popen(
        [sys.executable, "-m", "agent_hub.relay.server"],
        env={**kept, "PYTHONPATH": os.pathsep.join(sys.path), **environ},
        stderr=subprocess.PIPE,
        text=True,
    )


def test_the_process_starts_and_stops_on_a_signal_and_refuses_a_bad_setting() -> None:
    with _process({}) as refused:
        assert refused.wait(30) == 2
        assert refused.stderr is not None
        assert "AGENT_RELAY_ORIGIN" in refused.stderr.read()
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = str(free.getsockname()[1])
    with _process({**GOOD, "AGENT_RELAY_HOST": "127.0.0.1", "AGENT_RELAY_PORT": port}) as running:
        try:
            assert running.stderr is not None
            assert any("relay.started" in line for line in running.stderr)
            running.send_signal(signal.SIGTERM)
            assert running.wait(30) == 0
        finally:
            running.kill()


def test_an_answer_to_an_end_that_left_does_not_hold_back_what_it_sent() -> None:
    """The source sends and leaves at once; the target still answers it meanwhile and gets everything all the same."""

    async def body() -> None:
        async with scene() as here:
            source, target = await here.pair()
            sent = [bytes([index]) * 30_000 for index in range(40)]
            leaving = asyncio.ensure_future(_send_and_leave(source, sent))
            got = []
            for _ in sent:
                got.append(await target.recv())
                await target.send(b"answer")
            assert got == sent
            started = time.monotonic()
            assert await closed(target) == (server.ENDED, "source_left")
            assert time.monotonic() - started < server.CLOSE_SECONDS / 2
            await leaving
            await empty(here.relay)

    run(body)


def test_a_fault_of_the_relay_itself_closes_the_end_and_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fails(*_args: object, **_named: object) -> None:
        raise RuntimeError("a fault")

    async def body() -> None:
        async with scene() as here:
            monkeypatch.setattr(here.relay, "_pump", fails)
            await closed(await here.end("source"))
            await empty(here.relay)

    run(body)
    assert "a fault" in caplog.text


@pytest.mark.parametrize("gone", ["target", "source"])
def test_a_peer_that_is_gone_when_both_are_told_ends_the_pair(gone: str) -> None:
    told: list[str] = []

    class Told:
        def __init__(self, role: str) -> None:
            self.role = role

        async def send(self, _message: str) -> None:
            if self.role == gone:
                raise ConnectionClosed(None, None)
            told.append(self.role)

    async def body() -> None:
        relay = server.Relay(key=PRIVATE.public_key(), origin=ORIGIN)
        pair = server.Pair(0.0)
        pair.ends = {"source": Told("source"), "target": Told("target")}  # type: ignore[dict-item]
        text = Scene(relay, 0).ticket("target")
        found = ticket.check(text, key=PRIVATE.public_key(), relay=ORIGIN, now=relay.clock())
        await relay._pump(pair.ends["target"], found, pair, second=True)
        assert (pair.reason, pair.paired.is_set()) == (f"{gone}_left", False)

    run(body)
    assert told == (["target"] if gone == "source" else [])  # a source that heard it would report a pairing
