"""Links between two tasks of one organization (ADR-455 section 4; 03-api.md section 4.6, `hub.task_link`).

A link is plaintext metadata - two task IDs, a kind code (`relates`, `blocks`, `duplicates`), the user who made it and
the time - so the hub keeps it and shows it on both tasks. `blocks` reads "is blocked by" from the other task and
`duplicates` "is duplicated by"; `relates` reads the same from both. Seen from a task a link is `out` (the task is
`from_task_id`) or `in` (it is `to_task_id`).

- `create` (`POST /v1/tasks/{task}/links`, rights `task:read` + `task:write`): both tasks lie in one organization and
  are readable by the caller (`404 not_found` otherwise, also for an unknown task), and the caller writes either of
  them (`403 forbidden` otherwise). `direction` `out` (default) stores the link from `task` to `to_task_id`, `in` from
  `to_task_id` to `task` ("task is blocked by X" written from the task's side). The same task twice is
  `400 request_invalid` (pointer `/to_task_id`), an unknown kind or direction as well (checked by the route). The
  client chooses `link_id`: a repetition with the same ID and fields answers the stored link and changes nothing,
  other fields under that ID are `409 id_conflict`, the same pair and kind under another ID `409 conflict` - either
  way round (the unique index `task_link_pair`: `relates` reads the same from both tasks, mutual `blocks` or
  `duplicates` contradict each other). A task holds at most `LIST_MAX` links: a new link to or from a task that has
  them is `413 quota_exceeded` with `detail.quota {scope: task, limit, used}`, counted under the locks of both tasks.
- `delete` (`DELETE /v1/tasks/{task}/links/{link}`, rights `task:read` + `task:write`): `task` must be one of the
  link's two tasks and readable by the caller (`404 not_found` otherwise, also for a link that is gone); the caller
  needs `task:write` on either of them (`403 forbidden` otherwise).
- `list_links` (`GET /v1/tasks/{task}/links?before&limit`, `task:read`): the links of the task in both directions,
  newest first, only those whose other task the caller reads. `limit` is 1 to `PAGE_MAX`; without it the answer holds
  every link, which the bound above keeps within `LIST_MAX` (ADR-086). `next_before` is the cursor of the next page,
  `total` the number of links over all pages (#2825): only those the caller reads, so it tells nothing of the others.

Each change writes one audit row on **each** of the two tasks (`task.link`/`task.unlink`, detail `{link_id, kind,
other_task_id, direction}` seen from that task), so both histories show it. A deleted task deletes its links
(`ON DELETE CASCADE`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.device.tasks import decode_cursor, encode_cursor
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.orgs import rights
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, lock_tasks

Connection = psycopg.Connection[Any]
KINDS = ("relates", "blocks", "duplicates")
LIST_MAX = 1000
"""The most links `GET /v1/tasks/{task}/links` answers (`contracts/api/task-links.response.json`)."""
PAGE_MAX = 200
"""The largest `limit` of a page of links (`q_limit_list` of `contracts/common.json`)."""
OUT, IN = "out", "in"
_COLUMNS = "id, org_id, from_task_id, to_task_id, kind, created_by, created_at"
_TASK_COLUMNS = "id, org_id, wg_id, owner_id, state, state_reason"


def link_json(row: tuple[Any, ...], seen_from: UUID) -> dict[str, Any]:
    """A `hub.task_link` row (`_COLUMNS`) in the API form, seen from the task `seen_from`."""
    link_id, _org, source, target, kind, created_by, created_at = row
    return {
        "link_id": str(link_id),
        "from_task_id": str(source),
        "to_task_id": str(target),
        "kind": kind,
        "created_by": str(created_by),
        "created_at": format_time(created_at),
        "direction": OUT if source == seen_from else IN,
    }


def _task_row(connection: Connection, task_id: UUID) -> TaskRow | None:
    row = connection.execute(f"SELECT {_TASK_COLUMNS} FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    return None if row is None else TaskRow(*row)


def readable_task(connection: Connection, user: UUID, task_id: UUID) -> TaskRow:
    """The task if the user reads it (`404 not_found` otherwise, also for an unknown task; the pins of ADR-715 too)."""
    task = _task_row(connection, task_id)
    if task is None or not rights.can(connection, user, rights.TASK_READ, wg_id=task.wg_id):
        raise HubError("not_found")
    return task


def _audit_both(
    connection: Connection,
    action: str,
    row: tuple[Any, ...],
    tasks: tuple[TaskRow, TaskRow],
    *,
    user: UUID,
    now: datetime,
) -> None:
    """One audit row on each task of the link (`tasks` = from, to), its direction seen from that task."""
    link_id, kind = str(row[0]), row[4]
    source, target = tasks
    for task, other, direction in ((source, target, OUT), (target, source, IN)):
        detail = {"link_id": link_id, "kind": kind, "other_task_id": str(other.id), "direction": direction}
        audit(connection, Actor("user", user), action, task, now, detail=detail, target=("task_link", row[0]))


def _stored(connection: Connection, link_id: UUID, lock: str = "") -> tuple[Any, ...] | None:
    found: tuple[Any, ...] | None = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.task_link WHERE id = %s{lock}", (link_id,)
    ).fetchone()
    return found


def create(
    context: HubContext,
    user: UUID,
    task_id: UUID,
    *,
    link_id: UUID,
    to_task_id: UUID,
    kind: str,
    direction: str = OUT,
) -> dict[str, Any]:
    """`POST /v1/tasks/{task}/links` (module docstring); `kind` is one of `KINDS` and `direction` `out` or `in` (the
    route checked both)."""
    if to_task_id == task_id:
        raise HubError("request_invalid", detail={"pointers": ["/to_task_id"]})
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        task = readable_task(connection, user, task_id)
        other = _task_row(connection, to_task_id)
        if (
            other is None
            or other.org_id != task.org_id
            or not rights.can(connection, user, rights.TASK_READ, wg_id=other.wg_id)
        ):
            raise HubError("not_found")
        if not any(rights.can(connection, user, rights.TASK_WRITE, wg_id=row.wg_id) for row in (task, other)):
            raise HubError("forbidden")
        source, target = (task, other) if direction == OUT else (other, task)
        # both task rows locked first: the stored link and the count of links are read after a concurrent create of
        # the same ID or another link of these tasks has committed
        # a task deleted after it was read is gone from the locked rows: `not_found`, never the insert's foreign key
        if len(_lock_tasks(connection, (task_id, to_task_id))) < 2:
            raise HubError("not_found")
        stored = _stored(connection, link_id)
        if stored is not None:
            if (stored[2], stored[3], stored[4]) != (source.id, target.id, kind):
                raise HubError("id_conflict")
            unchanged()
            return {"link": link_json(stored, task_id)}
        # a link that exists under another ID is a `conflict` also on a task with its links' bound reached: decided
        # before the bound (the rows are locked, so the answer stays true until the insert)
        if _pair_taken(connection, source.id, target.id, kind):
            raise HubError("conflict")
        _check_room(connection, (task_id, to_task_id))
        # nothing inserted: either `task_link_pair` (the pair and kind exist under another ID, either way round) or the
        # primary key - a concurrent create of this ID for another pair, whose tasks hold other locks, committed after
        # the read above. A stored row of the ID with other fields is `id_conflict`; otherwise the pair's `conflict`
        # (a create of this ID for the same pair holds the same locks, so it was answered above)
        inserted = connection.execute(
            f"INSERT INTO hub.task_link ({_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s)"
            f" ON CONFLICT DO NOTHING RETURNING {_COLUMNS}",
            (link_id, task.org_id, source.id, target.id, kind, user, now),
        ).fetchone()
        if inserted is None:
            concurrent = _stored(connection, link_id)
            if concurrent is not None and (concurrent[2], concurrent[3], concurrent[4]) != (source.id, target.id, kind):
                raise HubError("id_conflict")
            raise HubError("conflict")
        _audit_both(connection, "task.link", inserted, (source, target), user=user, now=now)
        return {"link": link_json(inserted, task_id)}


def _lock_tasks(connection: Connection, tasks: tuple[UUID, UUID]) -> set[UUID]:
    """Locks both task rows until the commit, in the order of their IDs: concurrent links of the same task are decided
    one after the other (the stored link and the bound of `_check_room` read after the one before committed). Returns
    the IDs of the rows locked: a task deleted meanwhile is absent. `taskstate.lock_tasks`: the global audit lock first,
    as every writer of a task takes it (its audit rows on both tasks follow), then the rows `FOR NO KEY UPDATE` - the
    insert of a link holds both rows `FOR KEY SHARE` by its foreign keys, which never waits for a writer's lock."""
    return set(lock_tasks(connection, sorted(tasks)))


