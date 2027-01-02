"""The agent tool's WebSocket client of the VNC tunnel (`agent_platform.wsclient`, RFC 6455, ADR-106 section 3)
against a real `websockets` server and a scripted raw server on the loopback: the signed upgrade, binary and text
messages, fragments, ping and pong, TLS with the CA of `SSL_CERT_FILE`, every refused handshake and every frame that
closes the socket. The blocking client of the laptop bridge (`open_blocking`, `BlockingSocket`) the same way, against
a real `websockets` server, a scripted raw server and a socket pair: messages that arrive in parts, the timeout of a
`recv` that loses nothing, every refused handshake and every frame that ends the connection."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import socket
import ssl
import struct
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve
from websockets.sync.server import ServerConnection as SyncServerConnection
from websockets.sync.server import serve as sync_serve

from agent_doubles.mail.testca import DoubleCA
from agent_platform import wsclient
from agent_platform.wsclient import (
    HEAD_BYTES,
    MAX_MESSAGE,
    BlockingSocket,
    ClientSocket,
    Closed,
    HandshakeFailed,
    accept_of,
    connect,
    frame,
    open_blocking,
)
from agent_runner.vnc.tunnel import SocketClosed

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


@asynccontextmanager
async def ws_server(handler: Callable[[ServerConnection], Awaitable[None]], **options: Any) -> AsyncIterator[int]:
    async with serve(handler, "127.0.0.1", 0, max_size=2**20, **options) as server:
        yield int(next(iter(server.sockets)).getsockname()[1])


def test_messages_both_ways_with_fragments_ping_and_the_signed_headers() -> None:
    seen: list[Any] = []

    async def handler(ws: ServerConnection) -> None:
        seen.append(ws.request.headers.get("Agent-Key") if ws.request is not None else None)
        seen.append(await ws.recv())
        seen.append(await ws.recv())
        pong = await ws.ping(b"p")
        await ws.send([b"ab", b"cd"])  # one message in two fragments
        await pong
        await ws.send("text" * 100)

    async def main() -> None:
        async with ws_server(handler) as port, connect(f"ws://127.0.0.1:{port}/v1/vnc/x?y=1", {"Agent-Key": "k"}) as ws:
            await ws.send(b"\x00\x01")
            await ws.send("paired?")
            assert await ws.recv() == b"abcd"
            assert await ws.recv() == "text" * 100
            with pytest.raises(SocketClosed):
                await ws.recv()  # the handler ended: the server closed
            with pytest.raises(SocketClosed):
                await ws.send(b"late")
            with pytest.raises(SocketClosed):
                await ws.recv()

    asyncio.run(main())
    assert seen[0] == "k"
    assert seen[1:] == [b"\x00\x01", "paired?"]


def test_tls_with_the_ca_of_ssl_cert_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ca = DoubleCA.create(tmp_path / "ca")
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.ca_file))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ca.cert_file, ca.key_file)

    async def handler(ws: ServerConnection) -> None:
        await ws.send(await ws.recv())

    async def main() -> None:
        async with ws_server(handler, ssl=context) as port, connect(f"wss://localhost:{port}/t", {}) as ws:
            await ws.send(b"secure")
            assert await ws.recv() == b"secure"

    asyncio.run(main())


@asynccontextmanager
async def raw_server(answer: Callable[[str], bytes]) -> AsyncIterator[int]:
    """A server that reads the upgrade request and writes `answer(key)`, then closes."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        key = next(line.split(":", 1)[1].strip() for line in head.split("\r\n") if line.startswith("Sec-WebSocket-Key"))
        writer.write(answer(key))
        await writer.drain()
        await asyncio.sleep(0.05)
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield int(server.sockets[0].getsockname()[1])
    finally:
        server.close()


