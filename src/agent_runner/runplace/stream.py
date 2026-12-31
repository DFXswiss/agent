"""The runner's end of a placed run's stream (ADR-1776 section 4; the hub's side: `agent_hub.runplace.stream`).

No HTTP call and no socket of its own carries a transfer: the frames `run.*` travel on the daemon's device socket
`GET /v1/device/ws` (`agent_runner.sync.ws`), and the hub hands each frame of one end to the other end's socket. The
daemon's `Channel` is attached to the current socket (`attach`, `detach`) and gets every `run.*` frame from it before
the hints (`deliver`). An end of a phase (`Channel.connect`) names its role explicitly (`source` or `target`), waits
for `run.paired` and then exchanges records. A record is one kind byte and its body:

- `O` the order: canonical JSON `{"sealed", "sig"}` (`seal.seal_order`, `seal.sign_order`), source to target;
- `P` a part: the index (4 bytes, big endian) and the sealed part (`seal.seal_part`), source to target, in order;
- `D` the source sent every part; `S` the target holds the whole workspace and checked it (`seal.Assembler.done`);
- `X` the target refuses the transfer (its body the reason, ASCII), e.g. an order that does not open or verify;
- `R` the result: canonical JSON `{"sealed", "sig"}` (`seal.seal_result`, `seal.sign_result`), target to source;
- `T` the source took the result (the target may drop its sealed copy).

The result of a run that hands files over (ADR-2488) is followed by their archive as `P` records and `D`, target to
source; `T` then covers both.

**Fragments and flow control.** A record travels as fragments of at most `FRAGMENT_BYTES` (`run.data`, base64url,
`more` while it goes on), so every frame stays under the device socket's frame bound; the receiving end puts them
together again up to `RECORD_MAX`. Every fragment costs one credit the receiving end granted (`run.credit`): an end
grants `WINDOW` when the phase is paired and one more for each fragment it took, as long as fewer than `HELD_RECORDS`
whole records wait for its reader - beyond, it grants again only when its reader takes one. A sender without credit
waits, so a slow receiver slows only its own sender, and neither the hub nor the receiver holds more than that.

**An end that opens a phase again.** An end may leave and open the same phase again at once, while frames of the
transfer it left are still on their way to this device, under the same key. The hub's frames arrive in order, so
everything of the earlier transfer comes before the new end's own `run.paired`: until then an end ignores `run.data`,
`run.credit` and a `run.closed` with a reason that ends a paired transfer (`PAIRED_REASONS`). The hub ends a transfer
`flow` also before its pairing, when an end sends data or credit too early. No end of this module does: a record goes
out only after the pairing, and an end that left sends nothing but its `run.close` (`Channel.connect`), so what a caller
still sends on it breaks at once and never follows the `run.open` of the next end.

**Through the relay.** When both devices announced `run.relay`, the hub answers a `run.open` not with a pairing but with
`run.relay {url, ticket}`: the end opens its own connection to the relay process of the hub
(`agent_runner.runplace.relay`), and its pairing, fragments and credit pass there, under the same rules. The device
socket carries nothing of it but the renewal: each end asks with `run.renew` for a fresh ticket every `RENEW_SECONDS`,
and the source tells the hub that the relay paired the stream (`run.began`) and how it ended (`run.ended`), each once
the device socket is back when it is away. So such a stream goes on while the device socket is away for less than its
ticket lasts. A refusal of the hub (`run.closed`) ends it at once: the connection is closed and no record that waited is
handed out any more, whatever the caller does meanwhile. A relay that cannot be reached
breaks the end like any other failure, and the caller begins again; there is no silent second way.
"""

from __future__ import annotations

import asyncio
import json
import struct
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Any, Protocol
from weakref import WeakValueDictionary

from agent_runner.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_runner.runplace import relay, seal

