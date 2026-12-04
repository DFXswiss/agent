"""The user's hosted orchestrator (ADR-320; 11-agent-access.md section 11a).

The hosted orchestrator is a task of the user in the user's private organization whose main session is the user's
main orchestrator on a platform device (ADR-082 sections 6 and 9.6). It is the same session orchestrator as the one a
user makes by hand; what is new here:

- **Exactly one per user** (`hub.hosted_orchestrator`, primary key `user_id`): `POST /v1/tasks` with `orchestrator:
  true` creates it (`check_new` before the insert, `mark` in the same transaction); a second one is `409 id_conflict`
  while the first task is not closed, a closed one is replaced. Only in the user's private organization (private,
  founded by the user, the user its only active user member; else `409 orchestrator_unavailable` with reason
  `not_private`), never together with an analysis or as a captured task (`400 request_invalid` `/orchestrator`).
- **Its fixed profile**: the task's snapshot is the built-in `orchestrator` (`profiles.model`), set at the creation and
  never changed or cleared afterwards (`locked`: `403 forbidden` with reason `orchestrator`, also for the user's agent;
  the snapshot comes only with this creation, never by a change of a task's profile, and the lock holds also after a
  newer hosted task replaced the user's row).
- **No extra gesture** (decision of the owner, ADR-320 section 2): the confirmation of a pairing of this task's session
  needs the browser session of the user, not the pairing-tagged login (`skip_gesture`); the hub still checks
  everything else of ADR-082 (the person's browser session, the task owner, the private organization, the platform
  device, the device's signature over the keys, the user's signature over the handover).
- **Kept across a pause** (ADR-320 section 4): a suspend of its session does not revoke its orchestrator
  (`keeps_on_suspend`); the keys stay in the VM, which is stopped and kept, or move with the session sealed under the
  user's credential key. Stopped and failed still revoke.
- **`view`** (`GET /v1/me/orchestrator`): the task, its newest main session and the orchestrator agent of that
  session, for the menu entry "Orchestrator".
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import orchestrator, store
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.profiles.model import ORCHESTRATOR

Connection = psycopg.Connection[Any]

_PRIVATE = (
    "SELECT o.private AND o.created_by = %(user)s AND NOT EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = o.id AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id <> %(user)s)"
    " FROM hub.org o JOIN hub.wg w ON w.org_id = o.id WHERE w.id = %(wg)s"
)


def check_new(connection: Connection, user: UUID, wg_id: UUID) -> None:
    """A new hosted orchestrator of `user` in the workgroup `wg_id` (module docstring): `409 orchestrator_unavailable`
    (`not_private`) outside the user's private organization, `409 id_conflict` while another one is not closed. Two
    creations of one user are serialised (the user's pairing lock), so exactly one wins."""
    store.lock_user(connection, user)
    # the workgroup exists: the caller checked `wg:write` on it
    private = cast(tuple[bool], connection.execute(_PRIVATE, {"user": user, "wg": wg_id}).fetchone())
    if not private[0]:
        raise HubError(orchestrator.UNAVAILABLE, detail={"reason": "not_private"})
    current = connection.execute(
        "SELECT t.state FROM hub.hosted_orchestrator h JOIN hub.task t ON t.id = h.task_id"
        " WHERE h.user_id = %s FOR UPDATE OF h",
        (user,),
    ).fetchone()
    if current is not None and current[0] != "closed":
        raise HubError("id_conflict")


def mark(connection: Connection, user: UUID, task_id: UUID, now: datetime) -> None:
    """Record `task_id` as the user's hosted orchestrator (after `check_new`, in the creating transaction)."""
    connection.execute(
        "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET task_id = EXCLUDED.task_id, created_at = EXCLUDED.created_at",
        (user, task_id, now),
    )


def is_hosted_task(connection: Connection, task_id: UUID) -> bool:
    """Whether the task is the hosted orchestrator of its owner."""
    row = connection.execute("SELECT 1 FROM hub.hosted_orchestrator WHERE task_id = %s", (task_id,)).fetchone()
    return row is not None


def is_hosted_session(connection: Connection, session_id: UUID) -> bool:
    """Whether the session is a main session of a hosted orchestrator's task."""
    row = connection.execute(
        "SELECT 1 FROM hub.session s JOIN hub.hosted_orchestrator h ON h.task_id = s.task_id"
        " WHERE s.id = %s AND s.depth = 0",
        (session_id,),
    ).fetchone()
    return row is not None


def locked(connection: Connection, task_id: UUID, name: str | None) -> None:
    """`403 forbidden` (reason `orchestrator`) for a change of the task's profile to `name`: the built-in
    `orchestrator` comes only with the creation of a hosted orchestrator (`tasks.service._profile_snapshot`), never
    by a change, and a task with that snapshot never changes it. So the snapshot means "created as a hosted
    orchestrator" and holds also after a newer hosted task replaced the user's row; the task's own snapshot decides,
    as for its agent's limit in `keys.resolve_agent`."""
    row = cast(
        tuple[str | None],
        connection.execute("SELECT agent_profile->>'name' FROM hub.task WHERE id = %s", (task_id,)).fetchone(),
    )
    if ORCHESTRATOR in (row[0], name):
        raise HubError("forbidden", detail={"reason": "orchestrator"})


def skip_gesture(connection: Connection, user: UUID, pairing_id: UUID) -> bool:
    """Whether the confirmation of `pairing_id` by the user's browser session needs no pairing-tagged login: an open
    pairing of a main session of the user's own hosted orchestrator (module docstring)."""
    row = connection.execute(
        "SELECT 1 FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
        " JOIN hub.hosted_orchestrator h ON h.task_id = s.task_id"
        " WHERE a.id = %s AND h.user_id = %s AND s.owner_id = %s AND s.depth = 0",
        (pairing_id, user, user),
    ).fetchone()
    return row is not None


def keeps_on_suspend(connection: Connection, session_id: UUID) -> bool:
    """Whether a suspend of the session keeps its orchestrator (a hosted orchestrator's main session)."""
    return is_hosted_session(connection, session_id)


def view(connection: Connection, user: UUID, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/orchestrator`: `{orchestrator: null}` without one, else the task, its newest main session and the
    newest orchestrator agent of that session (`state` as the agent list shows it)."""
    row = connection.execute(
        "SELECT t.id, t.org_id, t.wg_id, t.state, h.created_at FROM hub.hosted_orchestrator h"
        " JOIN hub.task t ON t.id = h.task_id WHERE h.user_id = %s",
        (user,),
    ).fetchone()
    if row is None:
        return {"orchestrator": None}
    task_id, org_id, wg_id, task_state, created_at = row
    session = connection.execute(
        "SELECT id, state, device_id FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    agent = None
    if session is not None:
        found = connection.execute(
            "SELECT id, state, expires_at FROM hub.agent WHERE session_id = %s AND user_id = %s"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (session[0], user),
        ).fetchone()
        if found is not None:
            agent = {"agent_id": str(found[0]), "state": store.public_state(found[1], found[2], now)}
    return {
        "orchestrator": {
            "task_id": str(task_id),
            "org_id": str(org_id),
            "wg_id": str(wg_id),
            "task_state": task_state,
            "created_at": format_time(created_at),
            "session": None
            if session is None
            else {
                "session_id": str(session[0]),
                "state": session[1],
                "device_id": None if session[2] is None else str(session[2]),
            },
            "agent": agent,
        }
    }
