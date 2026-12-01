"""Local sessions on their starter's own Mac (KONZEPT E-47, ADR-308 section 6; 03-api.md sections 4.6.1, 4.6.5).

- `require_own_device(connection, user, wg_id, device_id)`: a local session runs only on a device the placement check
  of `POST /v1/tasks` accepts (`agent_hub.placement.service.check`) that is an org device the caller enrolled (the
  creator of its enrollment invitation, ADR-074) - else the same `403 placement_forbidden`.
- `live_local(connection, task_id)`: the task's newest main session when it is local and has not ended (a prompt to it
  is refused, `409 session_local`).
- `add_input(context, user, session_id, event)` (`POST /v1/sessions/{session}/input`, `task:write`): stores the
  `session.input` event (the session's workgroup, task and session in the header) when the session is local, on a
  device and not ended (`409 session_ended`) and the author is its `triggered_by` or that person's own-identity agent
  (`403 input_forbidden`; an agent is never more and never less than its user, 11-agent-access.md section 6); the
  device pulls it after the usual `events` hint. A replay answers the stored `scope_seq`.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.store import acting_user
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.events.store import append_events
from agent_hub.http.context import HubContext
from agent_hub.orgs import rights
from agent_hub.placement import service as placement
from agent_hub.sessions.derive import FINAL

Connection = psycopg.Connection[Any]
INPUT_KIND = "session.input"


def require_own_device(connection: Connection, user: UUID, wg_id: UUID, device_id: UUID) -> None:
    """The placement check of every `POST /v1/tasks` (`agent_hub.placement.service.check`: a candidate of the
    workgroup), and on top of it: an org device the caller enrolled - else the same `403 placement_forbidden`."""
    placement.check(connection, wg_id, device_id, None, "/placement")
    found = connection.execute(
        "SELECT 1 FROM hub.device d JOIN hub.device_enrollment e ON e.device_id = d.id"
        " JOIN hub.invite i ON i.id = e.invite_id WHERE d.id = %s AND d.kind = 'org' AND i.created_by = %s",
        (device_id, user),
    ).fetchone()
    if found is None:
        raise HubError("placement_forbidden", detail={"pointers": ["/placement/device_id"]})


def live_local(connection: Connection, task_id: UUID) -> bool:
    row = connection.execute(
        "SELECT local_session, state FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return row is not None and bool(row[0]) and row[1] not in FINAL


def _check_header(event: object, session: tuple[Any, ...]) -> None:
    header = event.get("header") if isinstance(event, dict) else None
    if not isinstance(header, dict):
        raise HubError("request_invalid", detail={"pointers": ["/event/header"]})
    task_id, wg_id, session_id = session[1], session[2], session[0]
    expected = {"kind": INPUT_KIND, "scope": "wg", "scope_id": str(wg_id), "task": str(task_id)}
    expected["session"] = str(session_id)
    for name, value in expected.items():
        if header.get(name) != value:
            raise HubError("request_invalid", detail={"pointers": [f"/event/header/{name}"]})


def add_input(context: HubContext, user: UUID, session_id: UUID, event: dict[str, Any], *, author: str) -> Any:
    """`POST /v1/sessions/{session}/input` (module docstring); returns the stored events for the announcement."""
    with context.pool.connection() as connection, connection.transaction():
        found = connection.execute(
            "SELECT id, task_id, wg_id, device_id, state, local_session, triggered_by FROM hub.session WHERE id = %s",
            (session_id,),
        ).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_WRITE, wg_id=found[2], write=True)
        _check_header(event, found)
        if not found[5]:
            raise HubError("input_forbidden")
        if found[3] is None or found[4] in FINAL:
            raise HubError("session_ended")
        if found[6] != user or acting_user(connection, UUID(author)) != user:
            raise HubError("input_forbidden")
        stored = append_events(
            connection, [event], author, now=context.clock(), root_key=context.config.platform_root_key
        )
        if stored[0].replayed:
            unchanged()
        return cast(list[Any], stored)
