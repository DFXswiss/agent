"""The user's hosted orchestrators (ADR-320, ADR-432 section 7; 11-agent-access.md section 11a).

A hosted orchestrator is a task of the user in the user's private organization whose main session is one of the user's
orchestrators on a platform device (ADR-082 sections 6 and 9.6). It is the same session orchestrator as the one a user
makes by hand; what is new here:

- **Any number per user** (`hub.hosted_orchestrator_task`, one row per task, ADR-432 section 7; read together with the
  table of 0053 through `hosted_rows.ROWS`): `POST /v1/tasks` with `orchestrator: true` creates one more (`check_new`
  before the insert, `mark` in the same transaction); it replaces none of the others. The table of 0053
  (`hub.hosted_orchestrator`, one row per user) keeps naming the newest one for the hub code of the previous release
  during a rollout. Each gets a `number`, the smallest that no open one of the user holds, so the
  web names them "Orchestrator", "Orchestrator 2", ... (the title itself is sealed by the browser, the hub never reads
  it). Only in the user's private organization (private, founded by the user, the
  user its only active user member; else `409 orchestrator_unavailable` with reason `not_private`), never together with
  an analysis or as a captured task (`400 request_invalid` `/orchestrator`). Closing one is closing its task: its
  session ends, its agent is revoked (`session_ended`), the others stay as they are.
- **Its fixed profile**: the task's snapshot is the built-in `orchestrator` (`profiles.model`), set at the creation and
  never changed or cleared afterwards (`locked`: `403 forbidden` with reason `orchestrator`, also for the user's agent).
- **No extra gesture** (decision of the owner, ADR-320 section 2): the confirmation of a pairing of the session of one
  of these tasks needs the browser session of the user, not the pairing-tagged login (`skip_gesture`); the hub still
  checks everything else of ADR-082 (the person's browser session, the task owner, the private organization, the
  platform device, the device's signature over the keys, the user's signature over the handover).
- **Kept across a pause** (ADR-320 section 4): a suspend of its session does not revoke its orchestrator
  (`keeps_on_suspend`); the keys stay in the VM, which is stopped and kept, or move with the session sealed under the
  user's credential key. Stopped and failed still revoke.
- **`view`** (`GET /v1/me/orchestrator`): every hosted orchestrator of the user whose task is not closed, newest first
  (at most `LISTED`; a longer list adds `truncated: true`), each with its number, its task, its newest main session
  and that session's newest orchestrator agent, for the menu entry "Orchestrator"; `orchestrator` names the newest of
  them for clients before ADR-432 section 7.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import orchestrator, store
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]

LISTED = 100
"""The most hosted orchestrators `view` names (the newest ones whose task is not closed; more: `truncated`)."""

_PRIVATE = (
    "SELECT o.private AND o.created_by = %(user)s AND NOT EXISTS (SELECT 1 FROM hub.org_member m"
    " WHERE m.org_id = o.id AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id <> %(user)s)"
    " FROM hub.org o JOIN hub.wg w ON w.org_id = o.id WHERE w.id = %(wg)s"
)

_OPEN_NUMBERS = (
    "SELECT h.number FROM hub.hosted_orchestrator_task h JOIN hub.task t ON t.id = h.task_id"
    " WHERE h.user_id = %s AND t.state <> 'closed'"
)

_ROLLOUT = (
    "SELECT o.task_id, o.created_at FROM hub.hosted_orchestrator o WHERE o.user_id = %s"
    " AND NOT EXISTS (SELECT 1 FROM hub.hosted_orchestrator_task n WHERE n.task_id = o.task_id)"
)

_INSERT = "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, %s)"

_VIEW = (
    "SELECT t.id, t.org_id, t.wg_id, t.state, h.created_at, h.number, s.id, s.state, s.device_id,"
    " a.id, a.state, a.expires_at, a.last_used_at"
    f" FROM {ROWS} h JOIN hub.task t ON t.id = h.task_id"
    " LEFT JOIN LATERAL (SELECT id, state, device_id FROM hub.session WHERE task_id = t.id AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1) s ON true"
    " LEFT JOIN LATERAL (SELECT id, state, expires_at, last_used_at FROM hub.agent"
    " WHERE session_id = s.id AND user_id = h.user_id ORDER BY created_at DESC, id DESC LIMIT 1) a ON true"
    " WHERE h.user_id = %s AND t.state <> 'closed'"
    " ORDER BY h.created_at DESC, h.task_id DESC LIMIT %s"
)


def check_new(connection: Connection, user: UUID, wg_id: UUID) -> None:
    """A new hosted orchestrator of `user` in the workgroup `wg_id` (module docstring): `409 orchestrator_unavailable`
    (`not_private`) outside the user's private organization. The user's other hosted orchestrators do not matter; the
    creations of one user are serialised (the user's pairing lock) like the user's pairings."""
    store.lock_user(connection, user)
    # the workgroup exists: the caller checked `wg:write` on it
    private = cast(tuple[bool], connection.execute(_PRIVATE, {"user": user, "wg": wg_id}).fetchone())
    if not private[0]:
        raise HubError(orchestrator.UNAVAILABLE, detail={"reason": "not_private"})


def _free(connection: Connection, user: UUID) -> int:
    """The smallest number that no open hosted orchestrator of the user holds."""
    taken = {number for (number,) in connection.execute(_OPEN_NUMBERS, (user,)).fetchall()}
    return next(candidate for candidate in range(1, len(taken) + 2) if candidate not in taken)


def mark(connection: Connection, user: UUID, task_id: UUID, now: datetime) -> None:
    """Record `task_id` as one more hosted orchestrator of the user (after `check_new`, in the creating transaction,
    under the user's lock) with the smallest number that no open one of the user holds. A row the previous hub code
    wrote during the rollout is taken over first, with its own number; then the table of 0053 names the new one, the
    user's newest, for that code."""
    rollout = connection.execute(_ROLLOUT, (user,)).fetchone()
    if rollout is not None:
        connection.execute(_INSERT, (rollout[0], user, rollout[1], _free(connection, user)))
    connection.execute(_INSERT, (task_id, user, now, _free(connection, user)))
    connection.execute(
        "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET task_id = EXCLUDED.task_id, created_at = EXCLUDED.created_at",
        (user, task_id, now),
    )


def is_hosted_task(connection: Connection, task_id: UUID) -> bool:
    """Whether the task is a hosted orchestrator of its owner."""
    row = connection.execute(f"SELECT 1 FROM {ROWS} h WHERE h.task_id = %s", (task_id,)).fetchone()
    return row is not None


def is_hosted_session(connection: Connection, session_id: UUID) -> bool:
    """Whether the session is a main session of a hosted orchestrator's task."""
    row = connection.execute(
        f"SELECT 1 FROM hub.session s JOIN {ROWS} h ON h.task_id = s.task_id WHERE s.id = %s AND s.depth = 0",
        (session_id,),
    ).fetchone()
    return row is not None


def locked(connection: Connection, task_id: UUID) -> None:
    """`403 forbidden` (reason `orchestrator`): the profile of a hosted orchestrator's task never changes."""
    if is_hosted_task(connection, task_id):
        raise HubError("forbidden", detail={"reason": "orchestrator"})


def skip_gesture(connection: Connection, user: UUID, pairing_id: UUID) -> bool:
    """Whether the confirmation of `pairing_id` by the user's browser session needs no pairing-tagged login: an open
    pairing of a main session of one of the user's own hosted orchestrators (module docstring)."""
    row = connection.execute(
        "SELECT 1 FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
        f" JOIN {ROWS} h ON h.task_id = s.task_id"
        " WHERE a.id = %s AND h.user_id = %s AND s.owner_id = %s AND s.depth = 0",
        (pairing_id, user, user),
    ).fetchone()
    return row is not None


def keeps_on_suspend(connection: Connection, session_id: UUID) -> bool:
    """Whether a suspend of the session keeps its orchestrator (a hosted orchestrator's main session)."""
    return is_hosted_session(connection, session_id)


def _entry(row: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    (task_id, org_id, wg_id, task_state, created_at, number, session_id, session_state, device_id) = row[:9]
    agent_id, agent_state, expires_at, last_used_at = row[9:]
    return {
        "task_id": str(task_id),
        "number": number,
        "org_id": str(org_id),
        "wg_id": str(wg_id),
        "task_state": task_state,
        "created_at": format_time(created_at),
        "session": None
        if session_id is None
        else {
            "session_id": str(session_id),
            "state": session_state,
            "device_id": None if device_id is None else str(device_id),
        },
        "agent": None
        if agent_id is None
        else {
            "agent_id": str(agent_id),
            "state": store.public_state(agent_state, expires_at, now),
            "last_used_at": None if last_used_at is None else format_time(last_used_at),
        },
    }


def view(connection: Connection, user: UUID, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/orchestrator`: `orchestrators`, the user's hosted orchestrators whose task is not closed, newest
    first (at most `LISTED`, `truncated: true` when there are more), each with its number, its task, the task's newest
    main session and that session's newest orchestrator agent (`state` as the agent list shows it, `last_used_at`);
    `orchestrator` the first of them or null."""
    rows = connection.execute(_VIEW, (user, LISTED + 1)).fetchall()
    if any(row[5] is None for row in rows):
        # a row of the rollout (`hosted_rows`): the number it gets at the user's next creation
        rows = [row if row[5] is not None else (*row[:5], _free(connection, user), *row[6:]) for row in rows]
    found = [_entry(row, now) for row in rows[:LISTED]]
    cut = {"truncated": True} if len(rows) > LISTED else {}
    return {"orchestrator": found[0] if found else None, "orchestrators": found, **cut}