def upgraded(key: str, *frames: bytes) -> bytes:
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    head = f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
    return head.encode() + b"".join(frames)


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (lambda key: b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n", 403),
        (lambda key: b"nonsense\r\n\r\n", 0),
        (lambda key: b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: wrong\r\n\r\n", 0),
        (lambda key: b"HTTP/1.1 101", 0),
    ],
)
def test_a_refused_or_foreign_handshake_fails(answer: Callable[[str], bytes], status: int) -> None:
    async def main() -> None:
        async with raw_server(answer) as port:
            with pytest.raises(HandshakeFailed) as failed:
                async with connect(f"ws://127.0.0.1:{port}/v1/vnc/x", {}):
                    pass
            assert failed.value.status == status

    asyncio.run(main())


def test_a_connection_starts_only_when_its_caller_still_wants_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller is asked after the TLS context is made and before the connection begins."""
    steps = list[str]()

    def start() -> None:
        steps.append("start")
        raise TimeoutError

    async def opening(*_: Any, **_named: Any) -> Any:
        steps.append("connection")
        raise OSError

    monkeypatch.setattr(ssl, "create_default_context", lambda: steps.append("context"))
    monkeypatch.setattr(asyncio, "open_connection", opening)

    async def main() -> None:
        with pytest.raises(TimeoutError):
            async with connect("wss://127.0.0.1/x", {}, start=start):
                pass

    asyncio.run(main())
    assert steps == ["context", "start"]


def test_only_websocket_addresses_are_opened() -> None:
    async def main() -> None:
        with pytest.raises(ValueError, match="ws:// or wss://"):
            async with connect("http://127.0.0.1/x", {}):
                pass

    asyncio.run(main())


@pytest.mark.parametrize(
    "frames",
    [
        [b"\x82\x81abcdX"],  # a masked server frame
        [b"\x83\x00"],  # an unknown kind
        [b"\x80\x01x"],  # a continuation without a start
        [b"\x02\x01a", b"\x82\x01b"],  # a new message inside a fragmented one
        [b"\x82\x7f" + struct.pack(">Q", MAX_MESSAGE + 1)],  # too large (64-bit length)
        [b"\x02\x7e" + struct.pack(">H", 40000) + b"x" * 40000, b"\x80\x7e" + struct.pack(">H", 40000) + b"y" * 40000],
        [b"\x81\x02\xff\xfe"],  # a text that is no UTF-8
        [b"\x88\x02\x03\xe8"],  # a close
        [b"\x82"],  # the connection ends inside a frame
    ],
)
def test_frames_that_close_the_socket(frames: list[bytes]) -> None:
    async def main() -> None:
        async with (
            raw_server(lambda key: upgraded(key, *frames)) as port,
            connect(f"ws://127.0.0.1:{port}/x", {}) as ws,
        ):
            with pytest.raises(SocketClosed):
                await ws.recv()

    asyncio.run(main())


def test_a_pong_is_passed_over_and_a_medium_message_is_read() -> None:
    medium = b"m" * 300

    async def main() -> None:
        frames = (b"\x8a\x00", b"\x82\x7e" + struct.pack(">H", len(medium)) + medium)
        async with (
            raw_server(lambda key: upgraded(key, *frames)) as port,
            connect(f"ws://127.0.0.1:{port}/x", {}) as ws,
        ):
            assert await ws.recv() == medium

    asyncio.run(main())


class BrokenWriter:
    """A writer whose peer is gone."""

    def __init__(self, error: type[BaseException] = ConnectionResetError) -> None:
        self.error = error
        self.closed = False

    def write(self, data: bytes) -> None:
        raise self.error

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        raise ConnectionResetError


def test_a_gone_peer_closes_the_socket_and_close_is_quiet() -> None:
    async def main() -> None:
        socket = ClientSocket(asyncio.StreamReader(), BrokenWriter())  # type: ignore[arg-type]
        with pytest.raises(SocketClosed):
            await socket.send(b"x")
        assert socket.closed
        await socket.close()
        quiet = ClientSocket(asyncio.StreamReader(), BrokenWriter(RuntimeError))  # type: ignore[arg-type]
        await quiet.close()
        assert quiet.closed

    asyncio.run(main())


def test_frames_of_every_length_are_masked() -> None:
    for size, head in ((5, 2), (300, 4), (70000, 10)):
        built = frame(2, b"z" * size)
        assert built[0] == 0x82
        assert built[1] & 0x80
        mask = built[head : head + 4]
        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(built[head + 4 :]))
        assert payload == b"z" * size
    assert accept_of("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="  # RFC 6455 section 1.3
    assert wsclient.TIMEOUT > 0


# --- the blocking client of the laptop bridge (`open_blocking`) ---


def unmasked(data: bytes) -> tuple[int, bytes]:
    """The opcode and payload of one short masked client frame."""
    size = data[1] & 0x7F
    mask = data[2:6]
    return data[0] & 0x0F, bytes(byte ^ mask[index % 4] for index, byte in enumerate(data[6 : 6 + size]))


def test_blocking_messages_both_ways_with_fragments_ping_and_the_close() -> None:
    seen: list[Any] = []

    def handler(ws: SyncServerConnection) -> None:
        seen.append(ws.request.path if ws.request is not None else None)
        seen.append(ws.request.headers.get("Origin") if ws.request is not None else None)
        seen.append(ws.recv())
        seen.append(ws.recv())
        ws.ping(b"p")
        ws.send([b"ab", b"cd"])  # one message in two fragments
        ws.send("text" * 100)
        ws.send(b"z" * 70000)  # a 64-bit length

    with sync_serve(handler, "127.0.0.1", 0, max_size=2**20) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.socket.getsockname()[1]
        with open_blocking(f"ws://127.0.0.1:{port}/devtools/browser/x", open_timeout=5, max_size=2**20) as ws:
            ws.send(b"\x00\x01")
            ws.send("paired?")
            assert ws.recv(timeout=5) == b"abcd"
            assert ws.recv(timeout=5) == "text" * 100
            assert ws.recv() == b"z" * 70000  # no time limit
            with pytest.raises(Closed):
                ws.recv(timeout=5)  # the handler ended: the server closed
            with pytest.raises(Closed):
                ws.send("late")
            with pytest.raises(Closed):
                ws.recv(timeout=5)
        server.shutdown()
        thread.join()
    assert seen == ["/devtools/browser/x", None, b"\x00\x01", "paired?"]


@contextmanager
def raw_blocking_server(answer: Callable[[str], bytes], hold: bool = True) -> Iterator[tuple[int, list[str]]]:
    """A server for one connection that reads the upgrade request (kept in the list), writes `answer(key)` and holds the
    connection until the client closes it (`hold`) or closes it at once."""
    listener = socket.create_server(("127.0.0.1", 0))
    heads: list[str] = []

    def handle() -> None:
        connection, _ = listener.accept()
        with connection:
            head = b""
            while b"\r\n\r\n" not in head:
                head += connection.recv(4096)
            text = head.decode()
            heads.append(text)
            key = next(line.split(":", 1)[1].strip() for line in text.split("\r\n") if line.startswith("Sec-WebSocket"))
            connection.sendall(answer(key))
            connection.settimeout(5)
            with contextlib.suppress(OSError):
                while hold and connection.recv(4096):
                    pass

    thread = threading.Thread(target=handle, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1], heads
    finally:
        thread.join(10)
        listener.close()


def test_blocking_frames_that_came_with_the_upgrade_and_the_target_of_an_address_without_path() -> None:
    with (
        raw_blocking_server(lambda key: upgraded(key, b"\x81\x02ok")) as (port, heads),
        open_blocking(f"ws://127.0.0.1:{port}?a=1", open_timeout=5, max_size=100) as ws,
    ):
        assert ws.recv(timeout=5) == "ok"
    assert heads[0].startswith("GET /?a=1 HTTP/1.1\r\n")
    assert f"Host: 127.0.0.1:{port}\r\n" in heads[0]
    assert "Sec-WebSocket-Version: 13\r\n" in heads[0]


@pytest.mark.parametrize(
    "answer",
    [
        lambda key: b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n",
        lambda key: b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: wrong\r\n\r\n",
        lambda key: b"HTTP/1.1 101 Switching Protocols\r\n\r\n",
        lambda key: b"nonsense\r\n\r\n",
        lambda key: b"HTTP/1.1 101",  # the server ends inside the head
        lambda key: b"x" * (HEAD_BYTES + 2),  # a head without an end
    ],
)
def test_a_refused_or_foreign_blocking_handshake_is_closed(answer: Callable[[str], bytes]) -> None:
    with raw_blocking_server(answer, hold=False) as (port, _), pytest.raises(Closed):
        open_blocking(f"ws://127.0.0.1:{port}/x", open_timeout=5, max_size=100)


def test_a_blocking_handshake_without_an_answer_times_out() -> None:
    listener = socket.create_server(("127.0.0.1", 0))
    try:
        with pytest.raises(TimeoutError):
            open_blocking(f"ws://127.0.0.1:{listener.getsockname()[1]}/x", open_timeout=0.2, max_size=100)
    finally:
        listener.close()


@pytest.mark.parametrize("url", ["http://127.0.0.1/x", "wss://127.0.0.1/x", "ws:///x"])
def test_only_plain_websocket_addresses_are_opened_blocking(url: str) -> None:
    with pytest.raises(ValueError, match="ws://"):
        open_blocking(url, open_timeout=1, max_size=100)


@contextmanager
def socket_pair(max_size: int = 100, buffer: bytes = b"") -> Iterator[tuple[BlockingSocket, socket.socket]]:
    """A `BlockingSocket` on one end of a socket pair (with `buffer` already read) and the server's raw end."""
    mine, theirs = socket.socketpair()
    with BlockingSocket(mine, max_size, buffer) as ws, theirs:
        yield ws, theirs