ORDER, PART, DONE, STORED, REFUSED, RESULT, TAKEN = b"O", b"P", b"D", b"S", b"X", b"R", b"T"
_INDEX = struct.Struct(">I")
RECORD_MAX = 1 + _INDEX.size + seal.PART_CT_BYTES
"""The largest record (a part): a record whose fragments add up to more breaks the stream."""
FRAGMENT_BYTES = 40 * 1024
"""The most raw bytes of one fragment (the hub's `agent_hub.runplace.stream.FRAGMENT_BYTES`)."""
WINDOW = 16
"""The most fragments one end grants the other at a time (the hub's `agent_hub.runplace.stream.WINDOW`)."""
HELD_RECORDS = 2
"""Whole records that may wait for the reader before the end stops granting credit."""
CREDIT_SECONDS = 60.0
"""How long a sender waits for its receiver's next credit before its end breaks (`stalled`): a `run.closed` that never
arrived or a receiver that stopped reading never leaves a sender waiting without end; the caller begins again."""
PAIR_SECONDS = 60.0
"""How long an end waits for its pairing (the hub's own bound is the same, `agent_hub.runplace.stream.PAIR_SECONDS`)."""

RENEW_SECONDS = 60.0
"""How long after a ticket a relayed end asks for the next one, a fifth of what the hub lets it run
(`agent_hub.relay.ticket.RUN_SECONDS`): the rest is how long the hub may be away."""
RENEW_AGAIN_SECONDS = 10.0
"""How long after an ask that brought no ticket (the device socket was away) it asks again."""
UNSENT = 64
"""The most reports of relayed streams that wait for the device socket; beyond, the oldest is dropped."""
END_REASONS = frozenset({"source_left", "target_left", "expired", "flow"})
"""How the relay or the other end may have ended a stream for its source. The source reports its own leaving as
`source_left` and every other break of its end as `broken` (the hub's `agent_hub.relay.paths.END_REASONS`)."""
LEFT = "left"
"""The end was closed by its own caller."""

PAIRED_REASONS = frozenset({"source_left", "target_left", "flow", "expired"})
"""The reasons of a `run.closed` that ends a paired transfer (`agent_hub.runplace.stream`): one that reaches an end of
this module before its own `run.paired` belongs to the transfer before it (module docstring, also for `flow`)."""


class StreamBroken(Exception):
    """The stream ended or broke the form; the caller begins the phase again (nothing ran from a broken transfer)."""


class Socket(Protocol):
    async def send(self, message: bytes | str) -> None: ...

    async def recv(self) -> bytes | str: ...


Connect = Callable[[str, str, str], AbstractAsyncContextManager[Socket]]
"""`connect(placement, phase, role)`: the phase's end, paired (`Channel.connect`)."""


