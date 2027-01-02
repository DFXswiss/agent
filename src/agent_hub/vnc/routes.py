"""Routes of the VNC tunnels (ADR-106 section 3; 03-api.md sections 4.10a and 6.3).

| Route | Right |
|---|---|
| `GET /v1/vnc/{request}` (WebSocket) | `owner`: who signed the active root, or the user's agent with full access |
| `POST /v1/device-requests` with a `vnc.open` | decided here for an agent (`screen_asked`) |
| `POST /v1/vnc/{request}/passes` | `owner`: the user of its own root, or the user's agent with full access |
| `GET /v1/device/vnc/{request}` (WebSocket) | `device_addressed`: the serving device of an active `vnc.open` root |

The pass is how the person's web page hands exactly one screen to the helper on the same computer
(`agent_hub.vnc.passes`, ADR-106 section 3a). The helper opens the client end `GET /v1/vnc/{request}` with it: it signs
with the key the computer is paired with, which must belong to the request's user, and sends the pass in the header
`PASS_HEADER`, never in the URL, so no access log holds it. That key alone opens nothing.

The device end is admitted by the rule every device request is kept by (`agent_hub.requests.store.serves`): a device
eligible for the user's `CK`, or for an admin's `vnc.open` of an organization's login (ADR-1892) a device that holds
the organization's credential key while the sender is an active admin.

The upgrade passes the signature gate like `GET /v1/device/ws`. Closed with a policy violation before anything is
relayed are a request that is unknown, of another user or device, of another kind, a follow-up or closed, and a client
end whose key does not act as the one who signed the request and presents no unused pass of the person: the agent of a
person holds the screens it asked for itself for its user (ADR-106 section 3b), never those of the user's web session or
of another agent. One agent is no stranger to its person's screen: the agent to which the person gave full access takes
the pass and joins the screen its person opened, as itself, decided in the transaction that admits it, audited
`agent.proof` and told to the person (`agent_hub.agents.ownact`, ADR-5429). The client end ends with its key: a
revoked agent or an ended session keeps no open screen (`relay.Tunnels.close_keys`). The person's hosted orchestrator
is that agent too: it asks a device for a screen and holds its client end through the relay of its session, decided,
audited and told the same way (`screen_asked`, `joined_row`, ADR-5546). The agent of every other platform session acts
as a session and gets no screen. The work happens in `agent_hub.vnc.relay`.

The same two WebSockets carry the steps and answers of `browser.operate` (ADR-5285): the person's tool operates a
sandbox browser. Its tunnel follows the same rules with these differences: an agent paired to a platform session may
hold the client end of its own request, since nothing opens on a computer; no pass exists for it; and the agent with
full access joins none its person opened. Its audit rows are `browser_operate.connect` and `browser_operate.close`.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from starlette.websockets import WebSocket

from agent_hub.agents import fullaccess, ownact
from agent_hub.agents.identity import actor
from agent_hub.agents.scope import session_paired
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.fields import Empty
from agent_hub.auth.keys import Principal
from agent_hub.credentials.eligibility import is_eligible
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications.rules import Notification, publish_rows, publish_rows_async
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.requests import store
from agent_hub.stream.service import ended_keys
from agent_hub.vnc import relay
from agent_hub.vnc.passes import PASS_BYTES, PASS_SECONDS, PASSES

router = HubRouter()
KIND = "vnc.open"
OPERATE = "browser.operate"
AUDIT_PREFIX = {KIND: "vnc", OPERATE: "browser_operate"}
"""The kinds whose tunnels these routes carry and the area of their audit actions (`relay.Tunnels.run`)."""
PASS_HEADER = "Agent-Screen-Pass"


def hub_context(websocket: WebSocket) -> HubContext:
    return cast(HubContext, websocket.app.state.hub)


def open_root(connection: Any, request_id: UUID | None, now: datetime, *kinds: str) -> store.RequestRow:
    """The active root request `request_id` of one of `kinds` (`not_found` for anything else; also for the terminal
    tunnels of `agent_hub.terminal.routes`)."""
    row = None if request_id is None else store.load(connection, request_id)
    if row is None or row.kind not in kinds or row.follows or not row.active(now):
        raise HubError("not_found")
    return row


def screen_asked(
    connection: Any, principal: Principal, row: store.RequestRow, now: datetime, *, replayed: bool = False
) -> list[Notification]:
    """The decision on a `vnc.open` an agent sends, in the transaction that stores it: the notice for the person, to
    publish after the commit; nothing for every other request.

    - An agent paired to a platform session sends one only as the person's hosted orchestrator with full access
      (`ownact.acted`, ADR-5546): the root asks a device for a screen (`screen_open`), the follow-up for the key of a
      screen that is offered already (`screen_key`). The agent of every other session is `403 forbidden`, a revoked one
      `401 key_revoked`, and the transaction keeps nothing of the request.
    - An agent on a computer of the person with its own identity sends the follow-up only with full access
      (`screen_key`, ADR-5429); its root is the person's own act there (ADR-106 section 3b). The key that holds the
      person's identity asks as the person.
    - A request the hub stored before (`replayed`) is decided again and leaves no second row."""
    if row.kind != KIND or principal.kind != "agent":
        return []
    in_session = session_paired(principal)
    if not in_session and (not row.follows or actor(principal).id == str(user_id(principal))):
        return []
    if replayed:
        fullaccess.require_active_full(connection, principal)
        return []
    if row.follows:
        return ownact.acted(connection, principal, ownact.SCREEN_KEY, row.follows, now)
    return ownact.acted(connection, principal, ownact.SCREEN_OPEN, row.id, now)


def client_row(
    connection: Any,
    user: UUID,
    request_id: UUID | None,
    now: datetime,
    *kinds: str,
    sender: Callable[[store.RequestRow], str | None],
) -> store.RequestRow:
    """The request of the client end (module docstring), one of `kinds`; `sender`: who the connecting key acts as for
    that request, None for nobody."""
    row = open_root(connection, request_id, now, *kinds)
    if row.user_id != user:
        raise HubError("not_found")
    acting = sender(row)
    if acting is None or json.loads(row.envelope)["header"]["user"] != acting:
        raise HubError("forbidden")
    return row


def persons(row: store.RequestRow, user: UUID) -> bool:
    """Whether `user` signed the request `row` as itself: the screen the person opened, in the web or by the key that
    holds the person's identity."""
    return row.user_id == user and json.loads(row.envelope)["header"]["user"] == str(user)


