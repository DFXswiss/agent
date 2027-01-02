"""The WebSocket client of the agent tool for the VNC tunnel (ADR-106 section 3; RFC 6455, standard library only: the
tool reaches no third-party package beyond `httpx` and `cryptography`).

`connect(url, headers)` opens `ws://` or `wss://` (TLS with the system's trust store, also `SSL_CERT_FILE`), sends the
upgrade request with the given signed headers and checks the answer: status 101 and the `Sec-WebSocket-Accept` of its
key, else `HandshakeFailed`. No redirect is followed and no proxy is used. The socket sends one unfragmented, masked
message per `send` (binary for bytes, text for a string) and `recv` returns the next complete message (fragments
joined, at most `MAX_MESSAGE` bytes); a ping is answered with a pong, a pong is passed over. A close, a message that is
too large, a frame of an unknown kind or a connection that ends make `recv` and `send` raise `SocketClosed`. Leaving
the context sends a close frame and closes the connection.

`open_blocking(url, open_timeout=, max_size=)` is the same protocol without asyncio, for the laptop bridge's
connection to the developer protocol of the owner's Chrome (`hostchrome`, ADR-904 S4b): `ws://` only, no extra header,
no `Origin`, no proxy. `BlockingSocket.recv(timeout)` returns the next complete message (at most `max_size` bytes) or
raises `TimeoutError` when none is complete in `timeout` seconds; bytes already read stay for the next call. Every other
end - a close, a refused handshake, a message that is too large, a frame the server may not send, a connection that
ends - raises `Closed`, an `OSError`; from then on every `recv` and `send` raises it with the same reason, also when
messages arrived behind the end (RFC 6455 section 7.1.7). Leaving the context sends a close frame and closes the
connection.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import socket as stdsocket
import ssl
import struct
import time
from collections.abc import AsyncIterator, Callable, Mapping
from types import TracebackType
from typing import NoReturn
from urllib.parse import SplitResult, urlsplit

from agent_runner.vnc.tunnel import SocketClosed

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TIMEOUT = 10.0
HEAD_BYTES = 16 * 1024
MAX_MESSAGE = 64 * 1024
TEXT, BINARY, CLOSE, PING, PONG, CONTINUATION = 1, 2, 8, 9, 10, 0


class HandshakeFailed(Exception):
    """The hub did not accept the upgrade (`status`, or 0 for an answer that is no WebSocket upgrade)."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


