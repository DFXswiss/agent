"""The stream of a placed run between its two devices, over their device sockets (ADR-1776 section 4; rule E-67, rule
E-92, ADR-1191).

No hub API call carries a transfer. The two ends are the devices' own sockets `GET /v1/device/ws` (03-api.md section
6.2, an open call of ADR-1191 section 5 that this change does not make slower): each end sends text frames `run.*` on
it, and the hub hands each frame of one end to the other as background work of the two sockets, never inside an HTTP
request and without a statement per frame. The hub only streams in flight: it never retains, buffers or queues a copy
of a workspace - not in a table, a file, a log or its memory beyond the frames a receiver granted.

**Frames** (device to hub; the hub forwards `run.data` and `run.credit` to the other end with the receiver's `role`,
and answers `run.paired` and `run.closed`; `agent_runner.runplace.stream` is the device's side):

- `run.open {placement, phase, role}`: the end joins the phase `workspace` or `result` of the attempt in the role it
  names (`source` or `target`). The hub checks it once against the attempt's recorded row (`admitted`: the device holds
  that role, the phase is open, the lease lives), in a worker thread, and refuses it with `run.closed {reason:
  not_found}` otherwise; a second end of a role is refused (`role_taken`). Once both ends joined, both get `run.paired`.
  An end that waits longer than `PAIR_SECONDS` gets `run.closed {reason: unpaired}`; a socket holds at most
  `ENDS_PER_SOCKET` ends (`busy` beyond).
- `run.credit {placement, phase, role, n}`: the receiving end grants the other end `n` more fragments. An end holds at
  most `WINDOW` fragments of credit; the hub counts it, and a grant beyond that ends the transfer (`flow`), so at most
  `WINDOW` credit frames of one end wait in the sender's socket queue.
- `run.data {placement, phase, role, data, more}`: one fragment of a record (`data` base64url, at most
  `FRAGMENT_BYTES` raw bytes; `more` true while the record goes on). It costs the sender one credit: a fragment without
  credit ends the transfer (`flow`), so a sender can never put more than the receiver granted into the hub, and a slow
  or absent receiver only stops its own sender. The hub hands the frame to the receiver's socket at once (its data
  queue, behind the socket's hints, `agent_hub.stream.ws.DeviceSocket.offer_data`) and keeps nothing else.
- `run.close {placement, phase, role}`: the end leaves; the other end gets `run.closed {reason: source_left |
  target_left}`, the end that left hears nothing and may open the phase again at once. A device socket that ends closes
  every transfer it has an end in the same way.

A transfer lasts at most `STREAM_SECONDS` (`run.closed {reason: expired}`), one of the phase `calls` as long as its
placement runs (below); the hub, not a device, bounds it.

The same frames serve every placement, also one whose target is the session's own device: one socket then holds both
roles, and the frames go back on it with the other role (rule E-92: one device or two makes no difference).

Every record is ciphertext the hub cannot open, signed by the sending device's key (`agent_runner.runplace.seal`); the
hub learns only the pairing, the time and the byte count (the audit rows `run_stream.connect {phase}` and
`run_stream.close {phase, reason, seconds, bytes}`).

**The phase `calls`** (ML-18 of docs/platform/runner-host-inventory.md, ADR-2020 D-2020-13): the same frames carry the
calls of a work VM the hub placed on another device (`agent_hub.workplace`) - the records `call.open`, `call.data`,
`call.out` and `call.close` of `agent_runner.workvm.remote` and those of its long-lived processes, sealed for the
placement end to end, so the hub sees neither a kind nor a command, only fragments. Its `placement` is a row of
`hub.work_placement`, and its ends are checked by `agent_hub.workplace.stream.admitted` instead of `admitted` below;
everything else but its end by time - the pairing, the credit, the other bounds, the audit rows - is the same.

A stream of calls lasts as long as its placement runs, because it carries the relay of a job's SSH agent, which is not
begun again once it is cut, and relays overlap without an end, so no fixed time would fit. Every `STREAM_SECONDS` the
hub repeats the check of the target's end (`Channels._check`: one statement over the primary key, none per frame, and
no hint, which only a source's end causes) and ends the stream `expired` when the placement no longer runs, its lease
ran out or the switch is off. A check that fails, for example because the database does not answer, ends nothing: the
hub checks again after `CHECK_AGAIN_SECONDS`.

The phase exists only while the switch `work_vm_anywhere` is on (`calls` of
`parse` and `Channels.frame`): off, a frame that names it breaks the form exactly as before the phase existed
(`FrameInvalid`, the socket closes), without a statement, so switching the switch off ends the calls of every running
placed VM at their next frame.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.runplace import store

LOG = logging.getLogger("agent_hub.stream")
CALLS = "calls"
"""The phase of a placed work VM's calls (module docstring, "The phase `calls`")."""
PHASES = ("workspace", "result", CALLS)
ROLES = ("source", "target")
PEER = {"source": "target", "target": "source"}
FRAME_TYPES = frozenset({"run.open", "run.data", "run.credit", "run.close"})
FRAGMENT_BYTES = 40 * 1024
"""The most raw bytes of one fragment: its base64url and the frame's fields stay under the device socket's own frame
bound (`agent_hub.stream.ws.MAX_FRAME_BYTES`, 64 KiB), which this change leaves as it is."""
WINDOW = 16
"""The most fragments one end may hold of credit, so at most this many of one transfer's direction are on their way
through the hub at a time (16 x 40 KiB)."""
ENDS_PER_SOCKET = 4
"""The most ends one device socket holds at a time (both roles of a placement on the session's own device count as
two): a further end is refused `busy` and opened again later, so the socket's queue holds every frame its ends may be
handed (`agent_hub.stream.ws.DATA_BUFFER`) and a slow receiver slows its own transfers, never ends another one."""
PAIR_SECONDS = 60.0
"""How long one end waits for the other (the source polls the attempt's state every few seconds and joins at once)."""
STREAM_SECONDS = 3600.0
"""The longest one transfer stays open (a workspace of the largest size at a modest rate; a broken transfer is begun
again, nothing ran). A stream of the phase `calls` is checked at this interval instead (module docstring)."""
CHECK_AGAIN_SECONDS = 60.0
"""How long after a check of a stream of calls that failed the hub checks it again (module docstring)."""
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_DATA = re.compile(rf"[A-Za-z0-9_-]{{0,{4 * FRAGMENT_BYTES // 3 + 4}}}")


