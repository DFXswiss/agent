"""U-HUB-subprotocol: the signature of a browser's WebSocket upgrade travels in its subprotocol offer
(`agent_hub.http.subprotocol`, KONZEPT E-56 change of 2026-12-04): the offer becomes the four signature headers, the
answer names `agent-tunnel-v1`, and every malformed offer is refused like malformed headers."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import MutableMapping
from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.http import subprotocol
from agent_hub.http.subprotocol import AUTH_PREFIX, SUBPROTOCOL, accepting, offered, signature_headers

VALUES = ["session.0123456789abcdef0123456789abcdef", "2026-12-04T17:00:00Z", "AAAAAAAAAAAAAAAAAAAAAA", "c2ln"]


def auth(values: list[str] = VALUES) -> str:
    raw = "\n".join(values).encode("ascii")
    return AUTH_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def scope(*protocols: str, extra: list[tuple[bytes, bytes]] | None = None) -> dict[str, Any]:
    headers = [(b"host", b"hub.example"), *(extra or [])]
    headers += [(b"Sec-WebSocket-Protocol", value.encode("latin-1")) for value in protocols]
    return {"type": "websocket", "headers": headers}


def test_the_offer_becomes_the_signature_headers() -> None:
    upgrade = scope(f"{SUBPROTOCOL}, {auth()}")
    assert signature_headers(upgrade) is True
    added = upgrade["headers"][-4:]
    assert added == [
        (b"agent-key", VALUES[0].encode()),
        (b"agent-time", VALUES[1].encode()),
        (b"agent-nonce", VALUES[2].encode()),
        (b"agent-signature", VALUES[3].encode()),
    ]


def test_the_offer_may_come_in_several_header_lines() -> None:
    upgrade = scope(SUBPROTOCOL, auth())
    assert offered(upgrade) == [SUBPROTOCOL, auth()]
    assert signature_headers(upgrade) is True


def test_an_upgrade_without_the_offer_is_unchanged() -> None:
    for upgrade in (scope(), scope(SUBPROTOCOL), scope("chat, , other")):
        before = list(upgrade["headers"])
        assert signature_headers(upgrade) is False
        assert upgrade["headers"] == before
    assert signature_headers({"type": "websocket"}) is False


@pytest.mark.parametrize(
    "protocols",
    [
        (auth(),),  # without agent-tunnel-v1
        (f"{SUBPROTOCOL}, {auth()}, {auth()}",),  # two auth items
        (f"{SUBPROTOCOL}, {AUTH_PREFIX}",),  # empty
        (f"{SUBPROTOCOL}, {AUTH_PREFIX}@@@",),  # not base64url
        (f"{SUBPROTOCOL}, {AUTH_PREFIX}@@{auth()[len(AUTH_PREFIX) :]}",),  # a valid item with foreign characters
        (f"{SUBPROTOCOL}, {auth()}==",),  # a valid item with padding
        (f"{SUBPROTOCOL}, {auth()[:-1]}+",),  # the standard alphabet
        (f"{SUBPROTOCOL}, {AUTH_PREFIX}A",),  # a length base64 cannot have
        (f"{SUBPROTOCOL}, {auth(VALUES[:3])}",),  # three lines
        (f"{SUBPROTOCOL}, {auth([*VALUES[:3], ''])}",),  # an empty line
        (f"{SUBPROTOCOL}, {auth([*VALUES[:3], 'with space'])}",),  # not visible ASCII
        (f"{SUBPROTOCOL}, {AUTH_PREFIX}{'A' * 600}",),  # too long
    ],
)
def test_a_malformed_offer_is_refused(protocols: tuple[str, ...]) -> None:
    with pytest.raises(HubError) as refused:
        signature_headers(scope(*protocols))
    assert refused.value.code == "signature_missing"


def test_headers_and_an_offer_together_are_refused() -> None:
    upgrade = scope(f"{SUBPROTOCOL}, {auth()}", extra=[(b"Agent-Key", VALUES[0].encode())])
    with pytest.raises(HubError) as refused:
        signature_headers(upgrade)
    assert refused.value.code == "signature_missing"


def test_the_answer_names_the_subprotocol() -> None:
    sent: list[MutableMapping[str, Any]] = []

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    wrapped = accepting(send)

    async def run() -> None:
        await wrapped({"type": "websocket.accept"})
        await wrapped({"type": "websocket.accept", "subprotocol": "kept"})
        await wrapped({"type": "websocket.send", "bytes": b"x"})

    asyncio.run(run())
    assert sent == [
        {"type": "websocket.accept", "subprotocol": SUBPROTOCOL},
        {"type": "websocket.accept", "subprotocol": "kept"},
        {"type": "websocket.send", "bytes": b"x"},
    ]


def test_the_longest_item_fits_the_signature_values() -> None:
    longest = auth(["session." + "f" * 32, "2026-12-04T17:00:00Z", "A" * 22, "A" * 86])
    assert len(longest) < subprotocol.MAX_AUTH