def accept_of(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")


def frame(opcode: int, payload: bytes) -> bytes:
    """One final, masked client frame."""
    mask = os.urandom(4)
    size = len(payload)
    if size < 126:
        head = struct.pack(">BB", 0x80 | opcode, 0x80 | size)
    elif size < 65536:
        head = struct.pack(">BBH", 0x80 | opcode, 0x80 | 126, size)
    else:
        head = struct.pack(">BBQ", 0x80 | opcode, 0x80 | 127, size)
    keystream = (mask * (size // 4 + 1))[:size]
    masked = (int.from_bytes(payload, "big") ^ int.from_bytes(keystream, "big")).to_bytes(size, "big")
    return head + mask + masked


class ClientSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.closed = False

    async def handshake(self, parts: SplitResult, headers: Mapping[str, str]) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        lines = [
            f"GET {target} HTTP/1.1",
            f"Host: {parts.netloc}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
            *(f"{name}: {value}" for name, value in headers.items()),
        ]
        self.writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        try:
            head = await asyncio.wait_for(self.reader.readuntil(b"\r\n\r\n"), TIMEOUT)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            raise HandshakeFailed(0) from None
        status_line, *fields = head.decode("latin-1").split("\r\n")
        parts_of_status = status_line.split(" ", 2)
        status = int(parts_of_status[1]) if len(parts_of_status) > 1 and parts_of_status[1].isdigit() else 0
        if status != 101:
            raise HandshakeFailed(status)
        answer = {name.strip().lower(): value.strip() for name, _, value in (f.partition(":") for f in fields if f)}
        if answer.get("sec-websocket-accept") != accept_of(key):
            raise HandshakeFailed(0)

    async def send(self, message: bytes | str) -> None:
        if self.closed:
            raise SocketClosed
        data, opcode = (message, BINARY) if isinstance(message, bytes) else (message.encode("utf-8"), TEXT)
        await self._write(frame(opcode, data))

    async def _write(self, data: bytes) -> None:
        try:
            self.writer.write(data)
            await self.writer.drain()
        except ConnectionError:
            self.closed = True
            raise SocketClosed from None

    async def _frame(self) -> tuple[bool, int, bytes]:
        first, second = await self.reader.readexactly(2)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack(">H", await self.reader.readexactly(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", await self.reader.readexactly(8))[0]
        if second & 0x80 or size > MAX_MESSAGE:  # a server never masks; nothing larger than a message is taken
            raise SocketClosed
        return bool(first & 0x80), first & 0x0F, await self.reader.readexactly(size)

    async def recv(self) -> bytes | str:
        if self.closed:
            raise SocketClosed
        parts: list[bytes] = []
        kind = None
        try:
            while True:
                final, opcode, payload = await self._frame()
                if opcode == PING:
                    await self._write(frame(PONG, payload))
                    continue
                if opcode == PONG:
                    continue
                if opcode not in (TEXT, BINARY, CONTINUATION) or (opcode == CONTINUATION) != bool(parts):
                    raise SocketClosed
                kind = kind or opcode
                parts.append(payload)
                if sum(len(part) for part in parts) > MAX_MESSAGE:
                    raise SocketClosed
                if final:
                    data = b"".join(parts)
                    return data if kind == BINARY else data.decode("utf-8")
        except (asyncio.IncompleteReadError, ConnectionError, UnicodeDecodeError, SocketClosed):
            await self.close()
            raise SocketClosed from None

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            with contextlib.suppress(ConnectionError, RuntimeError):
                self.writer.write(frame(CLOSE, struct.pack(">H", 1000)))
                await self.writer.drain()
        self.writer.close()
        with contextlib.suppress(ConnectionError, ssl.SSLError):
            await self.writer.wait_closed()


@contextlib.asynccontextmanager
async def connect(
    url: str, headers: Mapping[str, str], *, start: Callable[[], None] = lambda: None
) -> AsyncIterator[ClientSocket]:
    """The open WebSocket of `url` (module docstring); `start` is called right before its connection begins, and what it
    raises leaves it closed."""
    parts = urlsplit(url)
    secure = parts.scheme == "wss"
    if parts.scheme not in ("ws", "wss") or not parts.hostname:
        raise ValueError("a ws:// or wss:// URL")
    port = parts.port or (443 if secure else 80)
    context = ssl.create_default_context() if secure else None
    start()
    opening = asyncio.open_connection(
        parts.hostname, port, ssl=context, server_hostname=parts.hostname if secure else None, limit=HEAD_BYTES
    )
    reader, writer = await asyncio.wait_for(opening, TIMEOUT)
    socket = ClientSocket(reader, writer)
    try:
        await socket.handshake(parts, headers)
        yield socket
    finally:
        await socket.close()


class Closed(OSError):
    """The connection of a `BlockingSocket` ended or never opened (module docstring)."""


READ_BYTES = 256 * 1024
"""Bytes asked of the socket per read of a `BlockingSocket`."""
CLOSE_TIMEOUT = 1.0
"""Seconds the close frame may take to leave."""


class BlockingSocket:
    """An open WebSocket without asyncio (`open_blocking`, module docstring): every complete frame is taken from
    `buffer`, so a `recv` that runs out of time loses nothing."""

    def __init__(self, sock: stdsocket.socket, max_size: int, buffer: bytes = b"") -> None:
        self.sock = sock
        self.max_size = max_size
        self.buffer = bytearray(buffer)
        self.parts: list[bytes] = []
        self.kind = 0
        """The kind of the message whose fragments `parts` holds (0: none started)."""
        self.closed = False
        self.reason = "closed"
        """Why the connection ended (`Closed`): `closed` (closed here), `refused`, `lost` or `ended` (by the server)."""

    def __enter__(self) -> BlockingSocket:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.close()

    def send(self, message: bytes | str) -> None:
        data, opcode = (message, BINARY) if isinstance(message, bytes) else (message.encode("utf-8"), TEXT)
        self._write(frame(opcode, data))

    def _write(self, data: bytes) -> None:
        if self.closed:
            raise Closed(self.reason)
        try:
            self.sock.settimeout(TIMEOUT)
            self.sock.sendall(data)
        except OSError:
            self._end("lost")
            raise Closed("lost") from None

    def recv(self, timeout: float | None = None) -> bytes | str:
        """The next complete message; `TimeoutError` when none is complete within `timeout` seconds (None: no limit;
        0: only of what has arrived already). Once the connection ended, `Closed` with its reason: what was read behind
        the end is never handed out (RFC 6455 section 7.1.7)."""
        if self.closed:
            raise Closed(self.reason)
        until = None if timeout is None else time.monotonic() + timeout
        while True:
            message = self._message()
            if message is not None:
                return message
            self._fill(until)

    def _fill(self, until: float | None) -> None:
        left = None if until is None else max(until - time.monotonic(), 0.0)
        try:
            self.sock.settimeout(left)  # 0: only what has arrived already
            chunk = self.sock.recv(READ_BYTES)
        except OSError as error:
            if isinstance(error, TimeoutError | BlockingIOError):
                raise TimeoutError from None  # nothing complete in time: the connection stays
            self._end("lost")
            raise Closed("lost") from None
        if not chunk:
            self._end("ended")
            raise Closed("ended")
        self.buffer += chunk

    def _message(self) -> bytes | str | None:
        """The next complete message of `buffer`, answering pings and passing over pongs; None while it is not
        complete."""
        while (taken := self._frame()) is not None:
            final, opcode, payload = taken
            if opcode == PING:
                self._write(frame(PONG, payload))
                continue
            if opcode == PONG:
                continue
            if opcode not in (TEXT, BINARY, CONTINUATION) or (opcode == CONTINUATION) != bool(self.kind):
                self._refuse()
            self.kind = self.kind or opcode
            self.parts.append(payload)
            if sum(len(part) for part in self.parts) > self.max_size:
                self._refuse()
            if final:
                data, kind = b"".join(self.parts), self.kind
                self.parts, self.kind = [], 0
                if kind == BINARY:
                    return data
                try:
                    return data.decode("utf-8")
                except UnicodeDecodeError:
                    self._refuse()
        return None

    def _frame(self) -> tuple[bool, int, bytes] | None:
        """The next frame of `buffer`, taken out of it; None while it is not complete."""
        buffer = self.buffer
        if len(buffer) < 2:
            return None
        first, second = buffer[0], buffer[1]
        size, start = second & 0x7F, 2
        if size == 126:
            if len(buffer) < 4:
                return None
            size, start = struct.unpack(">H", buffer[2:4])[0], 4
        elif size == 127:
            if len(buffer) < 10:
                return None
            size, start = struct.unpack(">Q", buffer[2:10])[0], 10
        if second & 0x80 or size > self.max_size:  # a server never masks; nothing larger than a message is taken
            self._refuse()
        if len(buffer) < start + size:
            return None
        payload = bytes(buffer[start : start + size])
        del buffer[: start + size]
        return bool(first & 0x80), first & 0x0F, payload

    def _refuse(self) -> NoReturn:
        """A frame the server may not send, or more than `max_size`: the connection ends."""
        self.reason = "refused"
        self.close()
        raise Closed("refused")

    def _end(self, reason: str) -> None:
        self.closed = True
        self.reason = reason
        self.sock.close()

    def close(self) -> None:
        """Send a close frame (once, at most `CLOSE_TIMEOUT`) and close the connection."""
        if not self.closed:
            self.closed = True
            with contextlib.suppress(OSError):
                self.sock.settimeout(CLOSE_TIMEOUT)
                self.sock.sendall(frame(CLOSE, struct.pack(">H", 1000)))
        self.sock.close()


def open_blocking(url: str, *, open_timeout: float, max_size: int) -> BlockingSocket:
    """The open WebSocket of the `ws://` address `url` (module docstring); `TimeoutError` when the connection and the
    upgrade take longer than `open_timeout` seconds."""
    parts = urlsplit(url)
    if parts.scheme != "ws" or not parts.hostname:
        raise ValueError("a ws:// URL")
    until = time.monotonic() + open_timeout
    sock = stdsocket.create_connection((parts.hostname, parts.port or 80), timeout=open_timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        request = (
            f"GET {target} HTTP/1.1\r\nHost: {parts.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(request.encode("latin-1"))
        head = bytearray()
        while b"\r\n\r\n" not in head:
            if len(head) > HEAD_BYTES:
                raise Closed("handshake")
            sock.settimeout(max(until - time.monotonic(), 0.001))
            chunk = sock.recv(HEAD_BYTES)
            if not chunk:
                raise Closed("handshake")
            head += chunk
        answer, _, rest = bytes(head).partition(b"\r\n\r\n")
        status_line, *fields = answer.decode("latin-1").split("\r\n")
        found = {name.strip().lower(): value.strip() for name, _, value in (f.partition(":") for f in fields)}
        if status_line.split(" ")[1:2] != ["101"] or found.get("sec-websocket-accept") != accept_of(key):
            raise Closed("handshake")
    except BaseException:
        sock.close()
        raise
    return BlockingSocket(sock, max_size, rest)
