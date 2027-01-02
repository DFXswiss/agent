"""The relay of VNC tunnels (ADR-106 section 3) and of terminal tunnels (ADR-544).

A tunnel belongs to one active `vnc.open` device request: its two ends are the WebSocket of the owner's client
(`GET /v1/vnc/{request}`) and the WebSocket of the request's device (`GET /v1/device/vnc/{request}`). A terminal
tunnel belongs to a `terminal.attach` request in the same way (`agent_hub.terminal.routes`); its client end names the
pairing message each side gets (`texts`). `Tunnels.run` holds one end until the other one joins (at most
`PAIR_SECONDS`; an end that leaves or sends before the other one joined is let go at once; a record an end sends
right after its pairing message is handed on, ADR-544), then tells both ends `{"type":"paired"}` or the message named
for them (the waiting end first, before any record is copied) and copies
the binary records of each end to the other unchanged until one end leaves, a record breaks the form (text, or more
than `RECORD_MAX` bytes) or the request's expiry is reached; then both ends are closed. The records are encrypted by
the two ends (`agent_runner.vnc.tunnel`): the hub never sees the screen, the keys typed or the one-time password.

A client end that names the key it was opened with (`key`: a VNC tunnel's) ends with that key: `Tunnels.close_keys`
closes both ends of its tunnel once the key was revoked or its session ended, and copies no further record. The word of
an ended key may be lost in a gap of the live bus (`agent_hub.stream.bus`). The live service then looks up the keys of
the ends held here; and because an end may still be on its way at that moment, a tunnel that is paired within
`2 * pair_seconds` of a gap (`missed`) is paired only once a new lookup (`valid`) confirms its key.

One end per side and request: a second end of the same side is closed at once (policy violation). A pair is over
once one of its ends leaves: an end that comes then starts a new pair, which nothing of the old one touches. The pairing
is in the memory of the hub process (the hub runs as one process, runbooks/hub-operation.md).

Audit (metadata only): `vnc.connect` when both ends are joined, `vnc.close {reason, seconds, bytes}` when the tunnel
ends, both with the user as actor, the device and the request as target (`terminal.connect {session_id, access}` and
`terminal.close` for a terminal tunnel, `browser_operate.connect` and `browser_operate.close` for the tunnel of a
`browser.operate` request, ADR-5285).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

LOG = logging.getLogger("agent_hub.vnc")
PAIR_SECONDS = 120.0
RECORD_MAX = 16 * 1024 + 16
PAIRED = '{"type":"paired"}'
CLIENT, DEVICE = "client", "device"
OTHER = {CLIENT: DEVICE, DEVICE: CLIENT}
POLICY_VIOLATION = 1008
TOO_LARGE = 1009
REASONS = frozenset({"client_left", "device_left", "record_invalid", "record_too_large", "expired", "key_ended"})


class End(Protocol):
    """One end of a tunnel (a Starlette `WebSocket`)."""

    async def accept(self) -> None: ...

    async def receive(self) -> Mapping[str, Any]: ...

    async def send_text(self, data: str) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...

    async def close(self, code: int = 1000) -> None: ...


Audit = Callable[[str, Mapping[str, int | str]], Awaitable[None]]
Valid = Callable[[], Awaitable[bool]]


@dataclass(eq=False)
class Pair:
    request_id: UUID
    ends: dict[str, End] = field(default_factory=dict)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    opened: float | None = None
    bytes: int = 0
    reason: str | None = None
    texts: dict[str, str] = field(default_factory=dict)
    """The pairing message of a side when it is not `PAIRED` (a terminal tunnel's, set by its client end)."""
    detail: dict[str, int | str] = field(default_factory=dict)
    """The detail of the connect audit row (a terminal tunnel's session and access)."""
    key: str | None = None
    """The key the client end was opened with, when the tunnel ends with it (`Tunnels.close_keys`)."""
    valid: Valid | None = None
    """Looks up whether `key` still is a key the hub admits (`Tunnels._confirmed`)."""


class Tunnels:
    """The tunnels of this hub process."""

    def __init__(self, *, pair_seconds: float = PAIR_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self.pair_seconds = pair_seconds
        self.clock = clock
        self.pairs: dict[UUID, Pair] = {}
        self.ended: dict[str, float] = {}
        """The keys `close_keys` named and when: a tunnel whose key ended before its second end reached `run` is not
        paired there, whichever end comes last."""
        self.closing: set[asyncio.Future[None]] = set()
        self.gaps = 0
        self.gap_at: float | None = None
        """The number of gaps of the live bus and the time of the last one (`gap`)."""

    def gap(self) -> None:
        """The word of ended keys may be lost (module docstring; on the event loop)."""
        self.gaps += 1
        self.gap_at = self.clock()

    def missed(self) -> bool:
        """Whether an end that is held or arrives now may have passed the signature gate before the last gap: an
        upgrade and the wait for the other end take at most `pair_seconds` each."""
        return self.gap_at is not None and self.clock() - self.gap_at < 2 * self.pair_seconds

    async def _confirmed(self, pair: Pair) -> bool:
        """Whether the tunnel may be paired: after a gap only when a lookup that began after the last one finds the
        key valid; a lookup that fails confirms nothing."""
        while pair.reason is None and pair.valid is not None and self.missed():
            gaps = self.gaps
            try:
                valid = await pair.valid()
            except Exception:
                LOG.error("the key of a tunnel could not be checked", exc_info=True)
                return False
            if not valid:
                return False
            if gaps == self.gaps:
                break
        return pair.reason is None

    def close_keys(self, keys: Collection[str]) -> None:
        """End the tunnels whose client end was opened with one of `keys` (module docstring; on the event loop). The
        keys are never valid again; they are kept for `pair_seconds`, longer than an upgrade takes."""
        now = self.clock()
        self.ended = {key: at for key, at in self.ended.items() if now - at < self.pair_seconds}
        self.ended.update(dict.fromkeys(keys, now))
        for pair in self.pairs.values():
            if pair.key in self.ended and pair.reason is None:
                pair.reason = "key_ended"
                for end in pair.ends.values():
                    closing = asyncio.ensure_future(self._close(end))
                    self.closing.add(closing)
                    closing.add_done_callback(self.closing.discard)

    @staticmethod
    async def _close(end: End) -> None:
        with contextlib.suppress(Exception):
            await end.close(POLICY_VIOLATION)

    async def run(
        self,
        side: str,
        end: End,
        request_id: UUID,
        *,
        seconds: float,
        audit: Audit,
        texts: Mapping[str, str] | None = None,
        connect: Mapping[str, int | str] | None = None,
        prefix: str = "vnc",
        key: str | None = None,
        valid: Valid | None = None,
        accept: Callable[[], Awaitable[None]] | None = None,
        closed: Callable[[Mapping[str, int | str]], None] | None = None,
    ) -> None:
        """Hold `end` as the `side` of the request's tunnel for at most `seconds` (module docstring); `texts` are the
        pairing messages this end names for the sides (default `PAIRED`), `connect` its part of the connect audit row,
        `prefix` the area of the audit actions (`<prefix>.connect`, `<prefix>.close`), `key` the key the client end
        ends with, `valid` the lookup of that key, `accept` how this end is accepted (default `end.accept`),
        `closed` what the end that writes the close row tells afterwards, with the detail of the connect row."""
        known = self.pairs.get(request_id)
        if known is not None and side in known.ends:
            await end.close(POLICY_VIOLATION)
            return
        await (accept or end.accept)()
        pair = self.pairs.setdefault(request_id, Pair(request_id))  # `known` may be over by now
        if side in pair.ends:
            await end.close(POLICY_VIOLATION)
            return
        pair.ends[side] = end
        pair.texts.update(texts or {})
        pair.detail.update(connect or {})
        pair.key = key or pair.key
        pair.valid = valid or pair.valid
        waiting = pair.ends.get(OTHER[side])
        try:
            # the key ended before this end came, or may have in a gap: neither end is paired
            if pair.key in self.ended or (waiting is not None and not await self._confirmed(pair)):
                pair.reason = "key_ended"
                for held in list(pair.ends.values()):
                    await self._close(held)
                return
            if waiting is not None:
                if pair.ends.get(OTHER[side]) is not waiting:  # it left during the lookup
                    return
                # both ends learn of the pairing before any record is copied (the waiting end first)
                await waiting.send_text(pair.texts.get(OTHER[side], PAIRED))
                if pair.key in self.ended:  # it ended while the waiting end was told: `close_keys` closed both
                    return
                await end.send_text(pair.texts.get(side, PAIRED))
                pair.opened = self.clock()
                pair.ready.set()
                await audit(f"{prefix}.connect", dict(pair.detail))
            await self._serve(side, end, pair, seconds)
        finally:
            pair.ends.pop(side, None)
            if self.pairs.get(request_id) is pair:  # it is over with its first end: a new end starts a new pair
                del self.pairs[request_id]
            with contextlib.suppress(Exception):
                await end.close()
            other = pair.ends.get(OTHER[side])
            if other is not None:
                with contextlib.suppress(Exception):
                    await other.close()
            if not pair.ends and pair.opened is not None:
                seconds_open, pair.opened = int(self.clock() - pair.opened), None  # one end writes the audit row
                reason = pair.reason or f"{side}_left"
                detail: dict[str, int | str] = {"reason": reason, "seconds": seconds_open, "bytes": pair.bytes}
                await audit(f"{prefix}.close", detail)
                if closed is not None:
                    closed(pair.detail)

    async def _serve(self, side: str, end: End, pair: Pair, seconds: float) -> None:
        started = self.clock()
        early: Mapping[str, Any] | None = None
        if not pair.ready.is_set():
            joined, early = await self._paired(end, pair, min(self.pair_seconds, seconds))
            if not joined:
                return
        left = seconds - (self.clock() - started)
        try:
            await asyncio.wait_for(self._copy(side, end, pair, early), max(left, 0.0))
        except TimeoutError:
            pair.reason = pair.reason or "expired"

    @staticmethod
    async def _paired(end: End, pair: Pair, seconds: float) -> tuple[bool, Mapping[str, Any] | None]:
        """Wait for the other end; False when the time runs out or this end leaves (or sends) before it joined, so a
        gone end never holds its side. A record this end sent right after its pairing message, while the joining end
        still tells the other end, is no early record: it is handed on (the second value) and copied first - a
        program that writes the moment it is paired (an SSH client's version line, ADR-544) is not let go."""
        ready = asyncio.ensure_future(pair.ready.wait())
        leaving = asyncio.ensure_future(end.receive())
        try:
            done, _ = await asyncio.wait((ready, leaving), timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ready.cancel()
            if leaving not in done:
                leaving.cancel()
            await asyncio.gather(ready, leaving, return_exceptions=True)
        if leaving not in done:
            return ready in done, None
        message = leaving.result()
        if len(pair.ends) < 2 or message.get("type") == "websocket.disconnect":
            return False, None
        try:  # the joining end sends the pairing messages, then sets it
            await asyncio.wait_for(pair.ready.wait(), seconds)
        except TimeoutError:
            return False, None
        return True, message

    async def _copy(self, side: str, end: End, pair: Pair, early: Mapping[str, Any] | None = None) -> None:
        while True:
            message, early = (early, None) if early is not None else (await end.receive(), None)
            if pair.reason is not None:  # the tunnel is ending: nothing is copied any more
                return
            data = message.get("bytes")
            if message.get("type") == "websocket.disconnect":
                pair.reason = pair.reason or f"{side}_left"
                return
            if not isinstance(data, bytes):
                pair.reason = pair.reason or "record_invalid"
                return
            if len(data) > RECORD_MAX:
                pair.reason = pair.reason or "record_too_large"
                return
            other = pair.ends.get(OTHER[side])
            if other is None:
                pair.reason = pair.reason or f"{OTHER[side]}_left"
                return
            pair.bytes += len(data)
            await other.send_bytes(data)


TUNNELS = Tunnels()