class Sink(Protocol):
    """The part of a device socket the stream writes to (`agent_hub.stream.ws.DeviceSocket`)."""

    device_id: UUID
    close_code: int | None
    """Set once the socket ended (`agent_hub.stream.ws.DeviceSocket`): an end that joins after that is not kept."""

    def offer_data(self, text: str) -> bool: ...


Admit = Callable[[UUID, UUID, str, str], Awaitable[bool]]
"""`admit(device, placement, phase, role)`: whether the end may join (`admitted`, in a worker thread)."""
Audit = Callable[[str, UUID, UUID, Mapping[str, int | str]], Awaitable[None]]
"""`audit(action, device, placement, detail)`: one audit row (`run_stream.connect`, `run_stream.close`)."""


class FrameInvalid(ValueError):
    """A `run.*` frame that breaks the form: the socket is closed like for any invalid frame."""


def parse(frame: Mapping[str, Any], *, calls: bool = False) -> tuple[str, UUID, str, str]:
    """`(type, placement, phase, role)` of a device's `run.*` frame, its other fields checked (`FrameInvalid`). The
    phase `calls` is a phase only with `calls` (the switch `work_vm_anywhere` on); otherwise it breaks the form like any
    unknown phase."""
    if not isinstance(frame, Mapping):
        raise FrameInvalid("frame")
    kind = frame.get("type")
    keys = {"type", "placement", "phase", "role"}
    if kind == "run.data":
        keys |= {"data", "more"}
    elif kind == "run.credit":
        keys |= {"n"}
    elif kind not in FRAME_TYPES:
        raise FrameInvalid("type")
    if set(frame) != keys:
        raise FrameInvalid("keys")
    placement, phase, role = frame["placement"], frame["phase"], frame["role"]
    if not isinstance(placement, str) or not _UUID.fullmatch(placement) or phase not in PHASES or role not in ROLES:
        raise FrameInvalid("fields")
    if phase == CALLS and not calls:
        raise FrameInvalid("fields")
    if kind == "run.data" and (
        not isinstance(frame["data"], str) or not _DATA.fullmatch(frame["data"]) or not isinstance(frame["more"], bool)
    ):
        raise FrameInvalid("data")
    if kind == "run.credit" and (
        not isinstance(frame["n"], int) or isinstance(frame["n"], bool) or not 1 <= frame["n"] <= WINDOW
    ):
        raise FrameInvalid("credit")
    return str(kind), UUID(placement), str(phase), str(role)


def text(kind: str, placement: UUID, phase: str, role: str, **extra: Any) -> str:
    return json.dumps(
        {"type": kind, "placement": str(placement), "phase": phase, "role": role, **extra}, separators=(",", ":")
    )


@dataclass(eq=False)
class End:
    sink: Sink
    role: str
    credit: int = 0
    """Fragments this end may still send (granted by the other end, at most `WINDOW`)."""


