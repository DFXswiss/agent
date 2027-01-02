"""The tickets of the Git mirror: one form, verified strictly."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_core.signing import HubSigner
from agent_gitmirror import ticket
from agent_gitmirror.ticket import FETCH, SESSION_READ, SESSION_WRITE, SYNC, TicketError
from tests.platform.gitmirror.kit import HUB_KEY, REPO, SIGNING_KEY, payload

LABEL = b"agent-git-mirror-ticket-v1"
NOW = 1_800_000_000.0
UUID = "01a2cb43-fdf6-7719-b1cd-30bbc559c537"


def encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def signed(raw: bytes, segment: str | None = None) -> str:
    """A ticket whose signature is right for the bytes `raw`, whatever they hold; `segment` replaces their text."""
    signature = HubSigner("k1", Ed25519PrivateKey.from_private_bytes(SIGNING_KEY)).sign(LABEL + b"\x00" + raw)
    return f"{encoded(raw) if segment is None else segment}.{signature}"


def fetch(**changes: Any) -> dict[str, Any]:
    return payload(FETCH, exp=int(NOW) + 60) | {"device": UUID, "op": UUID} | changes


def code(text: str, use: str = FETCH, repo: str | None = REPO) -> str:
    with pytest.raises(TicketError) as refused:
        ticket.verify(HUB_KEY, text, use=use, repo=repo, now=NOW)
    return refused.value.code


def test_the_form_is_the_documented_one() -> None:
    """The bytes another implementation has to make: compact sorted JSON, signed behind the label and a zero byte."""
    raw = f'{{"device":"{UUID}","exp":1800000060,"op":"{UUID}","repo":"{REPO}","use":"git.fetch","v":1}}'.encode()
    assert ticket.sign(SIGNING_KEY, fetch()) == signed(raw)
    hub = HubSigner("k1", Ed25519PrivateKey.from_private_bytes(SIGNING_KEY))
    assert ticket.sign(hub.sign, fetch()) == signed(raw)


def test_a_signature_over_other_bytes() -> None:
    """Neither the text of the first segment nor the payload without the label is what the hub signs."""
    key = Ed25519PrivateKey.from_private_bytes(SIGNING_KEY)
    segment = ticket.sign(SIGNING_KEY, fetch()).split(".")[0]
    raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    for message in (LABEL + b"\n" + segment.encode(), LABEL + b"\x00" + segment.encode(), LABEL + raw, raw):
        assert code(f"{segment}.{encoded(key.sign(message))}") == "ticket_invalid"


@pytest.mark.parametrize("exp", [int(NOW) - 30, int(NOW), int(NOW) + 930])
def test_a_valid_ticket(exp: int) -> None:
    made = fetch(exp=exp)
    assert ticket.verify(HUB_KEY, ticket.sign(SIGNING_KEY, made), use=FETCH, repo=REPO, now=NOW) == made
    sync = payload(SYNC, exp=exp)
    assert ticket.verify(HUB_KEY, ticket.sign(SIGNING_KEY, sync), use=SYNC, repo=None, now=NOW) == sync


@pytest.mark.parametrize(
    "changes",
    [
        {"v": 2},
        {"v": True},
        {"v": 1.0},
        {"use": "git.push"},
        {"use": 1},
        {"repo": "Acme/widgets"},
        {"repo": "widgets"},
        {"repo": 1},
        {"device": "x"},
        {"op": None},
        {"exp": NOW + 60},
        {"exp": str(int(NOW) + 60)},
        {"exp": int(NOW) + 931},
        {"more": 1},
    ],
)
def test_a_signed_payload_of_another_form(changes: dict[str, Any]) -> None:
    assert code(ticket.sign(SIGNING_KEY, fetch(**changes))) == "ticket_invalid"


@pytest.mark.parametrize("missing", ["v", "repo", "device", "op", "exp", "use"])
def test_a_signed_payload_without_a_key(missing: str) -> None:
    made = fetch()
    del made[missing]
    assert code(ticket.sign(SIGNING_KEY, made)) == "ticket_invalid"


def test_a_sync_ticket_has_no_device() -> None:
    assert code(ticket.sign(SIGNING_KEY, payload(SYNC, exp=int(NOW), device=UUID)), SYNC) == "ticket_invalid"


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(fetch()).encode(),
        json.dumps(fetch(), separators=(",", ":")).encode().replace(b'"v":1', b'"v":2,"v":1'),
        b"[1]",
        b"{",
        b"\xff",
        b"[" * 1000,
    ],
)
def test_a_signed_payload_that_is_not_the_one_encoding(raw: bytes) -> None:
    assert code(signed(raw)) == "ticket_invalid"


def test_a_segment_with_loose_bits() -> None:
    """Two texts of one byte sequence: only the one the encoder writes is a ticket."""
    raw = f'{{"exp":{int(NOW) + 60},"repo":"acme/widget","use":"git.sync","v":1}}'.encode()
    text = encoded(raw)
    loose = text[:-1] + chr(ord(text[-1]) + 1)
    assert base64.urlsafe_b64decode(loose + "=") == raw
    assert ticket.verify(HUB_KEY, signed(raw), use=SYNC, repo=None, now=NOW)["repo"] == "acme/widget"
    assert code(signed(raw, loose), SYNC, None) == "ticket_invalid"


@pytest.mark.parametrize("text", ["", "a", "a.b.c", "a b.c", "a=.b", "a.b", ".b", "a." + "b" * 2048])
def test_a_text_that_is_no_ticket(text: str) -> None:
    assert code(text) == "ticket_invalid"


def test_another_key() -> None:
    assert code(ticket.sign(bytes(32), fetch())) == "ticket_invalid"


@pytest.mark.parametrize("use", [SESSION_WRITE, SESSION_READ])
def test_a_ticket_of_a_session(use: str) -> None:
    """It names the whole namespace, and a ticket of one use never verifies for another."""
    made = payload(use, exp=int(NOW) + 60)
    text = ticket.sign(SIGNING_KEY, made)
    assert ticket.verify(HUB_KEY, text, use=use, repo=REPO, now=NOW) == made
    for other in {FETCH, SYNC, SESSION_WRITE, SESSION_READ} - {use}:
        assert code(text, other) == "ticket_repo"
        assert code(ticket.sign(SIGNING_KEY, payload(other, exp=int(NOW) + 60)), use) == "ticket_repo"
    for name in ("org", "wg", "task", "session", "device", "op"):
        for wrong in ("../x", 1, UUID.upper()):
            assert code(ticket.sign(SIGNING_KEY, made | {name: wrong}), use) == "ticket_invalid"
        less = {key: value for key, value in made.items() if key != name}
        assert code(ticket.sign(SIGNING_KEY, less), use) == "ticket_invalid"


def test_expired_and_of_another_repository_or_use() -> None:
    assert code(ticket.sign(SIGNING_KEY, fetch(exp=int(NOW) - 31))) == "ticket_expired"
    assert code(ticket.sign(SIGNING_KEY, fetch(repo="acme/other"))) == "ticket_repo"
    assert code(ticket.sign(SIGNING_KEY, fetch()), SYNC) == "ticket_repo"
