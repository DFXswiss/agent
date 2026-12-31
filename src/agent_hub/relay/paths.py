"""Which way a stream between two devices goes: through the relay process (`agent_hub.relay.server`) or, for a device
whose runner does not know it, through the device sockets of the main process (`agent_hub.runplace.stream`).

Both ends of one placement and phase must go the same way, and they open one after the other. So the way is chosen once,
at the first end that opens, and kept for the other one (`Paths.relayed`): through the
relay when the hub knows its address and both devices announced `run.relay` on the connection they hold now. An end that
already waits on the device socket keeps its peer there.

The hub admits each end exactly as before; only then does it sign the ticket. No fragment passes here: an end costs one
admission when it opens and one for each renewal. Everything runs on the event loop and in memory; a hub that restarts
forgets the choices, and the open streams run on, because the relay asks nobody. The renewal of an open end
(`run.renew`) needs no choice: it is admitted again and gets its ticket, whatever the hub remembers.

The tickets alone make no stream: an end may never reach the relay. So the source reports the pairing (`run.began`) and
the end (`run.ended`), and the hub records only what it reported. It reports a pairing only after the relay's own word
and an end only of a paired stream, so the hub does not ask whether it saw both ends open: a target that waits at the
relay stays there while the source opens again, or while the hub restarts, and opens nothing anew. All frames of the
source come in the order of its streams (`agent_runner.runplace.stream.Channel.report`), so its report always means the
stream it opened last, also when the target opened the phase again meanwhile.

A device that is revoked can renew no more. The hub also tells the other end of each of its streams at once (`peers`),
which then leaves; a stream whose other end cannot be told ends with the ticket (`agent_hub.relay.ticket.RUN_SECONDS`).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from agent_hub.relay import ticket
from agent_hub.relay.server import PATH
from agent_hub.runplace.stream import PEER, text

CHOICE_SECONDS = 3600
"""How long the hub remembers a stream after its last ticket: the source may report its end late."""
DIRECT_SECONDS = 5
"""How long an end that goes to the device sockets keeps its peer there before it has joined them."""


@dataclass
class Choice:
    until: float
    devices: dict[str, UUID] = field(default_factory=dict)
    """The device a ticket was issued for, by role."""
    admitted: dict[str, UUID] = field(default_factory=dict)
    """The device of the other end the admission named, by role: a hub that restarted knows it from the first end that
    opens, also when the other one waits at the relay and opens nothing anew. It says nothing about what opened."""
    opened: set[str] = field(default_factory=set)
    """The roles that opened the present stream; a renewal opens none."""
    source: str | None = None
    """What the hub heard of the source's own stream: `open`, then `paired`; None when it did not open here (the hub
    restarted, and a renewal named it)."""
    waited: bool = False
    """The target still waited at the relay when the source opened again: a further opening of the target may be the
    next stream's, also while the hub has not heard yet that the present one was paired."""


@dataclass(frozen=True)
class Ended:
    """A stream the hub knew has ended."""

    unrecorded: bool
    """The hub never heard that it began."""


class Paths:
    def __init__(self, origin: str, sign: Callable[[bytes], str], *, clock: Callable[[], float] = time.time) -> None:
        self.origin, self.sign, self.clock = origin, sign, clock
        self.choices: dict[tuple[UUID, str], Choice] = {}
        self.direct: dict[tuple[UUID, str], float] = {}
        """The phases whose first end was just sent to the device sockets, and until when that holds."""

    def relayed(self, placement: UUID, phase: str, *, peer: bool | None) -> bool:
        """Whether an end goes through the relay; `peer`: whether the other device's runner knows the relay, None while
        that device is not connected. A device that comes back with an older runner ends an earlier choice."""
        now = self.clock()
        self.choices = {key: item for key, item in self.choices.items() if item.until > now}
        self.direct = {key: until for key, until in self.direct.items() if until > now}
        key = (placement, phase)
        if peer is False:
            self.choices.pop(key, None)
        elif key not in self.direct and (peer is True or key in self.choices):
            return True
        self.direct[key] = now + DIRECT_SECONDS
        return False

    def frame(
        self,
        device: UUID,
        placement: UUID,
        phase: str,
        role: str,
        *,
        peer: UUID | None = None,
        renewing: UUID | None = None,
    ) -> str:
        """The frame `run.relay` with the ticket of an admitted end. A role that opens again begins a new stream.
        `peer`: for an end that opens, the device of the other end, only for `peers`.
        `renewing`: for a renewal, the device of the other end. It is recorded as well, so a hub that restarted knows
        both ends of the stream from the first renewal on (`peers`)."""
        now = self.clock()
        choice = self.choices.setdefault((placement, phase), Choice(0.0))
        choice.until = now + CHOICE_SECONDS
        if peer is not None:
            choice.admitted[PEER[role]] = peer
        if renewing is not None:
            choice.devices[PEER[role]] = renewing
        else:
            if role in choice.opened or (role == "target" and (choice.source == "paired" or choice.waited)):
                # a target that opens after the pairing opens the next stream, also when it waited through a second
                # opening of the source and so is not named for the present one
                choice.waited = (
                    role == "source" and choice.source == "open" and ("target" in choice.opened or choice.waited)
                )
                choice.opened.clear()
            choice.opened.add(role)
            if role == "source":
                choice.source = "open"
        choice.devices[role] = device
        signed = ticket.issue(
            self.sign, relay=self.origin, device=device, placement=placement, phase=phase, role=role, now=now
        )
        return text("run.relay", placement, phase, role, url=self.origin + PATH, ticket=signed)

    def began(self, device: UUID, placement: UUID, phase: str) -> bool:
        """Its source says that the relay paired the stream; False when the hub knows no such stream of this device or
        heard it before."""
        choice = self.choices.get((placement, phase))
        if choice is None or choice.devices.get("source") != device or choice.source != "open":
            return False
        choice.source = "paired"
        return True

    def ended(self, device: UUID, placement: UUID, phase: str) -> Ended | None:
        """Its source says that the stream ended: the next end that opens the phase chooses again, unless its target
        already did. None when the hub knows no such stream of this device."""
        choice = self.choices.get((placement, phase))
        if choice is None or choice.devices.get("source") != device:
            return None
        found = Ended(unrecorded=choice.source == "open")
        if choice.opened == {"target"}:
            choice.source = None
            del choice.devices["source"]
        else:
            del self.choices[placement, phase]
        return found

    def peers(self, device: UUID) -> list[tuple[UUID, UUID, str, str]]:
        """`(the other device, placement, phase, its role)` of every stream the revoked `device` has an end in."""
        return [
            (peer, placement, phase, role)
            for (placement, phase), choice in self.choices.items()
            for devices in [choice.admitted | choice.devices]
            if device in devices.values()
            for role, peer in devices.items()
            if peer != device
        ]


END_REASONS = frozenset({"source_left", "target_left", "expired", "flow", "broken"})
"""How a relayed stream ended for its source; `broken`: its own end failed, such as a lost connection to the relay, a
receiver that took nothing or a refused renewal."""
MAX_COUNT = 2**53 - 1


def ended(frame: Mapping[str, Any]) -> dict[str, Any]:
    """The audit detail of a device's `run.ended` (`ValueError` for another form): how the relayed stream ended for the
    source, how long it ran and how many bytes the source saw, both directions together."""
    reason, seconds, count = frame.get("reason"), frame.get("seconds"), frame.get("bytes")
    if reason not in END_REASONS or not _count(seconds) or not _count(count):
        raise ValueError("ended")
    return {"phase": frame["phase"], "reason": reason, "seconds": seconds, "bytes": count}


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_COUNT