class End:
    """One end of a phase on this device: the records it received and the credit it holds."""

    def __init__(self, channel: Channel, placement: str, phase: str, role: str) -> None:
        self.channel, self.placement, self.phase, self.role = channel, placement, phase, role
        self.paired = asyncio.Event()
        self.changed = asyncio.Event()
        self.broken: str | None = None
        self.hub_closed = False
        """The hub ended this end (`run.closed`): it needs no `run.close` of it."""
        self.records: deque[bytes] = deque()
        self.partial = bytearray()
        self.credit = 0
        self.owed = 0
        """Fragments taken whose credit is not granted back yet (`HELD_RECORDS`)."""
        self.granted = 0
        """Fragments the other end may still send: one beyond ends the stream (`flow`), whoever carries it."""
        self.wire: relay.Wire | None = None
        """The connection to the relay, once the hub sent this end there."""
        self.relaying: asyncio.Task[None] | None = None
        self.tickets: asyncio.Queue[str] = asyncio.Queue()
        """The fresh tickets of the hub for a stream that goes on."""
        self.began = 0.0
        self.bytes = 0

    def _frame(self, kind: str, **extra: Any) -> dict[str, Any]:
        return {"type": kind, "placement": self.placement, "phase": self.phase, "role": self.role, **extra}

    def take(self, frame: Mapping[str, Any]) -> None:
        """A frame of the hub for this end (event loop, never waits)."""
        kind = frame.get("type")
        if not self.paired.is_set() and (
            kind in ("run.data", "run.credit") or (kind == "run.closed" and frame.get("reason") in PAIRED_REASONS)
        ):
            return  # of the transfer this device left before (module docstring, "An end that opens a phase again")
        if kind == "run.relay":
            self._relay(frame)
        elif kind == "run.paired":
            self.paired.set()
        elif kind == "run.closed":
            self.hub_closed = self.relaying is None
            self.fail(str(frame.get("reason") or "closed"))
            if self.relaying is not None:  # the hub takes the permission back: nothing more passes this end
                self.relaying.cancel()
                self.records.clear()
                self.partial.clear()
        elif kind == "run.credit":
            self._credited(frame.get("n"))
        elif kind == "run.data":
            self._fragment(frame)
        self.changed.set()

    def _fragment(self, frame: Mapping[str, Any]) -> None:
        try:
            piece = b64u_decode(str(frame.get("data")))
        except Exception:
            self.fail("record_invalid")
            return
        self._piece(piece, more=frame.get("more") is True)

    def _credited(self, amount: Any) -> None:
        """The other end grants again only what it took, so a grant beyond the window ends the stream, as at the hub."""
        if type(amount) is not int or amount < 1 or self.credit + amount > WINDOW:
            self.fail("flow")
            return
        self.credit += amount

    def _piece(self, piece: bytes, *, more: bool) -> None:
        if len(piece) > FRAGMENT_BYTES or len(self.partial) + len(piece) > RECORD_MAX:
            self.fail("record_too_large")
            return
        if self.granted < 1:
            self.fail("flow")
            return
        self.granted -= 1
        self.partial += piece
        self.owed += 1
        if not more:
            self.records.append(bytes(self.partial))
            self.partial = bytearray()
        if len(self.records) < HELD_RECORDS:
            self._grant()

    def _grant(self) -> None:
        if self.owed and self.broken is None:
            amount, self.owed = self.owed, 0
            self.granted += amount
            if self.wire is not None:
                self.channel.post_wire(self, self.wire, relay.CREDIT + bytes([amount]))
            else:
                self.channel.post(self, self._frame("run.credit", n=amount))

    def _relay(self, frame: Mapping[str, Any]) -> None:
        """The hub sent this end to the relay, or answered its renewal with a fresh ticket."""
        url, ticket = frame.get("url"), frame.get("ticket")
        if not relay.usable(url, ticket, plain=self.channel.plain):
            self.fail("relay_invalid")
        elif self.relaying is not None:
            self.tickets.put_nowait(str(ticket))
        elif self.broken is None:
            self.relaying = asyncio.ensure_future(self._relayed(str(url), str(ticket)))

    async def _relayed(self, url: str, ticket: str) -> None:
        """This end's connection to the relay, from its opening until the end breaks or leaves."""
        try:
            async with self.channel.relay(url, ticket) as wire:
                self.wire = wire
                renewing = asyncio.ensure_future(self._renew(wire))
                try:
                    while self.broken is None:
                        self._message(await wire.recv())
                finally:
                    renewing.cancel()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.fail(relay.reason_of(error))

    def _message(self, message: bytes | str) -> None:
        if isinstance(message, str):
            if message == relay.PAIRED and not self.paired.is_set():
                self.began = time.monotonic()
                if self.role == "source":
                    self.channel.post_report(self, self._frame("run.began"))
                self.paired.set()
        elif message[:1] == relay.CREDIT and len(message) == 2:
            self._credited(message[1])
        elif message[:1] in (relay.LAST, relay.MORE):
            self.bytes += len(message) - 1
            self._piece(message[1:], more=message[:1] == relay.MORE)
        else:
            self.fail("record_invalid")
        self.changed.set()

    async def _renew(self, wire: relay.Wire) -> None:
        """Ask the hub for a fresh ticket in time and hand it to the relay (module docstring, "Through the relay")."""
        await self._until_renewal()
        while True:
            with suppress(StreamBroken):
                await self.channel.tell(self._frame("run.renew"))
            try:
                ticket = await asyncio.wait_for(self.tickets.get(), RENEW_AGAIN_SECONDS)
            except TimeoutError:
                continue
            try:
                await wire.send(ticket)
            except Exception:
                return  # the connection is gone: the end's own reader notices it
            await self._until_renewal()

    async def _until_renewal(self) -> None:
        """Wait until the next renewal is due. A ticket that came meanwhile, such as a second answer to a renewal that
        was asked again, has run out by then: the relay would end the stream with it."""
        await asyncio.sleep(RENEW_SECONDS)
        while not self.tickets.empty():
            self.tickets.get_nowait()

    async def leave(self) -> None:
        """Close the connection to the relay after everything that was sent, and tell the hub as the source how the
        stream ended, now or when the device socket is back."""
        if self.relaying is None:
            return
        self.relaying.cancel()
        await asyncio.gather(self.relaying, return_exceptions=True)
        self.wire = None
        if self.role != "source" or not self.began:
            return
        reason = "source_left" if self.broken == LEFT else self.broken if self.broken in END_REASONS else "broken"
        seconds = int(time.monotonic() - self.began)
        await self.channel.report(self, self._frame("run.ended", reason=reason, seconds=seconds, bytes=self.bytes))

    def fail(self, reason: str) -> None:
        if self.broken is None:
            self.broken = reason
        self.paired.set()
        self.changed.set()

    async def _wait(self) -> None:
        self.changed.clear()
        await self.changed.wait()

    async def recv(self) -> bytes:
        while not self.records:
            if self.broken is not None:
                raise StreamBroken(self.broken)
            await self._wait()
        record = self.records.popleft()
        if len(self.records) < HELD_RECORDS:
            self._grant()
        return record

    async def send(self, message: bytes | str) -> None:
        data = message.encode() if isinstance(message, str) else message
        pieces = [data[start : start + FRAGMENT_BYTES] for start in range(0, len(data), FRAGMENT_BYTES)] or [b""]
        for index, piece in enumerate(pieces):
            while self.credit < 1:
                if self.broken is not None:
                    raise StreamBroken(self.broken)
                try:
                    await asyncio.wait_for(self._wait(), CREDIT_SECONDS)
                except TimeoutError:
                    self.fail("stalled")
            if self.broken is not None:
                raise StreamBroken(self.broken)
            self.credit -= 1
            more = index < len(pieces) - 1
            if self.wire is None:
                await self.channel.emit(self._frame("run.data", data=b64u_encode(piece), more=more))
                continue
            try:
                await self.wire.send((relay.MORE if more else relay.LAST) + piece)
            except Exception as error:
                self.fail(relay.reason_of(error))
                raise StreamBroken(str(self.broken)) from None
            self.bytes += len(piece)


