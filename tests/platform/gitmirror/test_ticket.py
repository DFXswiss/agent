"""The tickets of the Git mirror: one form, verified strictly."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_gitmirror import ticket
from agent_gitmirror.ticket import FETCH, SYNC, TicketError
from tests.platform.gitmirror.kit import HUB_KEY, REPO, SIGNING_KEY, payload

NOW = 1_800_000_000.0
UUID = "01a2cb43-fdf6-7719-b1cd-30bbc559c537"


def encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def signed(raw: bytes, segment: str | None = None) -> str:
    """A ticket whose signature is right for the text of its first segment, whatever that holds."""
    text = encoded(raw) if segment is None else segment
    signature = Ed25519PrivateKey.from_private_bytes(SIGNING_KEY).sign(ticket.CONTEXT + text.encode())
    return f"{text}.{encoded(signature)}"


def fetch(**changes: Any) -> dict[str, Any]:
    return payload(FETCH, exp=int(NOW) + 60) | {"device": UUID, "op": UUID} | changes


def code(text: str, use: str = FETCH, repo: str | None = REPO) -> str:
    with pytest.raises(TicketError) as refused:
        ticket.verify(HUB_KEY, text, use=use, repo=repo, now=NOW)
    return refused.value.code


def test_the_form_is_the_documented_one() -> None:
    """The bytes another implementation has to make: compact sorted JSON, the context and the first segment signed."""
    raw = f'{{"device":"{UUID}","exp":1800000060,"op":"{UUID}","repo":"{REPO}","use":"git.fetch","v":1}}'.encode()
    assert ticket.sign(SIGNING_KEY, fetch()) == signed(raw)
    assert ticket.sign(Ed25519PrivateKey.from_private_bytes(SIGNING_KEY).sign, fetch()) == signed(raw)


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
    assert encoded(b"[]") == "W10"
    assert code(signed(b"", "W11")) == "ticket_invalid"


@pytest.mark.parametrize("text", ["", "a", "a.b.c", "a b.c", "a=.b", "a.b", ".b", "a." + "b" * 2048])
def test_a_text_that_is_no_ticket(text: str) -> None:
    assert code(text) == "ticket_invalid"


def test_another_key() -> None:
    assert code(ticket.sign(bytes(32), fetch())) == "ticket_invalid"


def test_expired_and_of_another_repository_or_use() -> None:
    assert code(ticket.sign(SIGNING_KEY, fetch(exp=int(NOW) - 31))) == "ticket_expired"
    assert code(ticket.sign(SIGNING_KEY, fetch(repo="acme/other"))) == "ticket_repo"
    assert code(ticket.sign(SIGNING_KEY, fetch()), SYNC) == "ticket_repo"