@dataclass(eq=False)
class Transfer:
    placement: UUID
    phase: str
    started: float
    ends: dict[str, End] = field(default_factory=dict)
    paired: bool = False
    bytes: int = 0
    timer: asyncio.TimerHandle | None = None


class Channels:
    """The transfers of this hub process (the hub runs as one process, `docs/platform/runbooks/hub-operation.md`, like
    the tunnels of `agent_hub.vnc.relay`). Every method runs on the event loop and returns at once: it hands frames to
    socket queues and never waits for a peer; only `run.open` waits for its one check in a worker thread."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.transfers: dict[tuple[UUID, str], Transfer] = {}

    async def frame(
        self, sink: Sink, frame: Mapping[str, Any], *, admit: Admit, audit: Audit, calls: bool = False
    ) -> None:
        """Handle one `run.*` frame of `sink`'s device (`FrameInvalid` for a frame that breaks the form; the phase
        `calls` only with `calls`, the switch `work_vm_anywhere` on)."""
        kind, placement, phase, role = parse(frame, calls=calls)
        if kind == "run.open":
            await self._open(sink, placement, phase, role, admit=admit, audit=audit)
            return
        found = self.transfers.get((placement, phase))
        end = None if found is None else found.ends.get(role)
        if found is None or end is None or end.sink is not sink:
            return  # a frame of an end that left (a race with its close): nothing to hand on
        if kind == "run.close":
            await self._close(found, f"{role}_left", audit=audit)
            return
        peer = found.ends.get(PEER[role])
        if not found.paired or peer is None:
            await self._close(found, "flow", audit=audit)
            return
        if kind == "run.credit":
            if peer.credit + int(frame["n"]) > WINDOW:
                # a grant beyond the window would put more credit frames into the sender's socket queue than it holds
                # room for (`agent_hub.stream.ws.DATA_BUFFER`) and could end another transfer of that socket
                await self._close(found, "flow", audit=audit)
                return
            peer.credit += int(frame["n"])
            forwarded = text("run.credit", placement, phase, PEER[role], n=int(frame["n"]))
        else:
            if end.credit < 1:
                await self._close(found, "flow", audit=audit)
                return
            end.credit -= 1
            found.bytes += len(frame["data"]) * 3 // 4
            forwarded = text("run.data", placement, phase, PEER[role], data=frame["data"], more=frame["more"])
        if not peer.sink.offer_data(forwarded):
            await self._close(found, f"{PEER[role]}_left", audit=audit)

    async def _open(  # noqa: PLR0911 - each refusal of an end answers apart
        self, sink: Sink, placement: UUID, phase: str, role: str, *, admit: Admit, audit: Audit
    ) -> None:
        key = (placement, phase)
        found = self.transfers.get(key)
        if found is not None and role in found.ends:
            sink.offer_data(text("run.closed", placement, phase, role, reason="role_taken"))
            return
        if self._ends_of(sink) >= ENDS_PER_SOCKET:
            sink.offer_data(text("run.closed", placement, phase, role, reason="busy"))
            return
        if not await admit(sink.device_id, placement, phase, role):
            sink.offer_data(text("run.closed", placement, phase, role, reason="not_found"))
            return
        if sink.close_code is not None:  # the socket ended while the check ran: `left` has already passed it
            return
        found = self.transfers.get(key)  # the check ran in a thread: another end may have joined meanwhile
        if found is None:
            found = self.transfers[key] = Transfer(placement, phase, self.clock())
            found.timer = asyncio.get_running_loop().call_later(
                PAIR_SECONDS, lambda: asyncio.ensure_future(self._expire(found, "unpaired", audit))
            )
        elif role in found.ends:
            sink.offer_data(text("run.closed", placement, phase, role, reason="role_taken"))
            return
        if self._ends_of(sink) >= ENDS_PER_SOCKET:  # another end of the socket joined while the check ran
            if not found.ends:
                await self._close(found, "busy", audit=audit)
            sink.offer_data(text("run.closed", placement, phase, role, reason="busy"))
            return
        found.ends[role] = End(sink, role)
        if len(found.ends) < 2:
            return
        found.paired = True
        if found.timer is not None:
            found.timer.cancel()
        self._bound(found, admit=admit, audit=audit)
        for item in found.ends.values():
            item.sink.offer_data(text("run.paired", placement, phase, item.role))
        await audit("run_stream.connect", sink.device_id, placement, {"phase": phase})

    def _ends_of(self, sink: Sink) -> int:
        return sum(1 for item in self.transfers.values() for end in item.ends.values() if end.sink is sink)

    async def _expire(self, found: Transfer, reason: str, audit: Audit) -> None:
        """The timer's end of a transfer. The callback only schedules this coroutine, so the second end may pair the
        transfer in between: the pair timer (`unpaired`) then ends nothing, the paired transfer keeps its own timer."""
        if self.transfers.get((found.placement, found.phase)) is not found:
            return
        if reason == "unpaired" and found.paired:
            return
        await self._close(found, reason, audit=audit)

    def _bound(self, found: Transfer, *, admit: Admit, audit: Audit) -> None:
        """The timer of a paired transfer: a stream of calls is checked again, every other transfer ends."""
        if found.phase == CALLS:
            self._check_later(found, STREAM_SECONDS, admit=admit, audit=audit)
            return
        found.timer = asyncio.get_running_loop().call_later(
            STREAM_SECONDS, lambda: asyncio.ensure_future(self._expire(found, "expired", audit))
        )

    def _check_later(self, found: Transfer, seconds: float, *, admit: Admit, audit: Audit) -> None:
        found.timer = asyncio.get_running_loop().call_later(
            seconds, lambda: asyncio.ensure_future(self._check(found, admit=admit, audit=audit))
        )

    async def _check(self, found: Transfer, *, admit: Admit, audit: Audit) -> None:
        """Whether a stream of calls may go on (module docstring, "The phase `calls`"): the check its target's end
        passed when it opened, once more. A stream that ended meanwhile gets no further timer."""
        seconds = STREAM_SECONDS
        try:
            if not await admit(found.ends["target"].sink.device_id, found.placement, found.phase, "target"):
                await self._close(found, "expired", audit=audit)
        except Exception:
            LOG.warning("the check of the calls stream of %s failed", found.placement, exc_info=True)
            seconds = CHECK_AGAIN_SECONDS
        if self.transfers.get((found.placement, found.phase)) is found:
            self._check_later(found, seconds, admit=admit, audit=audit)

    async def _close(self, found: Transfer, reason: str, *, audit: Audit) -> None:
        """End `found` once and tell its ends. The end that left hears nothing: it waits for no answer, and it may have
        opened the same phase again meanwhile, whose new end would take this frame as its own. A transfer that ended
        already ends nothing: the one opened again under its key stays (a late answer of `_check`)."""
        key = (found.placement, found.phase)
        if self.transfers.get(key) is not found:
            return
        del self.transfers[key]
        if found.timer is not None:
            found.timer.cancel()
        for item in found.ends.values():
            if reason == f"{item.role}_left":
                continue
            item.sink.offer_data(text("run.closed", found.placement, found.phase, item.role, reason=reason))
        if found.paired:
            device = next(iter(found.ends.values())).sink.device_id
            await audit(
                "run_stream.close",
                device,
                found.placement,
                {
                    "phase": found.phase,
                    "reason": reason,
                    "seconds": int(self.clock() - found.started),
                    "bytes": found.bytes,
                },
            )

    async def left(self, sink: Sink, *, audit: Audit) -> None:
        """`sink`'s socket ended: every transfer it has an end in closes (the other end gets `<role>_left`)."""
        for found in [item for item in self.transfers.values() if any(end.sink is sink for end in item.ends.values())]:
            role = next(end.role for end in found.ends.values() if end.sink is sink)
            await self._close(found, f"{role}_left", audit=audit)


