"""A WebSocket at the hub in session mode (05-runner.md section 17.2a, ADR-5546).

In a session the tool has no network (`agent_platform.relay`), so the tunnel of a screen cannot be a connection of its
own. `connect(url, headers)` is the session's form of `wsclient.connect`: it asks the guest's relay socket to open the
socket at the hub with the tool's signed upgrade headers (op `stream.open {target, headers}`; the guest journals it,
the runner opens the socket at its hub) and returns a socket of the same two calls, `send` and `recv`
(`agent_runner.vnc.tunnel.Socket`), whose messages travel through the guest (ops `stream.send` and `stream.recv`, a
long poll). A message is `{"b": <b64u>}` (binary) or `{"t": <text>}`. Nothing on the way can read or forge a record of
a screen: the tunnel's key is sealed to the tool by the device (`agent_runner.vnc.tunnel`).

How an open that fails is told:

- the hub answered the upgrade with another status than 101: `wsclient.HandshakeFailed(status)`, as outside a session;
- the guest or the runner refused the stream (no claimed orchestrator, a target that is no tunnel, too many streams):
  `wsclient.HandshakeFailed(0)`;
- the hub, the runner or the relay socket could not be reached, or did not answer in time: `Unreachable`, an
  `OSError` - never a refusal.

A socket that ends raises `SocketClosed` from `recv` and `send`; `reason` then names why (`closed`, `unreachable`,
`abandoned`, `overflow`, `ended`, or `lost` when the relay socket itself broke). A `recv` that is cancelled loses its
place in the stream, so the socket is closed with it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any
from urllib.parse import urlsplit

from agent_platform.relay import MAX_LINE, REQUEST_HEADERS, TIMEOUT_S, relay_path
from agent_platform.wsclient import HandshakeFailed
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.vnc.tunnel import SocketClosed

RECV_WAIT_S = 20
"""The long poll of one `stream.recv`, below the guest's bound of 25 s."""
CALL_MARGIN_S = 15.0
UNREACHABLE = frozenset({"hub_unreachable", "timeout", "unavailable"})
"""The errors of `stream.open` that say nothing was refused."""
OPEN_STATUS = 101