def _pair_taken(connection: Connection, source: UUID, target: UUID, kind: str) -> bool:
    """Whether a link of `kind` between the two tasks exists, either way round (the rule of `task_link_pair`)."""
    found = connection.execute(
        "SELECT 1 FROM hub.task_link WHERE LEAST(from_task_id, to_task_id) = LEAST(%s::uuid, %s::uuid)"
        " AND GREATEST(from_task_id, to_task_id) = GREATEST(%s::uuid, %s::uuid) AND kind = %s",
        (source, target, source, target, kind),
    ).fetchone()
    return found is not None


def _check_room(connection: Connection, tasks: tuple[UUID, UUID]) -> None:
    """Each task holds fewer than `LIST_MAX` links (`413 quota_exceeded` otherwise), so the list never cuts; the task
    rows are locked (`_lock_tasks`)."""
    for task in tasks:
        used = cast(
            tuple[int],
            connection.execute(
                "SELECT count(*) FROM hub.task_link WHERE from_task_id = %s OR to_task_id = %s", (task, task)
            ).fetchone(),
        )[0]
        if used >= LIST_MAX:
            raise HubError("quota_exceeded", detail={"quota": {"scope": "task", "limit": LIST_MAX, "used": used}})


def delete(context: HubContext, user: UUID, task_id: UUID, link_id: UUID) -> dict[str, Any]:
    """`DELETE /v1/tasks/{task}/links/{link}` (module docstring)."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        # the delete itself locks the row until the commit (the writer holds no UPDATE, so no `FOR UPDATE`): a
        # concurrent delete of the same link waits and then finds it gone; a refusal below rolls the delete back
        stored: tuple[Any, ...] | None = connection.execute(
            f"DELETE FROM hub.task_link WHERE id = %s RETURNING {_COLUMNS}", (link_id,)
        ).fetchone()
        if stored is None or task_id not in (stored[2], stored[3]):
            raise HubError("not_found")
        readable_task(connection, user, task_id)
        tasks = cast(tuple[TaskRow, TaskRow], tuple(_task_row(connection, stored[index]) for index in (2, 3)))
        if not any(rights.can(connection, user, rights.TASK_WRITE, wg_id=task.wg_id) for task in tasks):
            raise HubError("forbidden")
        _audit_both(connection, "task.unlink", stored, tasks, user=user, now=now)
    return {"link_id": str(link_id)}


def list_links(
    connection: Connection, user: UUID, task_id: UUID, *, before: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/links` (module docstring): at most `limit` links (default `LIST_MAX`, every link a task
    may hold), older than the cursor `before`. The links of each workgroup of the other tasks are counted with the
    workgroups whose right is checked, so `total` counts exactly the links the pages list."""
    readable_task(connection, user, task_id)
    size = LIST_MAX if limit is None else limit
    others = connection.execute(
        "SELECT t.wg_id, count(*) FROM hub.task_link l JOIN hub.task t"
        " ON t.id = CASE WHEN l.from_task_id = %s THEN l.to_task_id ELSE l.from_task_id END"
        " WHERE l.from_task_id = %s OR l.to_task_id = %s GROUP BY t.wg_id",
        (task_id, task_id, task_id),
    ).fetchall()
    readable = {wg: count for wg, count in others if rights.can(connection, user, rights.TASK_READ, wg_id=wg)}
    values: dict[str, Any] = {"task": task_id, "readable": list(readable), "limit": size + 1}
    page = ""
    if before is not None:
        values["at"], values["last"] = decode_cursor(before)
        page = " AND (l.created_at, l.id) < (%(at)s, %(last)s)"
    rows = connection.execute(
        f"SELECT {', '.join(f'l.{name}' for name in _COLUMNS.split(', '))} FROM hub.task_link l JOIN hub.task t"
        " ON t.id = CASE WHEN l.from_task_id = %(task)s THEN l.to_task_id ELSE l.from_task_id END"
        f" WHERE (l.from_task_id = %(task)s OR l.to_task_id = %(task)s) AND t.wg_id = ANY(%(readable)s){page}"
        " ORDER BY l.created_at DESC, l.id DESC LIMIT %(limit)s",
        values,
    ).fetchall()
    shown = rows[:size]
    return {
        "links": [link_json(row, task_id) for row in shown],
        "next_before": encode_cursor(shown[-1][6], shown[-1][0]) if len(rows) > size else None,
        "total": sum(readable.values()),
    }
