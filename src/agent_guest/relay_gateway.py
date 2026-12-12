"""The gateway routes of the further agent programs' families on port 7700 (ADR-1027 sections 7 and 9).

* ``POST /model/openai/v1/responses`` - wire ``openai-responses`` (``codex-app-server``)
* ``POST /model/google/v1beta/models/<model>:<method>`` - wire ``gemini`` (``antigravity-cli``, API-key mode)

Each request goes through these steps; the first that fails answers ``{"error": {"code", "message", "detail"?}}``:

1. **Session** - the session token as ``Authorization: Bearer``, ``x-api-key`` or the wire's own header
   (``x-goog-api-key``), exactly one distinct value, resolved by the control process for the connecting UID: else
   ``401 unauthorized`` (``429 rate_limited`` while the UID's failure limit holds).
2. **Wire** - the request must fit the family's wire (``wires.py``): else its status and code.
3. **Relay** - the request is handed to ``FORWARD``, the gateway's relay upstream of pull request #1030 (grant, model
   allow-list, turn gate, usage and streaming are the relay path's). Until #1030 connects it, ``FORWARD`` answers ``503
   combination_unavailable`` detail ``relay``: nothing leaves the VM, and there is no other upstream - no provider
   address and no provider key exist on this path.

The control process unreachable is ``503 unavailable`` (``api_routes/model.py``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from typing import Any

from agent_guest import peer
from agent_guest.apisock import ApiClient, AuthLimited
from agent_guest.relay import DETAIL_RELAY, UNAVAILABLE
from agent_guest.routing import Request, Response, json_response
from agent_guest.wires import Wire, WireRefused, WireRequest, wire_for


def relay_error(status: int, code: str, message: str, detail: str | None = None) -> Response:
    error: dict[str, Any] = {"code": code, "message": message}
    if detail is not None:
        error["detail"] = detail
    return json_response({"error": error}, status)


def session_token(headers: Message, wire: Wire) -> str | None:
    """The session token of a request (step 1); None if absent or ambiguous."""
    found: set[str] = set()
    authorization = headers.get_all("Authorization") or []
    if len(authorization) > 1:
        return None
    if authorization:
        scheme, _, token = authorization[0].partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        found.add(token.strip())
    for name in ("x-api-key", *wire.token_headers):
        values = headers.get_all(name) or []
        if len(values) > 1:
            return None
        if values and values[0].strip():
            found.add(values[0].strip())
    return found.pop() if len(found) == 1 else None


@dataclass(frozen=True)
class RelayCall:
    """A checked request of a relay-only family on its way to the relay upstream (step 3)."""

    session_id: str
    wire: Wire
    checked: WireRequest
    request: Request
    path: str
    raw: bytes


Forward = Callable[[RelayCall], Response]


def not_connected(call: RelayCall) -> Response:
    """``FORWARD`` until #1030 connects the relay upstream (module docstring, step 3)."""
    del call
    message = "Model access of this program runs only through the central model relay, which is not connected."
    return relay_error(503, UNAVAILABLE, message, DETAIL_RELAY)


FORWARD: list[Forward] = [not_connected]
"""The connection point of #1030: its relay upstream replaces the one entry."""


def forward(control: ApiClient, peer_table: str, request: Request, family: str, path: str) -> Response:
    wire = wire_for(family)
    try:
        token = session_token(request.headers, wire)
        session = control.resolve_session(token, peer.peer_uid(peer_table, request.server, request.peer))
    except AuthLimited:
        return relay_error(429, "rate_limited", "Too many failed session-token checks.")
    if session is None:
        return relay_error(401, "unauthorized", "The session token is missing or not valid.")
    assert request.stream is not None
    raw = request.stream.read()
    try:
        checked = wire.request(path, raw)
    except WireRefused as refused:
        return relay_error(refused.status, refused.code, "The request does not fit the program's wire.")
    return FORWARD[0](RelayCall(str(session["id"]), wire, checked, request, path, raw))
