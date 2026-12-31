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
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from agent_hub.relay import ticket
from agent_hub.relay.server import PATH
from agent_hub.runplace.stream import text


@dataclass
class Choice:
    until: float
    devices: dict[str, UUID] = field(default_factory=dict)
    """The device a ticket was issued for, by role."""


class Paths:
    def __init__(self, origin: str, sign: Callable[[bytes], str], *, clock: Callable[[], float] = time.time) -> None:
        self.origin, self.sign, self.clock = origin, sign, clock
        self.choices: dict[tuple[UUID, str], Choice] = {}

    def relayed(self, placement: UUID, phase: str, *, peer: bool | None) -> bool:
        """Whether an end goes through the relay; `peer`: whether the other device's runner knows the relay, None while
        that device is not connected. A device that comes back with an older runner ends an earlier choice."""
        now = self.clock()
        self.choices = {key: item for key, item in self.choices.items() if item.until > now}
        key = (placement, phase)
        if peer is False:
            self.choices.pop(key, None)
            return False
        return peer is True or key in self.choices

    def frame(self, device: UUID, placement: UUID, phase: str, role: str) -> tuple[str, bool]:
        """`(the frame run.relay with the ticket of an admitted end, whether both roles hold their first one now)`."""
        now = self.clock()
        choice = self.choices.setdefault((placement, phase), Choice(0.0))
        choice.until = now + ticket.RUN_SECONDS
        joined = role not in choice.devices and len(choice.devices) == 1
        choice.devices[role] = device
        signed = ticket.issue(
            self.sign, relay=self.origin, device=device, placement=placement, phase=phase, role=role, now=now
        )
        return text("run.relay", placement, phase, role, url=self.origin + PATH, ticket=signed), joined

    def ended(self, device: UUID, placement: UUID, phase: str) -> bool:
        """Its source says that the stream ended: the next end that opens the phase chooses again. False when the hub
        knows no such stream of this device."""
        choice = self.choices.get((placement, phase))
        if choice is None or choice.devices.get("source") != device:
            return False
        del self.choices[placement, phase]
        return True


END_REASONS = frozenset({"source_left", "target_left", "expired"})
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