class Channel:
    """The placed runs' streams of this daemon over its device socket (module docstring)."""

    def __init__(self, *, relay_connect: relay.Connector = relay.connect, plain: bool = False) -> None:
        self.relay = relay_connect
        self.plain = plain
        """The hub itself is reached without TLS, so its relay may be as well (`agent_runner.runplace.relay.usable`)."""
        self._send: Callable[[str], Awaitable[None]] | None = None
        self.ends: dict[tuple[str, str, str], End] = {}
        self._last: WeakValueDictionary[tuple[str, str, str], End] = WeakValueDictionary()
        """The end whose `run.open` went out last, also after it left: only its reports still mean the phase's stream
        at the hub. An entry goes with its end, which a waiting report holds."""
        self._posted: set[asyncio.Task[None]] = set()
        self._unsent: deque[tuple[End, dict[str, Any]]] = deque(maxlen=UNSENT)
        """The reports of relayed streams the hub has not got yet, each with its end."""
        self._told: float | None = None
        """When a `run.renew`, `run.began` or `run.ended` went out that nothing has answered since."""
        self._refused = False
        """The hub closed the last device socket right after such a frame (`detach`)."""
        self._older_hub = False
        """The hub refused such a frame on two sockets in a row (`detach`): it gets no further one before it sends
        `run.relay` again."""

    def attach(self, send: Callable[[str], Awaitable[None]]) -> None:
        """A device socket is open: frames go out on it, first the reports that waited for it."""
        self._send = send
        self._report_waiting()

    def _report_waiting(self) -> None:
        waiting = list(self._unsent)
        self._unsent.clear()
        for end, frame in waiting:
            self.post_report(end, frame)

    def detach(self, *, refused: bool = False) -> None:
        """The device socket ended: every end on it breaks (the caller begins its phase again); one that is paired over
        the relay goes on. `refused`: the hub closed it as it does for a frame it does not know. Right after a frame
        about a relayed stream that may mean a hub from before the relay (a rollback). The hub closes a socket in the
        same way for other causes, such as a missed heartbeat, so only a second time on the next socket counts: a
        further frame would close every socket, so the open streams then end with their tickets."""
        self._send = None
        told, self._told = self._told, None
        again = self._refused
        self._refused = refused and told is not None and time.monotonic() - told < RENEW_AGAIN_SECONDS
        if again and self._refused:
            self._older_hub = True
        for end in list(self.ends.values()):
            if end.wire is None or not end.paired.is_set():
                end.fail("socket_closed")

    def deliver(self, frame: Mapping[str, Any]) -> None:
        """A `run.*` frame of the hub (`agent_runner.sync.ws`); a frame for no open end is dropped."""
        if frame.get("type") == "run.relay" and self._older_hub:
            self._older_hub = False
            self._report_waiting()
        end = self.ends.get((str(frame.get("placement")), str(frame.get("phase")), str(frame.get("role"))))
        # a hub from before the relay closes streams on the device sockets too: only a word about a relayed one counts
        relayed = end is not None and end.relaying is not None
        if frame.get("type") == "run.relay" or (frame.get("type") == "run.closed" and relayed):
            self._told = None
            self._refused = False
        if end is not None:
            end.take(frame)

    async def emit(self, frame: Mapping[str, Any]) -> None:
        send = self._send
        if send is None:
            raise StreamBroken("socket_closed")
        try:
            await send(json.dumps(frame, separators=(",", ":")))
        except Exception as error:
            raise StreamBroken(type(error).__name__) from None

    async def tell(self, frame: Mapping[str, Any]) -> None:
        """Send a frame about a relayed stream, unless the hub does not know the relay any more (`detach`)."""
        if self._older_hub:
            raise StreamBroken("relay_unknown")
        before, now = self._told, time.monotonic()
        self._told = now  # the hub may refuse it before the sending returns
        try:
            await self.emit(frame)
        except StreamBroken:
            if self._told == now:  # not sent, so nothing can answer or refuse it; `detach` already forgot both
                self._told = before
            raise

    async def report(self, end: End, frame: dict[str, Any]) -> None:
        """Tell the hub that a relayed stream began or how it ended; what cannot be sent now waits
        for the next device socket. Once the source opened the phase again, a report of its earlier `end` is dropped,
        also when the new end left already: behind the new `run.open` the hub would take it for the new stream."""
        if self._last.get((end.placement, end.phase, end.role)) is not end:
            return
        try:
            await self.tell(frame)
        except StreamBroken:
            self._unsent.append((end, frame))

    def post_report(self, end: End, frame: dict[str, Any]) -> None:
        """`report` without waiting for it."""
        self._post(self.report(end, frame))

    def post(self, end: End, frame: Mapping[str, Any]) -> None:
        """Send a small frame of `end` (a credit) without waiting for it; a failure breaks nothing here (the socket's
        end does). Once `end` left, the frame is not sent: behind the `run.open` of an end that opened the phase again
        the hub would take it as that one's."""

        async def send() -> None:
            if self.ends.get((end.placement, end.phase, end.role)) is not end:
                return
            with suppress(StreamBroken):
                await self.emit(frame)

        self._post(send())

    def post_wire(self, end: End, wire: relay.Wire, message: bytes) -> None:
        """Send a small message of `end` to the relay without waiting; the end's own reader notices a failure."""

        async def send() -> None:
            if end.wire is wire:
                with suppress(Exception):
                    await wire.send(message)

        self._post(send())

    def _post(self, sending: Coroutine[Any, Any, None]) -> None:
        task = asyncio.ensure_future(sending)
        self._posted.add(task)
        task.add_done_callback(self._posted.discard)

    @asynccontextmanager
    async def connect(self, placement: str, phase: str, role: str) -> AsyncIterator[Socket]:
        """The phase's end in `role`, paired: `StreamBroken` when the hub refuses it, the other end does not join
        within `PAIR_SECONDS` or the socket is not open."""
        key = (placement, phase, role)
        if key in self.ends:
            raise StreamBroken("busy")
        end = self.ends[key] = End(self, placement, phase, role)
        if self._send is not None:  # else the hub gets no `run.open`, and the reports of the end before still hold
            self._last[key] = end
        try:
            await self.emit(end._frame("run.open"))
            try:
                await asyncio.wait_for(end.paired.wait(), PAIR_SECONDS)
            except TimeoutError:
                raise StreamBroken("unpaired") from None
            if end.broken is not None:
                raise StreamBroken(end.broken)
            end.owed = WINDOW
            end._grant()
            yield end
        finally:
            self.ends.pop(key, None)
            end.fail(LEFT)  # a sender that still holds the end stops now, also one that waits for credit
            await end.leave()
            # the hub hears that the end left - also after a break of this device's own (`stalled`, a record of
            # another form), so it frees the role and the socket's place at once; not after the hub's own `run.closed`
            # or once the socket is gone (the hub closes every end of a socket that ends)
            if end.relaying is None and not end.hub_closed and end.broken != "socket_closed":
                with suppress(StreamBroken):
                    await self.emit(end._frame("run.close"))


