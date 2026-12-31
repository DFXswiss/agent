"""The relay of the hub: it hands the sealed frames of a placed run or work VM from one device to the other.

It is part of the hub, from the same image, and runs as a process of its own. While the hub's main process carried these
frames, every fragment was parsed and written again on the event loop that also takes the devices' reports, and the
reports came late. With its own process and its own CPU limit the relay may carry as much as it can: the main process
does not wait for it.

**What it knows.** The hub's public key and its own public origin. It has no database, no secret, no connection to
the main process and none to GitHub. The hub's signed ticket (`agent_hub.relay.ticket`) says who may join; the relay
decides nothing.

**One connection is one end.** A device connects outward to `GET /v1/relay` with its ticket in `Authorization: Bearer`.
An invalid ticket is answered 401 before the upgrade. The ends of one placement and phase are paired by the role their
tickets name; when both are there, each gets the text message `{"type":"run.paired"}`, always before the first bytes of
its peer. From then on every binary message of one end goes to the other unchanged and unread. A text message is a fresh
ticket of the same end, which lets the stream run longer.

**Bounds.** Nothing is stored. The relay reads the next message of an end only once the last one is written to its peer,
so a slow receiver slows its own sender through TCP and nothing gathers here beyond the buffers of the two connections
(`QUEUE`, `WRITE_LIMIT`). A message has at most `MAX_MESSAGE` bytes, a device at most `ENDS_PER_DEVICE` connections and
the process at most `ENDS`.

**The end.** When one end leaves, the other is closed with `<role>_left`, after what was already handed on. An end whose
peer does not come within `PAIR_SECONDS` is closed `unpaired`, a stream whose ticket ran out `expired`. The close code
is `ENDED`; the reason is the text the hub's own stream uses (`agent_hub.runplace.stream`).

**Settings.** `AGENT_RELAY_ORIGIN` (the public origin, the same text the hub writes into its tickets),
`AGENT_RELAY_HUB_KEY` (the hub's Ed25519 public key, 64 lower-case hex), `AGENT_RELAY_HOST` (default 0.0.0.0) and
`AGENT_RELAY_PORT` (default 8790). A missing or malformed one stops the start. `GET /health` answers 200 with the number
of ends and pairs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from http import HTTPStatus
from weakref import WeakKeyDictionary

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from agent_hub.relay.ticket import MAX_TICKET, Ticket, TicketInvalid, check

LOG = logging.getLogger("agent_hub.relay")
PATH = "/v1/relay"
HEALTH = "/health"
PAIRED = '{"type":"run.paired"}'
ENDED = 4000
PAIR_SECONDS = 60.0
MAX_MESSAGE = 64 * 1024
QUEUE = 2
"""The messages of one connection that are read ahead."""
WRITE_LIMIT = 128 * 1024
"""The bytes that wait on one connection before its peer is no longer read."""
ENDS_PER_DEVICE = 160
ENDS = 1024
PING_SECONDS = 20.0
CLOSE_SECONDS = 5.0


@dataclass(eq=False)
class Pair:
    """The two ends of one placement and phase."""

    started: float
    ends: dict[str, ServerConnection] = field(default_factory=dict)
    tickets: dict[str, Ticket] = field(default_factory=dict)
    """The newest ticket of each role; the stream runs until the first of them runs out."""
    paired: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    renewed: asyncio.Event = field(default_factory=asyncio.Event)
    reason: str = ""
    bytes: int = 0

    def end(self, reason: str) -> None:
        if not self.ended.is_set():
            self.reason = reason
            self.ended.set()


class Relay:
    def __init__(self, *, key: Ed25519PublicKey, origin: str, clock: Callable[[], float] = time.time) -> None:
        self.key, self.origin, self.clock = key, origin, clock
        self.pairs: dict[tuple[str, str], Pair] = {}
        self.devices: dict[str, int] = {}
        self.tickets: WeakKeyDictionary[ServerConnection, Ticket] = WeakKeyDictionary()
        """The ticket of a connection between its check and its handler; weak, for an upgrade that fails in between."""

    def admit(self, connection: ServerConnection, request: Request) -> Response | None:
        """The answer to a request before its upgrade; None lets it through."""
        if request.path == HEALTH:
            body = {"status": "ok", "ends": sum(self.devices.values()), "pairs": len(self.pairs)}
            return connection.respond(HTTPStatus.OK, json.dumps(body) + "\n")
        if request.path != PATH:
            return connection.respond(HTTPStatus.NOT_FOUND, "not_found\n")
        given = request.headers.get_all("Authorization")
        scheme, _, text = given[0].partition(" ") if len(given) == 1 else ("", "", "")
        try:
            if scheme != "Bearer":
                raise TicketInvalid("missing")
            ticket = check(text, key=self.key, relay=self.origin, now=self.clock())
        except TicketInvalid as error:
            LOG.warning("relay.refused reason=%s", error)
            return connection.respond(HTTPStatus.UNAUTHORIZED, "ticket_invalid\n")
        self.tickets[connection] = ticket
        return None

    async def handle(self, connection: ServerConnection) -> None:
        """One end, from its upgrade until it is closed."""
        ticket = self.tickets.pop(connection)
        refused = self._refusal(ticket)
        if refused is not None:
            await connection.close(ENDED, refused)
            return
        key = (ticket.placement, ticket.phase)
        pair = self.pairs.get(key)
        if pair is None:
            pair = self.pairs[key] = Pair(self.clock())
        elif ticket.role in pair.ends:
            # the device came back before its lost connection was noticed: its stream ends, the end waits for its peer
            pair.end(f"{ticket.role}_left")
            self._report(ticket, pair)
            pair = self.pairs[key] = Pair(self.clock())
        pair.ends[ticket.role] = connection
        pair.tickets[ticket.role] = ticket
        self.devices[ticket.device] = self.devices.get(ticket.device, 0) + 1
        second = len(pair.ends) == 2  # decided here, before anything waits: only the second end tells both
        try:
            await self._serve(connection, ticket, pair, second=second)
        finally:
            pair.end(f"{ticket.role}_left")
            if self.pairs.get(key) is pair:
                del self.pairs[key]
                self._report(ticket, pair)
            self.devices[ticket.device] -= 1
            if not self.devices[ticket.device]:
                del self.devices[ticket.device]
            await _close(connection, pair.reason)

    def _refusal(self, ticket: Ticket) -> str | None:
        pair = self.pairs.get((ticket.placement, ticket.phase))
        held = None if pair is None else pair.tickets.get(ticket.role)
        if held is not None and not (ticket.same_end(held) and ticket.opens_until > held.opens_until):
            return "role_taken"  # only a newer ticket of the same device takes its end over, never a copied one
        if self.devices.get(ticket.device, 0) >= ENDS_PER_DEVICE or sum(self.devices.values()) >= ENDS:
            return "busy"
        return None

    async def _serve(self, connection: ServerConnection, ticket: Ticket, pair: Pair, *, second: bool) -> None:
        """Pair the end and pump its messages until the pair ends or the end leaves."""
        work = [
            asyncio.ensure_future(self._pump(connection, ticket, pair, second=second)),
            asyncio.ensure_future(self._expire(pair)),
            asyncio.ensure_future(pair.ended.wait()),
        ]
        try:
            done, _ = await asyncio.wait(work, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in work:
                task.cancel()
            await asyncio.gather(*work, return_exceptions=True)
        for task in done:
            error = None if task.cancelled() else task.exception()
            if error is not None and not isinstance(error, ConnectionClosed):
                raise error

    async def _pump(self, connection: ServerConnection, ticket: Ticket, pair: Pair, *, second: bool) -> None:
        if second:
            # both hear it before either is read, so no bytes of a peer come before it; the source last: it reports the
            # pairing to the hub, which must not record a stream whose target never heard of it
            for role in ("target", "source"):
                try:
                    await pair.ends[role].send(PAIRED)
                except ConnectionClosed:
                    pair.end(f"{role}_left")
                    return
            pair.paired.set()
        elif not await self._paired(connection, pair):
            return
        peer = pair.ends["target" if ticket.role == "source" else "source"]
        async for message in connection:
            if isinstance(message, str):
                self._renew(message, ticket, pair)
                continue
            pair.bytes += len(message)
            try:
                await peer.send(message)
            except ConnectionClosed:
                # the peer left: its own handler still hands on what it sent before and then ends the pair, so this end
                # stays, and what it sends meanwhile has no receiver
                continue

    async def _paired(self, connection: ServerConnection, pair: Pair) -> bool:
        """Wait for the peer; False when it does not come in time or this end leaves first. Once paired, the end of
        `connection` is seen by reading it: what it sent before it left is still handed on."""
        waits = [asyncio.ensure_future(pair.paired.wait()), asyncio.ensure_future(connection.wait_closed())]
        try:
            done, _ = await asyncio.wait(waits, timeout=PAIR_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waits:
                task.cancel()
        if not done:
            pair.end("unpaired")
        return pair.paired.is_set()

    def _renew(self, text: str, ticket: Ticket, pair: Pair) -> None:
        try:
            fresh = check(text, key=self.key, relay=self.origin, now=self.clock())
            if not fresh.same_end(ticket):
                raise TicketInvalid("another_end")
        except TicketInvalid as error:
            LOG.warning("relay.renewal_refused reason=%s", error)
            pair.end("expired")
            return
        if fresh.runs_until > pair.tickets[ticket.role].runs_until:
            pair.tickets[ticket.role] = fresh
        pair.renewed.set()

    async def _expire(self, pair: Pair) -> None:
        """End the pair when the ticket of one of its ends has run out."""
        while (left := min(item.runs_until for item in pair.tickets.values()) - self.clock()) > 0:
            pair.renewed.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(pair.renewed.wait(), left)
        pair.end("expired")

    def _report(self, ticket: Ticket, pair: Pair) -> None:
        LOG.info(
            "relay.closed placement=%s phase=%s paired=%s reason=%s seconds=%d bytes=%d",
            ticket.placement,
            ticket.phase,
            pair.paired.is_set(),
            pair.reason,
            self.clock() - pair.started,
            pair.bytes,
        )


async def _close(connection: ServerConnection, reason: str) -> None:
    """Close the connection and read away what the end still sends: unread messages would hold up its answer."""
    closing = asyncio.ensure_future(connection.close(ENDED, reason))
    with suppress(ConnectionClosed):
        async for _ in connection:
            pass
    await closing


class SettingInvalid(ValueError):
    """A setting is missing or malformed; the relay does not start."""


@dataclass(frozen=True)
class Settings:
    origin: str
    key: Ed25519PublicKey
    host: str
    port: int


def settings(environ: Mapping[str, str]) -> Settings:
    origin = environ.get("AGENT_RELAY_ORIGIN", "")
    if re.fullmatch(r"(wss|ws)://[a-z0-9.-]+(:[0-9]{1,5})?", origin) is None:
        raise SettingInvalid("AGENT_RELAY_ORIGIN must be a ws or wss origin without a path")
    key = environ.get("AGENT_RELAY_HUB_KEY", "")
    if re.fullmatch(r"[0-9a-f]{64}", key) is None:
        raise SettingInvalid("AGENT_RELAY_HUB_KEY must be 64 lower-case hex digits")
    port = environ.get("AGENT_RELAY_PORT") or "8790"
    if re.fullmatch(r"[0-9]{1,5}", port) is None or not 1 <= int(port) <= 65535:
        raise SettingInvalid("AGENT_RELAY_PORT must be a port")
    return Settings(
        origin=origin,
        key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)),
        host=environ.get("AGENT_RELAY_HOST") or "0.0.0.0",
        port=int(port),
    )


async def start(relay: Relay, host: str, port: int) -> Server:
    return await serve(
        relay.handle,
        host,
        port,
        process_request=relay.admit,
        compression=None,  # ciphertext does not get smaller
        max_size=max(MAX_MESSAGE, MAX_TICKET),
        max_queue=QUEUE,
        write_limit=WRITE_LIMIT,
        ping_interval=PING_SECONDS,
        ping_timeout=PING_SECONDS,
        close_timeout=CLOSE_SECONDS,
        server_header=None,
    )


async def run(found: Settings) -> None:
    server = await start(Relay(key=found.key, origin=found.origin), found.host, found.port)
    stopping = asyncio.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(name, stopping.set)
    LOG.info("relay.started port=%d", found.port)
    await stopping.wait()
    server.close()
    await server.wait_closed()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        found = settings(os.environ)
    except SettingInvalid as error:
        print(f"agent-relay: {error}", file=sys.stderr)
        return 2
    asyncio.run(run(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
