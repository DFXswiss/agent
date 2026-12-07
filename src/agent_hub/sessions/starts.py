"""Who started whom (ADR-715; 03-api.md section 4.6): the start tree of the sessions of an organization in one read,
and the tasks a person pinned to its top.

- `starts` (`GET /v1/orgs/{org}/session-starts`, `org:member`): the tasks of the workgroups the caller reads (the rule
  of the situation view, `agent_hub.attention.read.readable_workgroups`) that have a session - the open ones, those
  closed within `CLOSED_WINDOW` and every task the caller pinned - pinned first (the newest pin first), then the
  newest activity first (`last_activity_at DESC, id DESC`, the list rule of CONTRIBUTING.md), at most `TASKS_MAX`;
  `more` counts the tasks the limit left out. With `task` only that task, whatever its state and age (the view of one
  task; `404 not_found` for a task the caller cannot read, an unknown one and one of another organization alike).
  Every task comes with its row (`task_row`), the caller's pin (`pinned_at`, null without one) and its `creator`;
  `sessions` lists the sessions of the listed tasks oldest first (`created_at, id`) with what the tree needs and
  nothing else: ID, task, parent, model and start time (`start_session`), at most `SESSIONS_MAX` (`sessions_cut`
  says that the limit cut the list). `generated_at` is the time of the data.
- The creator of a task is the author of its first `task.meta` a user or an agent wrote (by the hub's receipt order,
  `scope_seq`): a person (`kind` `user`) or an agent account of a person (`kind` `agent`, a row of `hub.agent`).
  For an agent that is a main orchestrator bound to a session (`hub.agent.session_id`, ADR-082 section 9.6) the
  creator names that session (`start_session`) - only when the caller reads its workgroup, else `session` is null:
  a session the caller cannot read is never named, neither its ID nor its model. A task without such an event has no
  creator (null).
- `pin` / `unpin` (`PUT` / `DELETE /v1/tasks/{task}/pin`, `task:read`): the caller's own pin of a task it reads
  (`404 not_found` otherwise), stored centrally (`hub.task_pin`, rule E-50: the same order in every browser and in the
  agent tool). A repeated pin keeps its time and a repeated unpin changes nothing (`unchanged`); each change writes one
  audit row on the task (`task.pin` / `task.unpin`, no detail). A deleted task deletes its pins.

Rows hold metadata only; the titles stay in the tasks' sealed `task.meta` events.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.read import readable_workgroups
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]
TASKS_MAX = 200
"""The most tasks one answer lists (`contracts/api/session-starts.response.json`)."""
SESSIONS_MAX = 5000
"""The most sessions one answer lists (`contracts/api/session-starts.response.json`)."""
CLOSED_WINDOW = timedelta(hours=24)
"""How long a closed task stays in the overview after it was closed."""
USER, AGENT = "user", "agent"
_SESSION_COLUMNS = "s.id, s.task_id, s.parent_session_id, s.model_id, s.created_at"
_CREATOR = (
    "(SELECT e.author_id FROM hub.event e WHERE e.task_id = t.id AND e.kind = 'task.meta' AND e.author_kind = 'user'"
    " ORDER BY e.scope_seq LIMIT 1)"
)
"""The author of a task's first `task.meta` written by a user or an agent (the hub's receipt order)."""
_LISTED = (
    "t.org_id = %(org)s AND t.wg_id = ANY(%(wgs)s) AND EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id)"
    " AND {scope}"
)
_OVERVIEW = "(p.task_id IS NOT NULL OR t.state <> 'closed' OR t.closed_at >= %(since)s)"
_ONE = "t.id = %(task)s"
_PIN = "LEFT JOIN hub.task_pin p ON p.task_id = t.id AND p.user_id = %(user)s"
_TASK_COLUMNS = "id, org_id, wg_id, owner_id, state, state_reason"


def start_session(row: tuple[Any, ...]) -> dict[str, Any]:
    """A session row (`_SESSION_COLUMNS`) in the API form (`start_session`)."""
    session_id, task_id, parent, model, created = row
    return {
        "session_id": str(session_id),
        "task_id": str(task_id),
        "parent_session_id": None if parent is None else str(parent),
        "model_id": model,
        "created_at": format_time(created),
    }


def _creators(connection: Connection, user: UUID, authors: set[UUID]) -> dict[UUID, dict[str, Any]]:
    """The creator object of every author: a person, or an agent with the session it is bound to when the caller reads
    that session's workgroup (module docstring)."""
    agents = dict(
        connection.execute("SELECT id, session_id FROM hub.agent WHERE id = ANY(%s)", (list(authors),)).fetchall()
    )
    bound = [session for session in agents.values() if session is not None]
    sessions = connection.execute(
        f"SELECT s.wg_id, {_SESSION_COLUMNS} FROM hub.session s WHERE s.id = ANY(%s)", (bound,)
    ).fetchall()
    readable = {
        row[1]: start_session(row[1:])
        for row in sessions
        if rights.can(connection, user, rights.TASK_READ, wg_id=row[0])
    }
    found: dict[UUID, dict[str, Any]] = {}
    for author in authors:
        if author not in agents:
            found[author] = {"kind": USER, "id": str(author), "session": None}
        else:
            found[author] = {"kind": AGENT, "id": str(author), "session": readable.get(agents[author])}
    return found


