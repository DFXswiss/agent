"""Routes of the terminal tunnels (KONZEPT E-56, ADR-544; 03-api.md sections 4.10 and 6.1).

| Route | Right |
|---|---|
| `GET /v1/sessions/{session}/terminal/{request}` (WebSocket) | `task:read` on the session's task, the request's user |
| `GET /v1/device/terminal/{request}` (WebSocket) | `device_addressed`: the device of an active `terminal.attach` root |

A tunnel belongs to one active `terminal.attach` root request (`agent_hub.requests.store`) and carries one SSH
connection from the person's `ssh` to the `sshd` the device starts in the session's VM (`agent_runner.terminal`). The
hub relays its records unopened with the relay of the VNC tunnels (`agent_hub.vnc.relay`, the same records,
`agent_runner.vnc.tunnel`): it never sees the screen or the keys.

The hub is where the person's right is checked, as for every prompt. The client end names the session; it joins only
when the request is the user's own (the user, or the user's agent: KONZEPT E-49), the session exists, runs on the
request's device and has not ended, and the user may read its task (`task:read`, also under a support release). The
access is `write` when the user may write the task (`task:write`, a support `write` release included, as for prompts),
else `read`; it is `read` for every session of a running review of a release, into which nobody puts words
(`agent_hub.release.review_runs`). Both ends learn session and access in their pairing message,
`{"type":"paired","session","access"}`; the device checks that it names the session of its request and attaches read-only
for `read`. Anything else is closed with a policy violation before anything is relayed: an unknown or ended request,
another user's, another kind, a follow-up, a session that is unknown, ended or on another device, or a task the user may not read. Every session of a task can be
attached, a subagent's as well as the main session (KONZEPT E-56, change of 2026-12-04): its rights are its task's.

The right is not only checked when the client end joins: every `RECHECK_SECONDS` the hub checks it again, and when the
user may no longer read the task, or the access is no longer the one granted (a writer who lost `task:write`, a
support release that ended), or the check itself fails, it closes the client end with a policy violation, which ends
the tunnel. The window then asks again and gets what the user may do now.

Audit (metadata only, `agent_hub.vnc.relay`): `terminal.connect {session_id, access}` and `terminal.close {reason,
seconds, bytes}`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime
from typing import Any
from uuid import UUID

from starlette.websockets import WebSocket

from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.release import review_runs
from agent_hub.requests import store
from agent_hub.sessions.derive import FINAL
from agent_hub.vnc import relay
from agent_hub.vnc.routes import addressed, auditor, hub_context, open_root

router = HubRouter()
KIND = "terminal.attach"
PREFIX = "terminal"
RECHECK_SECONDS = 60.0
"""How often the hub checks the person's right again while a tunnel is open (module docstring)."""


def client_side(
    connection: Any, user: UUID, session_id: UUID | None, request_id: UUID | None, now: datetime
) -> tuple[store.RequestRow, str]:
    """The request of the client end and the user's access to the session's task (module docstring)."""
    row = open_root(connection, request_id, now, KIND)
    if row.user_id != user or session_id is None:
        raise HubError("not_found")
    found = connection.execute(
        "SELECT s.device_id, s.state, t.wg_id, t.id FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
        " WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    device, state, wg, task = found
    # every session of the task, a subagent's as well as the main session (KONZEPT E-56, change of 2026-12-04)
    if device != row.device_id or state in FINAL or not rights.can(connection, user, rights.TASK_READ, wg_id=wg):
        raise HubError("not_found")
    writes = rights.can(connection, user, rights.TASK_WRITE, wg_id=wg, support_write=True)
    # nobody types into a running review of a release (`agent_hub.release.review_runs`)
    writes = writes and not review_runs.running(connection, [task])
    return row, rights.WRITE if writes else rights.READ


def device_side(connection: Any, device: UUID, request_id: UUID | None, now: datetime) -> store.RequestRow:
    """The request of the device end (module docstring)."""
    return addressed(connection, device, open_root(connection, request_id, now, KIND))


def paired(session: str, access: str) -> str:
    """The pairing message of both ends (module docstring)."""
    return json.dumps({"type": "paired", "session": session, "access": access}, separators=(",", ":"))


@router.hub_websocket("/v1/sessions/{session}/terminal/{request}", auth="browser", right="task:read")
async def client_tunnel(websocket: WebSocket, principal: CurrentPrincipal, session: str, request: str) -> None:
    """The person's end of a terminal tunnel."""
    context, user = hub_context(websocket), user_id(principal)
    now = context.clock()
    session_id = parse_id(session)

    def load() -> tuple[store.RequestRow, str]:
        with transaction(context.pool) as connection:
            return client_side(connection, user, session_id, parse_id(request), now)

    try:
        row, access = await asyncio.to_thread(load)
    except HubError:
        await websocket.close(relay.POLICY_VIOLATION)
        return
    text = paired(session, access)

    def current() -> str | None:
        with transaction(context.pool) as connection:
            try:
                return client_side(connection, user, session_id, row.id, context.clock())[1]
            except HubError:
                return None

    watcher = asyncio.create_task(rechecked(websocket, current, access))
    try:
        await relay.TUNNELS.run(
            relay.CLIENT,
            websocket,
            row.id,
            seconds=(row.expires_at - now).total_seconds(),
            audit=auditor(context, row),
            texts={relay.CLIENT: text, relay.DEVICE: text},
            connect={"session_id": session, "access": access},
            prefix=PREFIX,
        )
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await watcher


async def rechecked(websocket: WebSocket, current: Any, access: str) -> None:
    """Close the client end once the person's access is no longer `access` (module docstring). A check that fails (the
    database away, the pool exhausted) closes it too: the check fails closed, and the window asks again."""
    while True:
        await asyncio.sleep(RECHECK_SECONDS)
        try:
            unchanged = await asyncio.to_thread(current) == access
        except Exception:  # fail closed: an unchecked tunnel is never kept
            unchanged = False
        if not unchanged:
            with contextlib.suppress(Exception):
                await websocket.close(relay.POLICY_VIOLATION)
            return


@router.hub_websocket("/v1/device/terminal/{request}", auth="device", right="device_addressed")
async def device_tunnel(websocket: WebSocket, principal: ActiveDevice, request: str) -> None:
    """The device's end of a terminal tunnel."""
    context, device = hub_context(websocket), device_id(principal)
    now = context.clock()

    def load() -> store.RequestRow:
        with transaction(context.pool) as connection:
            return device_side(connection, device, parse_id(request), now)

    try:
        row = await asyncio.to_thread(load)
    except HubError:
        await websocket.close(relay.POLICY_VIOLATION)
        return
    seconds = (row.expires_at - now).total_seconds()
    await relay.TUNNELS.run(
        relay.DEVICE, websocket, row.id, seconds=seconds, audit=auditor(context, row), prefix=PREFIX
    )
