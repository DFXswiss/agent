"""The permission of one end of a relayed stream (`agent_hub.relay.ticket`)."""

from __future__ import annotations

import base64
import json
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_core.signing import HubSigner
from agent_hub.relay import ticket

RELAY = "wss://relay.example.test"
DEVICE = UUID("0193002d-0000-7000-8000-0000000000a1")
PLACEMENT = UUID("0193002d-0000-7000-8000-0000000000d1")
NOW = 1_800_000_000.0
PRIVATE = Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
SIGNER = HubSigner("hub-test", PRIVATE)


def issued(signer: HubSigner = SIGNER, *, now: float = NOW, phase: str = "workspace", role: str = "source") -> str:
    return ticket.issue(signer.sign, relay=RELAY, device=DEVICE, placement=PLACEMENT, phase=phase, role=role, now=now)


def checked(text: str, *, now: float = NOW, relay: str = RELAY) -> ticket.Ticket:
    return ticket.check(text, key=PRIVATE.public_key(), relay=relay, now=now)


def signed(payload: object) -> str:
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return f"{base64.urlsafe_b64encode(raw).decode().rstrip('=')}.{SIGNER.sign(ticket.LABEL + bytes(1) + raw)}"


def fields(**changed: object) -> dict[str, object]:
    text = issued().split(".")[0]
    found = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    return {**found, **changed}


@pytest.mark.parametrize("phase", sorted(ticket.PHASES))
@pytest.mark.parametrize("role", sorted(ticket.ROLES))
def test_a_ticket_names_exactly_the_end_it_was_issued_for(phase: str, role: str) -> None:
    assert checked(issued(phase=phase, role=role)) == ticket.Ticket(
        relay=RELAY,
        device=str(DEVICE),
        placement=str(PLACEMENT),
        phase=phase,
        role=role,
        opens_until=int(NOW) + ticket.OPEN_SECONDS,
        runs_until=int(NOW) + ticket.RUN_SECONDS,
    )


@pytest.mark.parametrize(("phase", "role"), [("other", "source"), ("workspace", "other")])
def test_no_ticket_is_issued_for_an_end_that_does_not_exist(phase: str, role: str) -> None:
    with pytest.raises(ValueError, match="no such end"):
        issued(phase=phase, role=role)


def test_a_ticket_of_another_key_or_another_relay_permits_nothing() -> None:
    other = HubSigner("hub-test", Ed25519PrivateKey.from_private_bytes(b"\x02" * 32))
    with pytest.raises(ticket.TicketInvalid, match="signature"):
        checked(issued(other))
    with pytest.raises(ticket.TicketInvalid, match="relay"):
        checked(issued(), relay="wss://other.example.test")


def test_a_signature_of_the_hub_over_something_else_is_no_ticket() -> None:
    payload = json.dumps(fields()).encode()
    text = f"{base64.urlsafe_b64encode(payload).decode().rstrip('=')}.{SIGNER.sign(payload)}"
    with pytest.raises(ticket.TicketInvalid, match="signature"):
        checked(text)


def test_a_changed_payload_breaks_the_signature() -> None:
    changed = signed(fields(role="target")).split(".")[0]
    with pytest.raises(ticket.TicketInvalid, match="signature"):
        checked(f"{changed}.{issued().split('.')[1]}")


def test_a_ticket_opens_until_its_time_and_the_clocks_may_differ_a_little() -> None:
    last = NOW + ticket.OPEN_SECONDS + ticket.SKEW_SECONDS
    assert checked(issued(), now=last)
    with pytest.raises(ticket.TicketInvalid, match="expired"):
        checked(issued(), now=last + 1)
    assert checked(issued(now=NOW + ticket.SKEW_SECONDS))
    with pytest.raises(ticket.TicketInvalid, match="too_long"):
        checked(issued(now=NOW + ticket.SKEW_SECONDS + 1))


@pytest.mark.parametrize("text", ["", "a", "a.b.c", "é.a", "a$.a", "a" * (ticket.MAX_TICKET + 1)])
def test_a_text_of_another_form_is_refused(text: str) -> None:
    with pytest.raises(ticket.TicketInvalid, match=r"form|signature"):
        checked(text)


@pytest.mark.parametrize(
    "payload",
    [
        b"no json",
        [],
        {},
        fields(v=2),
        fields(more=1),
        fields(device=1),
        fields(opens_until="1"),
        fields(runs_until=True),
        fields(phase="other"),
        fields(role="other"),
    ],
)
def test_a_signed_payload_of_another_form_is_refused(payload: object) -> None:
    with pytest.raises(ticket.TicketInvalid, match="payload"):
        checked(signed(payload))


def test_a_fresh_ticket_of_the_same_end_is_recognized() -> None:
    first, later = checked(issued()), checked(issued(now=NOW + 10), now=NOW + 10)
    assert later.same_end(first)
    assert not checked(issued(role="target")).same_end(first)
    assert not checked(issued(phase="result")).same_end(first)