def joined_row(
    connection: Any, principal: Principal, request_id: UUID | None, now: datetime, told: list[Notification]
) -> store.RequestRow:
    """The request of the client end for the key `principal` without a pass (module docstring). The agent of the
    person with its own identity, and every agent paired to a platform session, joins the screen its person opened
    only with full access, decided here in the transaction that admits the end (`ownact.acted`, ADR-5429); the notice
    for the person is added to `told`. An agent paired to a platform session holds the end of the screen it asked for
    itself only as the hosted orchestrator with full access, decided here again (ADR-5546): its act is the request,
    which has its row, so the end leaves none. The end of a `browser.operate` belongs to the key that acts as the one
    who signed it, also in a platform session, and is no act of an agent (ADR-5285)."""
    user, sender = user_id(principal), actor(principal).id
    in_session = session_paired(principal)
    row = open_root(connection, request_id, now, *AUDIT_PREFIX)
    if row.kind != KIND:
        return client_row(connection, user, request_id, now, row.kind, sender=lambda _row: sender)
    if principal.kind == "agent" and (sender != str(user) or in_session) and persons(row, user):
        told.extend(ownact.acted(connection, principal, ownact.SCREEN_JOIN, row.id, now))
        return row
    row = client_row(connection, user, request_id, now, KIND, sender=lambda _row: sender)
    if in_session:
        fullaccess.require_active_full(connection, principal)
    return row


def device_row(
    connection: Any, device: UUID, request_id: UUID | None, now: datetime, root_key: bytes = b""
) -> store.RequestRow:
    """The request of the device end (module docstring)."""
    row = open_root(connection, request_id, now, *AUDIT_PREFIX)
    if row.device_id != device or not store.serves(connection, device, row, root_key):
        raise HubError("not_found")
    return row


def addressed(connection: Any, device: UUID, row: store.RequestRow) -> store.RequestRow:
    """`row` when it is addressed to `device` and the device still serves its user, else `not_found` (the terminal
    tunnels; a `vnc.open` of an organization's login is served by the rule of `store.serves`, `device_row`)."""
    if row.device_id != device or not is_eligible(connection, device, row.user_id):
        raise HubError("not_found")
    return row