RUN_FRAME = '{"type":"run.'
"""The start of every frame of a placed run's stream (written compactly, type first, on both sides)."""
CHANNEL_ATTRIBUTE = "_runplace_channel"


def channel_for(context: Any) -> Channel:
    """The daemon's channel (built on first use; `agent_runner.sync.ws` attaches it to every device socket)."""
    found = getattr(context, CHANNEL_ATTRIBUTE, None)
    if isinstance(found, Channel):
        return found
    made = Channel()
    setattr(context, CHANNEL_ATTRIBUTE, made)
    return made


class Guarded:
    """The stream's end whose transport failures are `StreamBroken` (a closed socket, a silent peer): the caller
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
    client: Any, placement: str, phase: str, role: str, *, connect: Connect | None = None
) -> AsyncIterator[Socket]:
    """The phase's stream in `role`, paired, as a `Guarded` end (`StreamBroken` when it cannot be opened or paired).
    `client` is the daemon's `Channel` (its `connect` unless one is given). Only the opening and the pairing are judged
    here: an error of the caller's own work inside the block passes unchanged."""
    manager = (connect or client.connect)(placement, phase, role)
    try:
        socket = await manager.__aenter__()
    except StreamBroken:
        raise
    except Exception as error:
        raise StreamBroken(type(error).__name__) from None
    try:
        yield Guarded(socket)
    finally:
        with suppress(Exception):
            await manager.__aexit__(None, None, None)


def sealed_record(kind: bytes, sealed: bytes, sig: str) -> bytes:
    return kind + canonical({"sealed": b64u_encode(sealed), "sig": sig})


def part_record(index: int, sealed: bytes) -> bytes:
    return PART + _INDEX.pack(index) + sealed


async def receive(socket: Socket, timeout: float | None = None) -> tuple[bytes, bytes]:
    """The next record as `(kind, body)` (`StreamBroken` for a text message, an empty one or the stream's end)."""
    try:
        message = await (socket.recv() if timeout is None else asyncio.wait_for(socket.recv(), timeout))
    except Exception as error:  # a silent peer (`TimeoutError`) or the stream's end; a cancel passes
        raise StreamBroken(str(error) if isinstance(error, StreamBroken) else type(error).__name__) from None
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
