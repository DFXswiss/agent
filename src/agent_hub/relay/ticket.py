"""The permission of one end of a relayed stream: signed by the hub, checked by the relay (`agent_hub.relay.server`).

The hub decides who may join (`agent_hub.runplace.stream.admitted`, `agent_hub.workplace.stream.admitted`) and puts the
decision into a ticket; the relay knows nothing but the hub's public key. A ticket names exactly one end - the device,
the placement, the phase and the role - and the one relay it is for (`relay`, its public origin), so a ticket of another
environment opens nothing here. It opens a connection until `opens_until` and allows the stream to run until
`runs_until`; a stream that goes on longer presents a fresh ticket of the same end (`same_end`).

Form: `<payload>.<signature>`, both base64url without padding; the payload is JSON with sorted keys. The signature is
Ed25519 over `LABEL`, a zero byte and the payload's bytes. The label keeps a ticket apart from everything else the hub
signs with the same key (`agent-response-v1` and the others).

A ticket is a bearer permission on a TLS connection. Whoever stole one would reach ciphertext only: the records are
sealed end to end and signed by the sending device (`agent_runner.runplace.seal`).
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

LABEL = b"agent-relay-ticket-v1"
VERSION = 1
OPEN_SECONDS = 60
"""How long a ticket opens a connection: the end connects at once, and its peer has as long to join."""
RUN_SECONDS = 300
"""How long a stream runs on one ticket. It bounds what a device that was revoked keeps when nobody can tell its peer, and
it is also how long the hub may be away before the open streams end; the ends renew every minute."""
SKEW_SECONDS = 30
"""How far the clocks of the hub and the relay may differ."""
MAX_TICKET = 2048
PHASES = frozenset({"workspace", "result", "calls"})
ROLES = frozenset({"source", "target"})


class TicketInvalid(ValueError):
    """The ticket permits nothing. The message names the reason and never a part of the ticket."""


@dataclass(frozen=True)
class Ticket:
    relay: str
    device: str
    placement: str
    phase: str
    role: str
    opens_until: int
    runs_until: int

    def same_end(self, other: Ticket) -> bool:
        return (self.relay, self.device, self.placement, self.phase, self.role) == (
            other.relay,
            other.device,
            other.placement,
            other.phase,
            other.role,
        )


def issue(
    sign: Callable[[bytes], str],
    *,
    relay: str,
    device: UUID,
    placement: UUID,
    phase: str,
    role: str,
    now: float,
) -> str:
    """The ticket of one admitted end; `sign` is the hub key's signature over the bytes it gets, base64url
    without padding (`agent_core.signing.HubSigner.sign`)."""
    if phase not in PHASES or role not in ROLES:
        raise ValueError("no such end")
    ticket = Ticket(
        relay=relay,
        device=str(device),
        placement=str(placement),
        phase=phase,
        role=role,
        opens_until=int(now) + OPEN_SECONDS,
        runs_until=int(now) + RUN_SECONDS,
    )
    payload = json.dumps({"v": VERSION, **asdict(ticket)}, sort_keys=True, separators=(",", ":")).encode()
    return f"{_encode(payload)}.{sign(_message(payload))}"


def check(text: str, *, key: Ed25519PublicKey, relay: str, now: float) -> Ticket:
    """The ticket `text` holds, if the hub signed it for this relay and it still opens (`TicketInvalid`). Nothing of
    the payload is read before its signature is verified."""
    if len(text) > MAX_TICKET:
        raise TicketInvalid("form")
    parts = text.split(".")
    if len(parts) != 2:
        raise TicketInvalid("form")
    payload, signature = _decode(parts[0]), _decode(parts[1])
    try:
        key.verify(signature, _message(payload))
    except InvalidSignature:
        raise TicketInvalid("signature") from None
    ticket = _parse(payload)
    if ticket.relay != relay:
        raise TicketInvalid("relay")
    if now > ticket.opens_until + SKEW_SECONDS:
        raise TicketInvalid("expired")
    if ticket.opens_until > now + OPEN_SECONDS + SKEW_SECONDS or ticket.runs_until > now + RUN_SECONDS + SKEW_SECONDS:
        raise TicketInvalid("too_long")
    return ticket


def _parse(payload: bytes) -> Ticket:
    try:
        found = json.loads(payload)
    except ValueError:
        raise TicketInvalid("payload") from None
    texts = ("relay", "device", "placement", "phase", "role")
    times = ("opens_until", "runs_until")
    if not isinstance(found, dict) or set(found) != {"v", *texts, *times} or found.pop("v") != VERSION:
        raise TicketInvalid("payload")
    if not all(isinstance(found[name], str) for name in texts) or not all(type(found[name]) is int for name in times):
        raise TicketInvalid("payload")
    if found["phase"] not in PHASES or found["role"] not in ROLES:
        raise TicketInvalid("payload")
    return Ticket(**found)


def _message(payload: bytes) -> bytes:
    return LABEL + b"\x00" + payload


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _decode(text: str) -> bytes:
    try:
        return base64.b64decode(text.encode("ascii") + b"=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (UnicodeEncodeError, binascii.Error):
        raise TicketInvalid("form") from None
