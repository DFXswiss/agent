"""The sessions of one task page by page (03-api.md section 4.6): `GET /v1/tasks/{task}/sessions` (`task:read`).

`GET /v1/tasks/{task}` answers the first `agent_hub.tasks.read.SESSIONS_MAX` sessions of a task in the order of its tree
and does not say that there are more. `list_sessions` answers every session of the task, newest first (`created_at DESC,
id DESC`, the list rule of CONTRIBUTING.md), a page at a time:

- `sessions`: per session its row (`session_row`, the same as in the task's answer, with `parent_session_id`, `depth`
  and `agent_path`, so a client names it - `#42.1.2` - without the rows of the other pages), its usage counter (null
  before its first report) and `children`, the number of sessions it started itself, counted up to `CHILDREN_MAX` (that
  figure means "that many or more"; the list of these sessions, with `parent`, goes on beyond it);
- `next_before`: the cursor of the next, older page, null on the last one;
- `total`: how many sessions the whole list holds, the same on every page, counted up to `TOTAL_MAX` (a figure of
  `TOTAL_MAX` means "that many or more").

With `parent` the list holds only the sessions that session started itself; a session of another task or an unknown one
started none in this task, so the list is empty.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.device.tasks import decode_cursor, encode_cursor
from agent_hub.sessions import rows

Connection = psycopg.Connection[Any]
LIST_DEFAULT = 50
LIST_MAX = 200
"""The most sessions one page lists (`contracts/api/task-sessions.response.json`)."""
TOTAL_MAX = 10001
"""The highest figure of `total`: a count ends there, so its cost has an end as well."""
CHILDREN_MAX = 101
"""The highest figure of `children`: the count of each listed session ends there, so a page reads at most `LIST_MAX`
times that many entries of the index, however many sessions a session started."""


def _total(connection: Connection, task: UUID, parent: UUID | None) -> int:
    """The sessions of the whole list, counted up to `TOTAL_MAX`."""
    where, values = "task_id = %s", [task]
    if parent is not None:
        where, values = f"{where} AND parent_session_id = %s", [task, parent]
    row = connection.execute(
        f"SELECT count(*) FROM (SELECT 1 FROM hub.session WHERE {where} LIMIT {TOTAL_MAX}) counted", values
    ).fetchone()
    return int(cast(tuple[int], row)[0])


def _children(connection: Connection, sessions: list[UUID]) -> dict[UUID, int]:
    """How many sessions each of `sessions` started itself, counted up to `CHILDREN_MAX` session by session by the index
    `session_parent`."""
    if not sessions:
        return {}
    found = connection.execute(
        "SELECT p.id, c.children FROM unnest(%s::uuid[]) p(id) CROSS JOIN LATERAL (SELECT count(*) AS children FROM"
        f" (SELECT 1 FROM hub.session s WHERE s.parent_session_id = p.id LIMIT {CHILDREN_MAX}) counted) c",
        (sessions,),
    ).fetchall()
    return {row[0]: int(row[1]) for row in found}


def list_sessions(
    connection: Connection, task: UUID, *, parent: UUID | None, before: str | None, limit: int
) -> dict[str, Any]:
    """One page of the sessions of a task (module docstring); the caller checked `task:read`."""
    place = None if before is None else decode_cursor(before)
    page, last = rows.task_session_page(connection, task, parent=parent, before=place, limit=limit)
    ids = [UUID(session["session_id"]) for session in page]
    usage = rows.usage_jsons(connection, ids) if ids else {}
    children = _children(connection, ids)
    return {
        "sessions": [
            {"session": session, "usage": usage.get(session_id), "children": children[session_id]}
            for session_id, session in zip(ids, page, strict=True)
        ],
        "next_before": None if last is None else encode_cursor(*last),
        "total": _total(connection, task, parent),
    }
