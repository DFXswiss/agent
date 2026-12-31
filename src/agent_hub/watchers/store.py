"""Who watches a task (ADR-906 section 9; `hub.task_watcher`, migration `20261211180947_work_watchers`).

A watch is plaintext metadata: the task, its organization, the person, since when and why (`source`). A person
watches by choice (`manual`, also when another person added them), and the creator, each assignee and each mentioned
person watch from that moment (`creator`, `assignee`, `mention`; `rule` is a rule's action, ADR-906 section 8). The
hub does not delete (E-66): ending a watch sets `ended_at` and `ended_by`, the row stays, and watching again adds a
row.

- **Only a person who reads the task watches it** (invariant 2): `add` opens a watch only for an active member with
  access to the task's workgroup, and the list, the count and the notifications leave out a watcher who no longer
  reads it - the row stays open and counts again when the person reads the task again.
- **A person's own choice holds:** an automatic source never adds a person again who ended their own watching of the
  task; watching again by choice lifts that.
- **The bound:** a task has at most `OPEN_MAX` open watches. A watch by choice beyond it is `413 quota_exceeded`
  with `detail.quota {scope: task, limit, used}`; an automatic one is left out, so the act that caused it never fails.
  The callers hold the task's row lock, so the bound is decided one after the other.

Every opened and ended watch is an audit row of the task (`task.watch {user_id, source}`, `task.unwatch {user_id}`)
with the actor of the act that caused it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.device.tasks import encode_cursor
from agent_hub.errors import HubError
from agent_hub.notifications.rules import new_id
from agent_hub.notifications.work import readers
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]
MANUAL, CREATOR, ASSIGNEE, MENTION, RULE = "manual", "creator", "assignee", "mention", "rule"
SOURCES = (MANUAL, CREATOR, ASSIGNEE, MENTION, RULE)
OPEN_MAX = 200
"""The most open watches of one task."""
LIST_DEFAULT, LIST_MAX = 50, 200


def reads(workgroup: str) -> str:
    """SQL: the watcher `w` reads the workgroup `workgroup`, an SQL expression (the rule of
    `agent_hub.notifications.work.readers`); the list here and the query function `watchedBy` ask the same."""
    return (
        "EXISTS (SELECT 1 FROM hub.wg_access a JOIN hub.wg g ON g.id = a.wg_id JOIN hub.org_member m"
        " ON m.org_id = g.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
        f" WHERE a.wg_id = {workgroup} AND a.user_id = w.user_id AND a.revoked_seq IS NULL)"
    )


_READS = reads("%(wg)s")


def _open(connection: Connection, task_id: UUID) -> int:
    found = connection.execute(
        "SELECT count(*) FROM hub.task_watcher WHERE task_id = %s AND ended_at IS NULL", (task_id,)
    ).fetchone()
    return cast(tuple[int], found)[0]


def _left(connection: Connection, task_id: UUID, user: UUID) -> bool:
    """The person ended their own watching of the task and has not watched it by choice since."""
    found = connection.execute(
        "SELECT ended_by = user_id FROM hub.task_watcher WHERE task_id = %s AND user_id = %s"
        " ORDER BY since DESC, id DESC LIMIT 1",
        (task_id, user),
    ).fetchone()
    return found is not None and bool(found[0])


def add(connection: Connection, task: TaskRow, user: UUID, source: str, *, actor: Actor, now: datetime) -> bool:
    """Open a watch of `user` on the locked `task` (module docstring); whether a row was written. Nothing is written
    for a person who watches already, who does not read the task, who ended their own watching (automatic sources
    only) or beyond the bound (automatic sources; by choice `413 quota_exceeded`)."""
    watches = connection.execute(
        "SELECT 1 FROM hub.task_watcher WHERE task_id = %s AND user_id = %s AND ended_at IS NULL", (task.id, user)
    ).fetchone()
    if watches is not None or user not in readers(connection, task.wg_id, [user]):
        return False
    if source != MANUAL and _left(connection, task.id, user):
        return False
    used = _open(connection, task.id)
    if used >= OPEN_MAX:
        if source != MANUAL:
            return False
        raise HubError("quota_exceeded", detail={"quota": {"scope": "task", "limit": OPEN_MAX, "used": used}})
    connection.execute(
        "INSERT INTO hub.task_watcher (id, task_id, org_id, user_id, since, source) VALUES (%s, %s, %s, %s, %s, %s)",
        (new_id(now), task.id, task.org_id, user, now, source),
    )
    audit(connection, actor, "task.watch", task, now, detail={"user_id": str(user), "source": source})
    return True


def watches(connection: Connection, task_id: UUID, user: UUID) -> bool:
    """Whether `user` has an open watch of the task, read without a lock (the routes answer a repeat with it before they
    lock the task; `add` and `end` decide again under the lock)."""
    found = connection.execute(
        "SELECT 1 FROM hub.task_watcher WHERE task_id = %s AND user_id = %s AND ended_at IS NULL", (task_id, user)
    ).fetchone()
    return found is not None


def end(connection: Connection, task: TaskRow, user: UUID, *, actor: Actor, now: datetime) -> bool:
    """End the open watch of `user` on the task (the row stays, E-66); whether there was one."""
    ended = connection.execute(
        "UPDATE hub.task_watcher SET ended_at = %s, ended_by = %s WHERE task_id = %s AND user_id = %s"
        " AND ended_at IS NULL RETURNING id",
        (now, actor.id, task.id, user),
    ).fetchone()
    if ended is None:
        return False
    audit(connection, actor, "task.unwatch", task, now, detail={"user_id": str(user)})
    return True


def watching(connection: Connection, task_id: UUID) -> list[UUID]:
    """The people with an open watch of the task (at most `OPEN_MAX`); who of them reads the task is decided where
    they are notified or listed."""
    rows = connection.execute(
        "SELECT user_id FROM hub.task_watcher WHERE task_id = %s AND ended_at IS NULL ORDER BY user_id", (task_id,)
    ).fetchall()
    return [row[0] for row in rows]


def watched(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, bool]:
    """`watching` of the per-reader object (`agent_hub.tasks.reader`): whether the caller watches each task."""
    rows = connection.execute(
        "SELECT task_id FROM hub.task_watcher WHERE user_id = %s AND task_id = ANY(%s) AND ended_at IS NULL",
        (user, list(tasks)),
    ).fetchall()
    found = {row[0] for row in rows}
    return {task: task in found for task in tasks}


def list_watchers(
    connection: Connection,
    task: TaskRow,
    *,
    after: tuple[datetime, UUID] | None,
    limit: int,
    oldest: bool = False,
    mark: str = "",
) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/watchers`: the open watchers who read the task, newest first (`since`, then the row's
    ID, both descending) or with `oldest` the other way round (`task_watcher_list`, read forwards or backwards), at most
    `limit` after the row `after`, with the cursor of the next page - its ID behind the `mark` of the order
    (`agent_hub.events.views.View.mark`) - and `total`, the hub's count of the whole list."""
    values: dict[str, Any] = {"task": task.id, "wg": task.wg_id, "limit": limit + 1}
    side, way = (">", "ASC") if oldest else ("<", "DESC")
    page = ""
    if after is not None:
        values["at"], values["last"] = after
        page = f" AND (w.since, w.id) {side} (%(at)s, %(last)s)"
    listed = f"FROM hub.task_watcher w WHERE w.task_id = %(task)s AND w.ended_at IS NULL AND {_READS}"
    total = cast(tuple[int], connection.execute(f"SELECT count(*) {listed}", values).fetchone())[0]
    rows = connection.execute(
        f"SELECT w.id, w.user_id, w.since, w.source {listed}{page}"
        f" ORDER BY w.since {way}, w.id {way} LIMIT %(limit)s",
        values,
    ).fetchall()
    shown = rows[:limit]
    return {
        "watchers": [{"user_id": str(row[1]), "since": format_time(row[2]), "source": row[3]} for row in shown],
        "next_before": encode_cursor(shown[-1][2], f"{mark}{shown[-1][0]}") if len(rows) > limit else None,
        "total": total,
    }