@pytest.mark.parametrize(
    ("start", "rest", "message"),
    [
        (b"", b"\x82\x01a", b"a"),
        (b"\x82", b"\x01a", b"a"),  # the second byte of the head missing
        (b"\x82\x7e\x01", b"\x2c" + b"m" * 300, b"m" * 300),  # a 16-bit length in parts
        (b"\x82\x7f\x00", b"\x00\x00\x00\x00\x00\x00\x50" + b"l" * 80, b"l" * 80),  # a 64-bit length in parts
        (b"\x81\x05he", b"llo", "hello"),  # the payload in parts
        (b"\x01\x02ab", b"\x80\x02cd", "abcd"),  # a text in two fragments
    ],
)
def test_a_blocking_recv_that_runs_out_of_time_loses_nothing(start: bytes, rest: bytes, message: bytes | str) -> None:
    with socket_pair(max_size=1000, buffer=start) as (ws, theirs):
        with pytest.raises(TimeoutError):
            ws.recv(timeout=0)  # no time at all
        if start:
            with pytest.raises(TimeoutError):
                ws.recv(timeout=0.05)  # the socket's own timeout
        theirs.sendall(rest)
        assert ws.recv(timeout=5) == message
        assert not ws.closed
        theirs.sendall(start + rest)
        assert ws.recv(timeout=0) == message  # what has arrived already is read without waiting