def starts(connection: Connection, org: UUID, user: UUID, *, task: UUID | None, now: datetime) -> dict[str, Any]:
    """The start tree of the org (module docstring); the caller checked `org:member`."""
    values: dict[str, Any] = {
        "org": org,
        "user": user,
        "wgs": readable_workgroups(connection, org, user),
        "since": now - CLOSED_WINDOW,
        "task": task,
    }
    where = _LISTED.format(scope=_OVERVIEW if task is None else _ONE)
    found = connection.execute(
        f"SELECT p.pinned_at, {_CREATOR}, {rows.TASK_COLUMNS} FROM hub.task t {_PIN} WHERE {where}"
        " ORDER BY p.pinned_at DESC NULLS LAST, t.last_activity_at DESC, t.id DESC LIMIT %(limit)s",
        {**values, "limit": TASKS_MAX},
    ).fetchall()
    if task is not None and not found:
        raise HubError("not_found")
    total = cast(
        tuple[int], connection.execute(f"SELECT count(*) FROM hub.task t {_PIN} WHERE {where}", values).fetchone()
    )[0]
    creators = _creators(connection, user, {row[1] for row in found if row[1] is not None})
    listed = [row[2] for row in found]
    sessions = connection.execute(
        f"SELECT {_SESSION_COLUMNS} FROM hub.session s WHERE s.task_id = ANY(%s) ORDER BY s.created_at, s.id LIMIT %s",
        (listed, SESSIONS_MAX + 1),
    ).fetchall()
    return {
        "generated_at": format_time(now),
        "tasks": [
            {
                "task": rows.task_row_json(row[2:]),
                "pinned_at": None if row[0] is None else format_time(row[0]),
                "creator": None if row[1] is None else creators[row[1]],
            }
            for row in found
        ],
        "more": total - len(found),
        "sessions": [start_session(row) for row in sessions[:SESSIONS_MAX]],
        "sessions_cut": len(sessions) > SESSIONS_MAX,
    }


def _readable(connection: Connection, user: UUID, task_id: UUID) -> TaskRow:
    """The task if the user reads it (`404 not_found` otherwise, also for an unknown task)."""
    row = connection.execute(f"SELECT {_TASK_COLUMNS} FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    task = None if row is None else TaskRow(*row)
    if task is None or not rights.can(connection, user, rights.TASK_READ, wg_id=task.wg_id):
        raise HubError("not_found")
    return task


def pin(context: HubContext, user: UUID, task_id: UUID) -> dict[str, Any]:
    """`PUT /v1/tasks/{task}/pin` (module docstring)."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        task = _readable(connection, user, task_id)
        # one statement for a new pin and a repeated one (also a concurrent repeat): the stored time is kept, and
        # `xmax = 0` tells a row this statement inserted from one it found
        pinned_at, inserted = cast(
            tuple[datetime, bool],
            connection.execute(
                "INSERT INTO hub.task_pin AS p (user_id, task_id, org_id, pinned_at) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (user_id, task_id) DO UPDATE SET pinned_at = p.pinned_at"
                " RETURNING p.pinned_at, p.xmax = 0",
                (user, task_id, task.org_id, now),
            ).fetchone(),
        )
        if inserted:
            audit(connection, Actor("user", user), "task.pin", task, now, detail={})
        else:
            unchanged()
    return {"task_id": str(task_id), "pinned_at": format_time(pinned_at)}


def unpin(context: HubContext, user: UUID, task_id: UUID) -> dict[str, Any]:
    """`DELETE /v1/tasks/{task}/pin` (module docstring)."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        task = _readable(connection, user, task_id)
        deleted = connection.execute(
            "DELETE FROM hub.task_pin WHERE user_id = %s AND task_id = %s RETURNING task_id", (user, task_id)
        ).fetchone()
        if deleted is None:
            unchanged()
        else:
            audit(connection, Actor("user", user), "task.unpin", task, now, detail={})
    return {"task_id": str(task_id), "pinned_at": None}
