"""The runner's end of a placed run's stream (ADR-1776 section 4; the hub's side: `agent_hub.runplace.stream`).

Each end opens `GET /v1/device/run-placements/{placement}/stream/{phase}/{role}` signed like every device WebSocket,
naming its role explicitly (`source` or `target`), waits for the hub's `{"type":"paired"}` and then exchanges binary
records the hub hands on unchanged and keeps nowhere. A record is one kind byte and its body:

- `O` the order: canonical JSON `{"sealed", "sig"}` (`seal.seal_order`, `seal.sign_order`), source to target;
- `P` a part: the index (4 bytes, big endian) and the sealed part (`seal.seal_part`), source to target, in order;
- `D` the source sent every part; `S` the target holds the whole workspace and checked it (`seal.Assembler.done`);
- `X` the target refuses the transfer (its body the reason, ASCII), e.g. an order that does not open or verify;
- `R` the result: canonical JSON `{"sealed", "sig"}` (`seal.seal_result`, `seal.sign_result`), target to source;
- `T` the source took the result (the target may drop its sealed copy).

The socket's messages are at most `RECORD_MAX` bytes (one sealed part with its header): the hub refuses a larger one.
"""

from __future__ import annotations

import asyncio
import json
import struct
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Any, Protocol

from agent_runner.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_runner.runplace import seal

PATH = "/v1/device/run-placements/{placement}/stream/{phase}/{role}"
PAIRED = '{"type":"paired"}'
ORDER, PART, DONE, STORED, REFUSED, RESULT, TAKEN = b"O", b"P", b"D", b"S", b"X", b"R", b"T"
_INDEX = struct.Struct(">I")
RECORD_MAX = 1 + _INDEX.size + seal.PART_CT_BYTES
"""The largest record (a part); the hub's bound is `agent_hub.runplace.stream.RECORD_MAX`."""
OPEN_TIMEOUT_S = 10.0
PAIR_SECONDS = 60.0


class StreamBroken(Exception):
    """The stream ended or broke the form; the caller begins the phase again (nothing ran from a broken transfer)."""


class Socket(Protocol):
    async def send(self, message: bytes | str) -> None: ...

    async def recv(self) -> bytes | str: ...


Connect = Callable[[str, Mapping[str, str]], AbstractAsyncContextManager[Socket]]


def websocket_connect(url: str, headers: Mapping[str, str]) -> AbstractAsyncContextManager[Socket]:
    """The stream's socket: no redirects, no proxy, no compression, messages of at most `RECORD_MAX` bytes (the device
    WebSocket's own bound, 64 KiB, is smaller than one sealed part)."""
    from agent_runner.sync.ws import _NoRedirect  # noqa: PLC0415 - the socket class of the device WebSocket

    return _NoRedirect(
        url,
        additional_headers=dict(headers),
        open_timeout=OPEN_TIMEOUT_S,
        max_size=RECORD_MAX,
        compression=None,
        proxy=None,
    )


class Guarded:
    """The stream's socket whose transport failures are `StreamBroken` (a closed connection, a silent peer): the caller
    begins the phase again; nothing else it raises is touched."""

    def __init__(self, raw: Socket) -> None:
        self.raw = raw

    async def send(self, message: bytes | str) -> None:
        try:
            await self.raw.send(message)
        except StreamBroken:
            raise
        except Exception as error:
            raise StreamBroken(type(error).__name__) from None

    async def recv(self) -> bytes | str:
        try:
            return await self.raw.recv()
        except StreamBroken:
            raise
        except Exception as error:
            raise StreamBroken(type(error).__name__) from None


@asynccontextmanager
async def opened(
    client: Any, placement: str, phase: str, role: str, *, connect: Connect = websocket_connect
) -> AsyncIterator[Socket]:
    """The phase's stream in `role`, paired (`StreamBroken` when the other end does not join within `PAIR_SECONDS`,
    the hub refuses the end, or the socket cannot be opened), as a `Guarded` socket. `client` is the device's signed
    hub client (`signer`, `origin.ws_base_url`). Only the opening and the pairing are judged here: an error of the
    caller's own work inside the block passes unchanged."""
    path = PATH.format(placement=placement, phase=phase, role=role)
    headers = client.signer.sign("GET", path, b"").headers
    try:
        manager = connect(client.origin.ws_base_url + path, headers)
        socket = await manager.__aenter__()
    except Exception as error:
        raise StreamBroken(type(error).__name__) from None
    try:
        guarded = Guarded(socket)
        first = await asyncio.wait_for(guarded.recv(), PAIR_SECONDS)
    except (StreamBroken, TimeoutError):
        await _close(manager)
        raise StreamBroken("unpaired") from None
    except BaseException:
        await _close(manager)
        raise
    if first != PAIRED:
        await _close(manager)
        raise StreamBroken("unpaired")
    try:
        yield guarded
    finally:
        await _close(manager)


async def _close(manager: AbstractAsyncContextManager[Socket]) -> None:
    with suppress(Exception):
        await manager.__aexit__(None, None, None)


def sealed_record(kind: bytes, sealed: bytes, sig: str) -> bytes:
    return kind + canonical({"sealed": b64u_encode(sealed), "sig": sig})


def part_record(index: int, sealed: bytes) -> bytes:
    return PART + _INDEX.pack(index) + sealed


async def receive(socket: Socket, timeout: float | None = None) -> tuple[bytes, bytes]:
    """The next record as `(kind, body)` (`StreamBroken` for a text message, an empty one or the socket's end)."""
    try:
        message = await (socket.recv() if timeout is None else asyncio.wait_for(socket.recv(), timeout))
    except (TimeoutError, Exception) as error:
        if isinstance(error, asyncio.CancelledError):
            raise
        raise StreamBroken(type(error).__name__) from None
    if not isinstance(message, bytes) or not message:
        raise StreamBroken("record_invalid")
    return message[:1], message[1:]


def sealed_body(body: bytes) -> tuple[bytes, str]:
    """`(sealed, sig)` of an `O` or `R` record (`StreamBroken` for another form)."""
    try:
        found = json.loads(body)
        sealed, sig = b64u_decode(found["sealed"]), found["sig"]
    except Exception:
        raise StreamBroken("record_invalid") from None
    if not isinstance(sig, str):
        raise StreamBroken("record_invalid")
    return sealed, sig


def part_body(body: bytes) -> tuple[int, bytes]:
    if len(body) <= _INDEX.size:
        raise StreamBroken("record_invalid")
    return _INDEX.unpack(body[: _INDEX.size])[0], body[_INDEX.size :]