def test_a_blocking_ping_is_answered_and_a_pong_passed_over() -> None:
    with socket_pair() as (ws, theirs):
        theirs.sendall(b"\x89\x01p" + b"\x8a\x00" + b"\x82\x01b")
        assert ws.recv(timeout=5) == b"b"
        theirs.settimeout(5)
        assert unmasked(theirs.recv(64)) == (wsclient.PONG, b"p")


@pytest.mark.parametrize(
    "frames",
    [
        b"\x82\x81abcdX",  # a masked server frame
        b"\x83\x00",  # an unknown kind
        b"\x88\x02\x03\xe8",  # a close
        b"\x80\x01x",  # a continuation without a start
        b"\x02\x01a\x82\x01b",  # a new message inside a fragmented one
        b"\x82\x7e" + struct.pack(">H", 101),  # larger than the limit (16-bit length)
        b"\x82\x7f" + struct.pack(">Q", 2**40),  # larger than the limit (64-bit length)
        b"\x02\x40" + b"x" * 64 + b"\x80\x40" + b"y" * 64,  # fragments larger than the limit together
        b"\x81\x02\xff\xfe",  # a text that is no UTF-8
    ],
)
def test_blocking_frames_that_end_the_connection(frames: bytes) -> None:
    with socket_pair() as (ws, theirs):
        theirs.sendall(frames)
        with pytest.raises(Closed):
            ws.recv(timeout=5)
        assert ws.closed
        theirs.settimeout(5)
        assert unmasked(theirs.recv(64)) == (wsclient.CLOSE, struct.pack(">H", 1000))
        with pytest.raises(Closed):
            ws.recv(timeout=5)