def auditor(context: HubContext, row: store.RequestRow) -> relay.Audit:
    """The audit rows of a tunnel (metadata only): the request's user as actor, the device and the request as
    target."""

    async def audit(action: str, detail: Mapping[str, int | str]) -> None:
        entry = AuditRow(
            at=context.clock(),
            actor_kind="user",
            actor_id=row.user_id,
            action=action,
            result="ok",
            device_id=row.device_id,
            target_kind="device_request",
            target_id=str(row.id),
            detail=dict(detail),
        )

        def write() -> None:
            with transaction(context.pool) as connection:
                append_audit(connection, entry)

        await asyncio.to_thread(write)

    return audit


async def _tunnel(
    websocket: WebSocket,
    side: str,
    request: str,
    find: Callable[[Any, UUID | None, datetime], store.RequestRow],
    key: str | None = None,
    *,
    told: list[Notification] | None = None,
) -> None:
    """Hold one end; `told`: the notices `find` wrote in its transaction, published once it is committed."""
    context = hub_context(websocket)
    now = context.clock()

    def load() -> store.RequestRow:
        with transaction(context.pool) as connection:
            return find(connection, parse_id(request), now)

    try:
        row = await asyncio.to_thread(load)
    except HubError:
        await websocket.close(relay.POLICY_VIOLATION)
        return
    await publish_rows_async(context, told or [])
    seconds = (row.expires_at - now).total_seconds()

    async def valid() -> bool:
        return not await asyncio.to_thread(ended_keys, context, [] if key is None else [key])

    await relay.TUNNELS.run(
        side,
        websocket,
        row.id,
        seconds=seconds,
        audit=auditor(context, row),
        prefix=AUDIT_PREFIX[row.kind],
        key=key,
        valid=None if key is None else valid,
    )


@router.hub_websocket("/v1/vnc/{request}", auth="browser", right="owner")
async def client_tunnel(websocket: WebSocket, principal: CurrentPrincipal, request: str) -> None:
    """The owner's end of a VNC tunnel: a key that acts as the one who signed the request, the person's agent with
    full access for a screen its person opened, or the helper on the person's computer with the pass the person's web
    page gave it."""
    user = user_id(principal)
    token = websocket.headers.get(PASS_HEADER)
    told: list[Notification] = []

    def find(connection: Any, request_id: UUID | None, now: datetime) -> store.RequestRow:
        if token is None:
            return joined_row(connection, principal, request_id, now, told)
        return passed_row(connection, user, request_id, token, now)

    await _tunnel(websocket, relay.CLIENT, request, find, principal.key_id, told=told)


def _issue(context: HubContext, principal: Principal, request: str) -> dict[str, Any]:
    user, now = user_id(principal), context.clock()
    told: list[Notification] = []
    with transaction(context.pool) as connection:
        row = client_row(connection, user, parse_id(request), now, KIND, sender=lambda _row: str(user))
        if principal.kind == "agent":
            # the person's agent with full access takes the pass its person takes in the web (ADR-5429)
            told = ownact.acted(connection, principal, ownact.SCREEN_PASS, row.id, now)
    publish_rows(told, context.pool)
    return {"pass": b64u_encode(PASSES.issue(row.id, now)), "expires_in": PASS_SECONDS}


@router.post("/v1/vnc/{request}/passes", auth="browser", right="owner")
async def issue_pass(_body: Empty, request: str, principal: CurrentPrincipal, context: Context) -> dict[str, Any]:
    """A pass to this one screen for the helper on the person's computer, or for the person's agent with full
    access."""
    return await asyncio.to_thread(_issue, context, principal, request)


def passed_row(connection: Any, user: UUID, request_id: UUID | None, token: str, now: datetime) -> store.RequestRow:
    """The user's request whose unused pass is `token` (only the person's own identity gets one, `_issue`); the pass is
    used up."""
    row = open_root(connection, request_id, now, KIND)
    if row.user_id != user:
        raise HubError("not_found")
    try:
        presented = b64u_decode(token, PASS_BYTES)
    except CryptoError:
        raise HubError("not_found") from None
    if not PASSES.spend(row.id, presented, now):
        raise HubError("not_found")
    return row


@router.hub_websocket("/v1/device/vnc/{request}", auth="device", right="device_addressed")
async def device_tunnel(websocket: WebSocket, principal: ActiveDevice, request: str) -> None:
    """The device's end of a VNC tunnel."""
    device, root = device_id(principal), hub_context(websocket).config.platform_root_key
    await _tunnel(websocket, relay.DEVICE, request, lambda c, r, now: device_row(c, device, r, now, root))
