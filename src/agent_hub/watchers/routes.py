"""Routes of the watchers area (03-api.md section 4.6; ADR-906 section 9, work package WM-16a). Every route belongs to
the feature `work_management`: while it is off the route does not exist (`404 not_found`, ADR-906 section 11).

| Route | Right | |
|---|---|---|
| `PUT /v1/tasks/{task}/watch` | `task:read` | the caller watches the task → `{task_id, watching: true}` |
| `DELETE /v1/tasks/{task}/watch` | `task:read` | the caller's watch ends, the row stays → `{task_id, watching:
  false}` |
| `GET /v1/tasks/{task}/watchers?before&limit&sort` | `task:read` | → `{watchers, next_before, total}`, a watcher is
  `{user_id, since, source}` |
| `POST /v1/tasks/{task}/watchers` | `task:write` | `{user_id}`: another person watches the task → `{task_id, user_id,
  watching: true}` |
| `POST /v1/tasks/{task}/mentions` | `task:write` | `{event_id, user_ids}` (1 to 20) → `{mentioned, skipped}` |

A task the caller cannot read is `404 not_found` like an unknown one, on every route (invariant 2); a caller who
reads the task and may not write it is `403 forbidden` on the two `task:write` routes. Watching is for the people of
the workgroup: the caller of `PUT` and `DELETE …/watch` and the person of `POST …/watchers` is an active member with
access to the task's workgroup - a support person, who reads a released workgroup without being a member, is
`403 forbidden`, and a `user_id` that is no such member is `400 request_invalid` at `/user_id`. Repeating a watch or
an unwatch changes nothing; such a repeat is read and answered before the global audit lock and the task's row, which
only a change takes and under which the store decides again (ADR-1191: a repeat holds no lock a writer waits for). The
201st open watch of a task is `413 quota_exceeded` (`agent_hub.watchers.store`).

The list is newest first, with `sort=oldest` the other way round (`agent_hub.events.views`), with the cursor of the
other lists (`next_before`), which belongs to its order, `limit` 1 to 200 (default 50), and names only watchers who
read the task; `total` is the hub's count of them. The read log `read.task.watchers` is written by the pipeline.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from pydantic import Field

from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Empty, Strict, Uuid7
from agent_hub.errors import HubError
from agent_hub.events import views
from agent_hub.events.routes import parse_count
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications.work import readers
from agent_hub.orgs import rights
from agent_hub.sessions.taskstate import Actor, TaskRow, lock_task
from agent_hub.tasks.links import readable_task
from agent_hub.tasks.service import writable
from agent_hub.watchers import mentions, store
from agent_hub.workgroups.routes import path_id

router = HubRouter()


class WatcherRequest(Strict):
    """Body of `POST /v1/tasks/{task}/watchers`."""

    user_id: Uuid7


class MentionRequest(Strict):
    """Body of `POST /v1/tasks/{task}/mentions`."""

    event_id: Uuid7
    user_ids: list[Uuid7] = Field(min_length=1, max_length=mentions.USERS_MAX)


def _own(context: HubContext, user: UUID, task_id: UUID, *, watch: bool) -> dict[str, Any]:
    """`PUT` / `DELETE /v1/tasks/{task}/watch` in one transaction."""
    now, actor = context.clock(), Actor("user", user)
    with context.pool.connection() as connection, connection.transaction():
        read = readable_task(connection, user, task_id)
        if rights.wg_access(connection, read.wg_id, user) is None:
            raise HubError("forbidden")  # a support person reads the task and is no member of its workgroup
        if store.watches(connection, task_id, user) == watch:
            # a repeat changes nothing: answered without the global audit lock and the task's row (module docstring)
            unchanged()
            return {"task_id": str(task_id), "watching": watch}
        task = cast(TaskRow, lock_task(connection, task_id))
        done = (
            store.add(connection, task, user, store.MANUAL, actor=actor, now=now)
            if watch
            else store.end(connection, task, user, actor=actor, now=now)
        )
        if not done:
            unchanged()
    return {"task_id": str(task_id), "watching": watch}


def _other(context: HubContext, user: UUID, task_id: UUID, person: UUID) -> dict[str, Any]:
    """`POST /v1/tasks/{task}/watchers` in one transaction."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        read = readable_task(connection, user, task_id)  # `404` for a task the caller cannot read, before any `403`
        writable(connection, user, task_id)
        if person not in readers(connection, read.wg_id, [person]):
            raise HubError("request_invalid", detail={"pointers": ["/user_id"]})
        if store.watches(connection, task_id, person):
            # a repeat changes nothing: answered without the global audit lock and the task's row (module docstring)
            unchanged()
            return {"task_id": str(task_id), "user_id": str(person), "watching": True}
        # a change: the audit lock and the row, and `store.add` decides again under them
        task = cast(TaskRow, lock_task(connection, task_id))
        if not store.add(connection, task, person, store.MANUAL, actor=Actor("user", user), now=now):
            unchanged()
    return {"task_id": str(task_id), "user_id": str(person), "watching": True}


def _list(
    context: HubContext, user: UUID, task_id: UUID, before: str | None, limit: int, *, sort: str | None
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        task = readable_task(connection, user, task_id)
        asked = views.view(sort)
        after, oldest = asked.after(before), asked.sort == views.OLDEST
        return store.list_watchers(connection, task, after=after, limit=limit, oldest=oldest, mark=asked.mark)


@router.put("/v1/tasks/{task}/watch", auth="browser", right="task:read", feature=WORK_MANAGEMENT)
async def put_watch(context: Context, principal: CurrentPrincipal, task: str, _body: Empty) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_own, context, user, path_id(task), watch=True)


@router.delete("/v1/tasks/{task}/watch", auth="browser", right="task:read", feature=WORK_MANAGEMENT)
async def delete_watch(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_own, context, user, path_id(task), watch=False)


@router.get(
    "/v1/tasks/{task}/watchers",
    auth="browser",
    right="task:read",
    read_resource="task.watchers",
    feature=WORK_MANAGEMENT,
)
async def get_watchers(
    context: Context,
    principal: CurrentPrincipal,
    task: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    count = parse_count(limit, store.LIST_DEFAULT, 1, store.LIST_MAX)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_list, context, user, path_id(task), before, count, sort=sort)


@router.post("/v1/tasks/{task}/watchers", auth="browser", right="task:write", feature=WORK_MANAGEMENT)
async def post_watcher(
    context: Context, principal: CurrentPrincipal, task: str, body: WatcherRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_other, context, user, path_id(task), UUID(body.user_id))


@router.post("/v1/tasks/{task}/mentions", auth="browser", right="task:write", feature=WORK_MANAGEMENT)
async def post_mentions(
    context: Context, principal: CurrentPrincipal, task: str, body: MentionRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    named = [UUID(item) for item in body.user_ids]
    answer, effects = await asyncio.to_thread(
        mentions.mention, context, user, path_id(task), UUID(body.event_id), named
    )
    effects.flush()
    return answer
