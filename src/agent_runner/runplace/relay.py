"""The runner's connection to the relay process of the hub (`agent_hub.relay.server`), one for each end of a stream.

The hub answers a `run.open` with `run.relay {url, ticket}` when both devices know the relay
(`agent_runner.runplace.stream.Channel`); the end then connects outward to `url` with the ticket and exchanges its
fragments there. A binary message is one byte and its content: `LAST` or `MORE` with the bytes of a fragment, `CREDIT`
with the number of fragments granted (one byte). The relay reads none of it. A text message to the relay is a fresh
ticket, one from it says that both ends are there (`PAIRED`).

The address comes from the hub over the device socket, like every order, and is taken only as `wss`, or as `ws` for a
hub that itself is reached without TLS (a test hub). Every record stays sealed for the peer device and signed by its
sender (`agent_runner.runplace.seal`), so the relay, like the hub, can neither read nor change one.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol, cast

from websockets.asyncio.client import connect as _ws_connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

LAST, MORE, CREDIT = b"\x00", b"\x01", b"\x02"
PAIRED = '{"type":"run.paired"}'
MAX_MESSAGE = 64 * 1024
QUEUE = 64
"""Received messages the connection holds before it stops reading: more than a full window of fragments and credits
(`agent_runner.runplace.stream.WINDOW`), so an end that leaves with unread ones still reads the relay's closing."""
OPEN_SECONDS = 20.0
CLOSE_SECONDS = 5.0


class Wire(Protocol):
    """An open connection to the relay (`websockets`)."""

    async def send(self, message: bytes | str) -> None: ...

    async def recv(self) -> bytes | str: ...


class Connector(Protocol):
    def __call__(self, url: str, ticket: str) -> AbstractAsyncContextManager[Wire]: ...


class _Connect(_ws_connect):
    """`websockets` connect that treats every redirect as a failed handshake: it would hand the ticket on."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


def connect(url: str, ticket: str) -> AbstractAsyncContextManager[Wire]:
    """The connection of one end; leaving it closes it after everything that was sent."""
    return cast(
        AbstractAsyncContextManager[Wire],
        _Connect(
            url,
            additional_headers={"Authorization": f"Bearer {ticket}"},
            compression=None,
            max_size=MAX_MESSAGE,
            max_queue=QUEUE,
            open_timeout=OPEN_SECONDS,
            close_timeout=CLOSE_SECONDS,
            proxy=None,
        ),
    )


def usable(url: Any, ticket: Any, *, plain: bool) -> bool:
    """Whether a `run.relay` frame names a connection this device opens; `plain`: the hub itself is reached without
    TLS."""
    if not isinstance(url, str) or not isinstance(ticket, str) or not ticket:
        return False
    return url.startswith("wss://") or (plain and url.startswith("ws://"))


def reason_of(error: Exception) -> str:
    """The word an end breaks with: the relay's own reason, else what kept the connection from working."""
    if isinstance(error, ConnectionClosed):
        return (error.rcvd.reason if error.rcvd is not None else "") or "relay_closed"
    if isinstance(error, InvalidStatus):
        return f"relay_refused_{error.response.status_code}"
    return "relay_unreachable"