CHANNELS = Channels()
"""The hub process's transfers of placed runs."""


def admitted(connection: Any, device: UUID, placement: UUID, *, phase: str, role: str, now: datetime) -> store.Attempt:
    """The attempt an end may join, judged only from the authenticated device, the role its frame names and the
    attempt's recorded row - never from the pairing state or the order of the ends (rule E-92: a placement on the
    session's own device is judged exactly like one on two devices). `not_found` unless: the device is the attempt's
    recorded `source` (role `source`) or `target` (role `target`) - one device that is both may join as either, each
    role once (`Channels` refuses a second end of a role); the phase is open - the workspace while the attempt is placed
    or accepted, the result while it runs or within `store.RESULT_KEEP` after it ended after its start; and a live
    attempt's lease has not run out. One or two statements over the primary key. The phase `calls` belongs to a placed
    work VM (`agent_hub.workplace.stream.admitted`), never to a run."""
    if role not in ROLES or phase not in PHASES or phase == CALLS:
        raise HubError("not_found")
    found = store.of_target_or_source(connection, device, placement)
    if (found.source if role == "source" else found.target) != device:
        raise HubError("not_found")
    if found.state in store.LIVE and store.lapsed(found.expires_at, now):
        raise HubError("not_found")
    if phase == "workspace" and found.state not in ("placed", "accepted"):
        raise HubError("not_found")
    if phase == "result" and not (
        found.state == "running" or (found.state == "ended" and store.ended_within(connection, found.id, now))
    ):
        raise HubError("not_found")
    return found
