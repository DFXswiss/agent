"""The signature of a browser's WebSocket upgrade (03-api.md section 1, KONZEPT E-56 change of 2026-12-04).

A browser cannot set headers on a WebSocket upgrade; the only field its `WebSocket` API lets it fill is
`Sec-WebSocket-Protocol`. A browser that opens a hub WebSocket therefore offers two subprotocols:

- `agent-tunnel-v1`, which the hub names in its answer (a browser fails an upgrade whose answer names none of the
  subprotocols it offered), and
- `agent-auth.<b64u>`, where `<b64u>` is the unpadded base64url of the four signature header values `Agent-Key`,
  `Agent-Time`, `Agent-Nonce` and `Agent-Signature` in this order, each on its own line (`\\n`).

`signature_headers` turns that offer into the four headers before the gate parses them, so the upgrade passes the same
gate as every other request (`agent_hub.auth.gate`: the same text `agent-request-v1` over `GET`, the target and an empty
body, the time window, the nonce that is never taken twice). An upgrade that carries both the headers and the offer,
more than one `agent-auth.` item, an offer without `agent-tunnel-v1`, or an item that does not decode into four visible
ASCII lines is refused like malformed headers (`signature_missing`). An upgrade without the offer is unchanged: the
agent tool and the runner sign their upgrades with the headers themselves.

`accepting` names `agent-tunnel-v1` in the answer of an upgrade that offered it. Only the route decides to accept: an
upgrade the gate or the route refuses is closed as before.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Awaitable, Callable

from starlette.types import Message, Scope, Send

from agent_hub.auth.gate import SIGNED_HEADERS
from agent_hub.errors import HubError

SUBPROTOCOL = "agent-tunnel-v1"
AUTH_PREFIX = "agent-auth."
HEADER = b"sec-websocket-protocol"
ENCODED_RE = re.compile(r"[A-Za-z0-9_-]+")
MAX_AUTH = 512
"""The longest `agent-auth.` item taken (the four values are about 230 characters)."""


def offered(scope: Scope) -> list[str]:
    """The subprotocols the upgrade offers, in order (every `Sec-WebSocket-Protocol` header, comma separated)."""
    items: list[str] = []
    for name, value in scope.get("headers", []):
        if name.lower() == HEADER:
            items.extend(part.strip() for part in value.decode("latin-1").split(","))
    return [item for item in items if item]


def _values(item: str) -> list[bytes]:
    encoded = item[len(AUTH_PREFIX) :]
    # strict: only the unpadded base64url alphabet (the decoder alone would drop foreign characters and take padding)
    if len(item) > MAX_AUTH or ENCODED_RE.fullmatch(encoded) is None:
        raise HubError("signature_missing")
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (binascii.Error, ValueError):
        raise HubError("signature_missing") from None
    lines = raw.split(b"\n")
    if len(lines) != len(SIGNED_HEADERS) or not all(line and all(0x21 <= b <= 0x7E for b in line) for line in lines):
        raise HubError("signature_missing")
    return lines


def signature_headers(scope: Scope) -> bool:
    """Add the signature headers an upgrade carries in its subprotocol offer to `scope` (module docstring); whether the
    upgrade offered `agent-tunnel-v1` with them. `signature_missing` for an offer of the wrong form."""
    items = offered(scope)
    auth = [item for item in items if item.startswith(AUTH_PREFIX)]
    if not auth:
        return False
    if len(auth) != 1 or SUBPROTOCOL not in items:
        raise HubError("signature_missing")
    headers = list(scope.get("headers", []))
    if any(name.lower() in SIGNED_HEADERS for name, _ in headers):
        raise HubError("signature_missing")
    values = _values(auth[0])
    scope["headers"] = headers + list(zip(SIGNED_HEADERS, values, strict=True))
    return True


def accepting(send: Send) -> Callable[[Message], Awaitable[None]]:
    """A `send` that names `agent-tunnel-v1` in the accept message of the upgrade (module docstring)."""

    async def send_with_subprotocol(message: Message) -> None:
        if message.get("type") == "websocket.accept" and message.get("subprotocol") is None:
            message = {**message, "subprotocol": SUBPROTOCOL}
        await send(message)

    return send_with_subprotocol