class Unreachable(OSError):
    """The hub, the runner or the relay socket could not be reached for a stream (`code`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Refused(Exception):
    """The guest answered a call with an error (`code`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Line:
    """One connection to the relay socket: a call is one JSON line and its answer line."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    @classmethod
    async def open(cls, path: str) -> Line:
        reader, writer = await asyncio.open_unix_connection(path, limit=MAX_LINE)
        return cls(reader, writer)

    async def call(self, op: str, args: Mapping[str, Any], timeout: float) -> dict[str, Any]:
        """The result of `op`; `Refused` with the guest's code, `OSError` for a socket that broke or an answer of the
        wrong shape, `TimeoutError` after `timeout` seconds."""
        frame = json.dumps({"id": 1, "op": op, "args": dict(args)}, separators=(",", ":")) + "\n"
        async with asyncio.timeout(timeout):
            self.writer.write(frame.encode("ascii"))
            await self.writer.drain()
            try:
                line = await self.reader.readuntil(b"\n")
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                raise ConnectionError("relay answer cut off") from None
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            raise ConnectionError("relay answer invalid") from None
        if not isinstance(message, dict) or message.get("id") != 1:
            raise ConnectionError("relay answer invalid")
        if message.get("ok") is not True:
            error = message.get("error")
            raise Refused(error if isinstance(error, str) else "unavailable")
        result = message.get("result")
        if not isinstance(result, dict):
            raise ConnectionError("relay answer invalid")
        return result

    async def close(self) -> None:
        self.writer.close()
        with contextlib.suppress(OSError):
            await self.writer.wait_closed()


def _encoded(message: bytes | str) -> dict[str, str]:
    return {"t": message} if isinstance(message, str) else {"b": b64u_encode(message)}


def _decoded(message: object) -> bytes | str:
    if isinstance(message, dict) and set(message) == {"t"} and isinstance(message["t"], str):
        return message["t"]
    if isinstance(message, dict) and set(message) == {"b"} and isinstance(message["b"], str):
        try:
            return b64u_decode(message["b"]) if message["b"] else b""
        except (CryptoError, ValueError, TypeError):
            raise ConnectionError("stream message invalid") from None
    raise ConnectionError("stream message invalid")


class RelaySocket:
    """The open stream `stream` (module docstring); `sending` and `receiving` are its two connections."""

    def __init__(self, stream: str, sending: Line, receiving: Line) -> None:
        self.stream = stream
        self.sending = sending
        self.receiving = receiving
        self.buffer: list[bytes | str] = []
        self.reason: str | None = None
        """Why the stream ended; None while it is open."""
        self.told = False
        """Whether the guest knows that the stream ended: it said so itself, or no longer has it."""

    def _ended(self, reason: str, *, told: bool = True) -> SocketClosed:
        if self.reason is None:
            self.reason = reason
        self.told = self.told or told
        return SocketClosed()

    async def send(self, message: bytes | str) -> None:
        if self.reason is not None:
            raise SocketClosed
        args = {"stream": self.stream, "messages": [_encoded(message)]}
        try:
            await self.sending.call("stream.send", args, TIMEOUT_S)
        except Refused:
            raise self._ended("closed") from None
        except (OSError, TimeoutError):
            raise self._ended("lost", told=False) from None

    async def recv(self) -> bytes | str:
        while not self.buffer:
            if self.reason is not None:
                raise SocketClosed
            args = {"stream": self.stream, "wait": RECV_WAIT_S}
            try:
                page = await self.receiving.call("stream.recv", args, RECV_WAIT_S + CALL_MARGIN_S)
                messages, end = page.get("messages"), page.get("end")
                if not isinstance(messages, list) or not (end is None or isinstance(end, str)):
                    raise ConnectionError("stream answer invalid")
                self.buffer.extend(_decoded(message) for message in messages)
            except Refused:
                raise self._ended("closed") from None
            except (OSError, TimeoutError):
                raise self._ended("lost", told=False) from None
            except asyncio.CancelledError:
                self._ended("lost", told=False)  # the answer of this call would be read as the next one's
                raise
            if end is not None:
                self._ended(end)
        return self.buffer.pop(0)

    async def close(self) -> None:
        """Tell the guest that the tool closed the stream (as well as it can: also after a receive that was given up,
        which only the tool knows of) and close both connections."""
        if not self.told:
            self.told = True
            self.reason = self.reason or "closed"
            with contextlib.suppress(Refused, OSError, TimeoutError):
                closing = {"stream": self.stream, "messages": [], "end": "closed"}
                await self.sending.call("stream.send", closing, CALL_MARGIN_S)
        await self.sending.close()
        await self.receiving.close()


@contextlib.asynccontextmanager
async def connect(url: str, headers: Mapping[str, str]) -> AsyncIterator[RelaySocket]:
    """The open stream of the hub's WebSocket at `url`, whose path and query are the relay's target (module
    docstring); only in session mode."""
    path = relay_path()
    if path is None:
        raise ValueError("a stream through the relay exists only in session mode")
    parts = urlsplit(url)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    signed = {name: headers[name] for name in REQUEST_HEADERS if name in headers}
    lines: list[Line] = []
    try:
        try:
            lines.append(await Line.open(path))
            opened = await lines[0].call("stream.open", {"target": target, "headers": signed}, TIMEOUT_S)
            lines.append(await Line.open(path))
        except Refused as refused:
            if refused.code in UNREACHABLE:
                raise Unreachable(refused.code) from None
            raise HandshakeFailed(0) from None
        except TimeoutError:
            raise Unreachable("timeout") from None
        except OSError:
            raise Unreachable("relay_unreachable") from None
        status, stream = opened.get("status"), opened.get("stream")
        if status != OPEN_STATUS or not isinstance(stream, str):
            raise HandshakeFailed(status if type(status) is int and status != OPEN_STATUS else 0)
        socket = RelaySocket(stream, lines[0], lines[1])
        try:
            yield socket
        finally:
            await socket.close()
    finally:
        for line in lines:
            await line.close()
