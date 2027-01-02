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
`{"type":"paired","session","access"}`; the device checks that it names the session of its request and attaches
read-only for `read`. Anything else is closed with a policy violation before anything is relayed: an unknown or ended
request, another user's, another kind, a follow-up, a session that is unknown, ended or on another device, or a task
the user may not read. Every session of a task can be attached, a subagent's as well as the main session (KONZEPT
E-56, change of 2026-12-04): its rights are its task's.

The right is not only checked when the client end joins: every `RECHECK_SECONDS` the hub checks it again, and when the
user may no longer read the task, or the access is no longer the one granted (a writer who lost `task:write`, a
support release that ended), or the check itself fails, it closes the client end with a policy violation, which ends
the tunnel. The window then asks again and gets what the user may do now.

The device names in `ATTACH_HEADER` the main session it joins for and the number of this terminal (ADR-4681 section 8).
The hub stores it (the session's `terminal_attaches`) under the lock of the session's task and commits it before the
join reaches the relay, so before anybody is paired: from then on it closes the task by itself only after a report of
the session at rest that covers this number (`agent_hub.tasks.pending.unsaved_sql`). A task that was closed first
refuses the join. A runner that sends no header sends no such report either, so the hub closes none of its tasks on one.
The hub names the stored number in its answer to the join (`HELD_HEADER`), and the device starts nothing without it or
another proof. After the commit the task's attention record follows the signal `HELD` (`agent_hub.attention.signals`).

Audit (metadata only, `agent_hub.vnc.relay`): `terminal.connect {session_id, access}` and `terminal.close {reason,
seconds, bytes}`. After that row an open terminal keeps a subagent no longer, which the hub signals (`freed`,
`agent_hub.sessions.finished`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import Mapping
from datetime import datetime
from functools import partial
from typing import Any
from uuid import UUID

from starlette.websockets import WebSocket

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.release import review_runs
from agent_hub.requests import store
from agent_hub.sessions import taskstate
from agent_hub.sessions.derive import CLOSED, FINAL
from agent_hub.sessions.due import FREED_SIGNAL
from agent_hub.vnc import relay
from agent_hub.vnc.routes import addressed, auditor, hub_context, open_root

router = HubRouter()
KIND = "terminal.attach"
PREFIX = "terminal"
RECHECK_SECONDS = 60.0
"""How often the hub checks the person's right again while a tunnel is open (module docstring)."""
ATTACH_HEADER = "Agent-Terminal-Attach"
"""`<session>:<number>` of the terminal the device joins for (`agent_runner.terminal.requests.ATTACH_HEADER`)."""
HELD_HEADER = "Agent-Terminal-Held"
"""That number in the hub's answer to the join: it is stored (`agent_runner.terminal.requests.HELD_HEADER`)."""
HELD = "terminal.held"
"""The signal of a new hold, with the `task_id` (`agent_hub.attention.signals`)."""
NUMBER = re.compile(r"[1-9][0-9]{0,8}", re.ASCII)
"""The form of that number: always within the column's `integer`."""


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


def hold(connection: Any, device: UUID, named: str | None) -> UUID | None:
    """Keep the task of the main session open for the terminal its device joins for (`ATTACH_HEADER`, module
    docstring); the task when this changed what is kept. Without the header (an older runner, a subagent's pane)
    nothing is kept."""
    if named is None:
        return None
    session, _, text = named.partition(":")
    session_id = parse_id(session)
    if session_id is None or NUMBER.fullmatch(text) is None:
        raise HubError("not_found")
    found = connection.execute(
        "SELECT task_id FROM hub.session WHERE id = %s AND device_id = %s AND depth = 0", (session_id, device)
    ).fetchone()
    # the lock every close takes: it is over and its task closed, or it reads the number written here
    task = None if found is None else taskstate.lock_task(connection, found[0])
    if task is None or task.state == CLOSED:
        raise HubError("not_found")
    changed = connection.execute(
        "UPDATE hub.session SET terminal_attaches = %(number)s WHERE id = %(session)s"
        " AND COALESCE(terminal_attaches, 0) < %(number)s",
        {"number": int(text), "session": session_id},
    ).rowcount
    return task.id if changed else None


def device_join(context: Any, device: UUID, request_id: UUID | None, named: str | None) -> store.RequestRow:
    """Admit the device end and keep the task for its terminal, in one transaction. What follows from a new hold, the
    attention record and its frame, is no work of this request: it is announced after the commit (`HELD`)."""
    with transaction(context.pool) as connection:
        row = device_side(connection, device, request_id, context.clock())
        task = hold(connection, device, named)
    if task is not None:
        signals.emit(HELD, task_id=task)
    return row


def freed(detail: Mapping[str, int | str]) -> None:
    """The closed tunnel keeps its session no longer (`agent_hub.sessions.due.FREED_SIGNAL`)."""
    signals.emit(FREED_SIGNAL, session_id=UUID(str(detail["session_id"])), bound=0)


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
            closed=freed,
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
    named = websocket.headers.get(ATTACH_HEADER)
    try:
        row = await asyncio.to_thread(device_join, context, device, parse_id(request), named)
    except HubError:
        await websocket.close(relay.POLICY_VIOLATION)
        return
    kept = [] if named is None else [(HELD_HEADER.lower().encode(), named.partition(":")[2].encode())]
    await relay.TUNNELS.run(
        relay.DEVICE,
        websocket,
        row.id,
        seconds=(row.expires_at - now).total_seconds(),
        audit=auditor(context, row),
        prefix=PREFIX,
        accept=partial(websocket.accept, headers=kept),
        closed=freed,
    )