BEHIND = b"\x82\x01b"
"""A complete message that arrived behind the end of the connection."""


@pytest.mark.parametrize(
    "ending",
    [
        b"\x88\x02\x03\xe8",  # the server's close
        b"\x83\x00",  # a refused frame: an unknown kind
        b"\x81\x02\xff\xfe",  # a refused frame: a text that is no UTF-8
    ],
)
def test_nothing_behind_the_end_of_a_blocking_connection_is_handed_out(ending: bytes) -> None:
    """Review 2 of #1105 at 8379f042: the message behind the end was returned by the next `recv`."""
    with socket_pair(buffer=ending + BEHIND) as (ws, _):
        with pytest.raises(Closed, match=r"^refused$"):
            ws.recv(timeout=5)
        with pytest.raises(Closed, match=r"^refused$"):
            ws.recv(timeout=5)  # not b"b"
        with pytest.raises(Closed, match=r"^refused$"):
            ws.send(b"late")
        assert ws.buffer == bytearray(BEHIND)  # still unread


def test_nothing_read_before_the_own_close_is_handed_out_after_it() -> None:
    with socket_pair(buffer=b"\x82\x01a" + BEHIND) as (ws, _):
        ws.close()
        for _ in range(2):
            with pytest.raises(Closed, match=r"^closed$"):
                ws.recv(timeout=0)


def test_a_blocking_connection_the_server_ends() -> None:
    with socket_pair() as (ws, theirs):
        theirs.close()
        with pytest.raises(Closed, match=r"^ended$"):
            ws.recv(timeout=5)
        assert ws.closed
        with pytest.raises(Closed, match=r"^ended$"):
            ws.recv(timeout=5)
        with pytest.raises(Closed, match=r"^ended$"):
            ws.send(b"late")


class GoneSocket:
    """A socket whose peer is gone: every read and write fails."""

    def __init__(self) -> None:
        self.closed = 0

    def settimeout(self, value: float | None) -> None:
        return None

    def recv(self, size: int) -> bytes:
        raise ConnectionResetError

    def sendall(self, data: bytes) -> None:
        raise BrokenPipeError

    def close(self) -> None:
        self.closed += 1


def test_a_gone_peer_ends_the_blocking_connection_and_close_is_quiet() -> None:
    reading = GoneSocket()
    ws = BlockingSocket(reading, 100)  # type: ignore[arg-type]
    with pytest.raises(Closed, match=r"^lost$"):
        ws.recv(timeout=1)
    assert ws.closed
    assert reading.closed == 1
    with pytest.raises(Closed, match=r"^lost$"):
        ws.recv(timeout=1)
    writing = BlockingSocket(GoneSocket(), 100)  # type: ignore[arg-type]
    with pytest.raises(Closed):
        writing.send("x")
    assert writing.closed
    quiet = GoneSocket()
    with BlockingSocket(quiet, 100) as closing:  # type: ignore[arg-type]
        pass
    assert closing.closed
    assert quiet.closed == 1
