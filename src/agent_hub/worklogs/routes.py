"""Routes of the time area (03-api.md sections 4.6 and 4.6.10; ADR-906 section 9, work package WM-16b). Every route
belongs to the feature `work_management`: while it is off the route does not exist (`404 not_found`, ADR-906 section
11).

| Route | Right | |
|---|---|---|
| `GET /v1/tasks/{task}/worklogs?before&limit&sort` | `task:read` | → `{worklogs, next_before, total, time}`, every log
  of the task, live and voided, newest first or, with `sort=oldest`, oldest first |
| `POST /v1/tasks/{task}/worklogs` | `task:write` | `{worklog_id, started_at, seconds, user_id?, adjust?,
  remaining_seconds?, replaces_id?}` → `{worklog, time}`; `replaces_id` is the edit of a log |
| `POST /v1/tasks/{task}/worklogs/{worklog}/void` | `task:write` | `{remaining_seconds?}` → `{worklog, time}` |

A task the caller cannot read is `404 not_found` like an unknown one, on every route (invariant 2), and so is a log
that is no log of the task in the path of the void; a caller who reads the task and may not write it is `403
forbidden` on the two write routes, and so is a caller who is no member of the task's workgroup (a support person) or
who logs, voids or edits another person's work without being an admin of the organization. The rules of a log, the
remaining estimate, the bounds and the audit rows are `agent_hub.worklogs.store`.

The two write routes take no lock outside `agent_hub.workitems.store.LOCK_ORDER` (the task's row in step 3, the audit
lock last), so no two writers of this release wait for each other in a circle; a deadlock or serialization failure the
database still chose such a transaction for (the previous hub code during a rollout) is rolled back and answered `409
conflict` with `detail.reason` `hierarchy` (`agent_hub.workitems.store.concurrent`), never a `5xx`, and the request may
be sent again.

The list has the cursor of the other lists (`next_before`), which belongs to its order (`agent_hub.events.views`),
`limit` 1 to 200 (default 50), and names on every page the number of logs over all of them (`total`, at most
`store.LOGS_TOTAL_MAX` + 1: more than `store.LOGS_TOTAL_MAX`). The read log `read.task.worklogs` is written by the
pipeline.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.errors import HubError
from agent_hub.events import views
from agent_hub.events.routes import parse_count
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.sessions.effects import Effects
from agent_hub.tasks.links import readable_task
from agent_hub.tasks.service import task_for_write
from agent_hub.workgroups.routes import path_id
from agent_hub.workitems.store import concurrent
from agent_hub.worklogs import store

router = HubRouter()
Seconds = Annotated[int, Field(ge=store.LOG_MIN, le=store.LOG_MAX)]
Estimate = Annotated[int, Field(ge=0, le=store.ESTIMATE_MAX)]


class WorklogRequest(Strict):
    """Body of `POST /v1/tasks/{task}/worklogs`."""

    worklog_id: Uuid7
    started_at: Annotated[str, Field(max_length=24)]
    seconds: Seconds
    user_id: Uuid7 | None = None
    adjust: Literal["auto", "set", "leave"] = "auto"
    remaining_seconds: Estimate | None = None
    replaces_id: Uuid7 | None = None


class VoidRequest(Strict):
    """Body of `POST /v1/tasks/{task}/worklogs/{worklog}/void`."""

    remaining_seconds: Estimate | None = None


def _count(text: str | None, default: int, minimum: int, maximum: int) -> int:
    """A count of a query (`agent_hub.events.routes.parse_count`), with its length bounded first: a text longer than the
    largest number it may name is `400 request_invalid` like any other number out of bounds, before the conversion,
    which does not convert a text of thousands of digits."""
    if text is not None and len(text) > len(str(maximum)):
        raise HubError("request_invalid")
    return parse_count(text, default, minimum, maximum)


def _list(
    context: HubContext, user: UUID, task_id: UUID, before: str | None, limit: int, *, sort: str | None
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        task = readable_task(connection, user, task_id)
        asked = views.view(sort)
        after, oldest = asked.after(before), asked.sort == views.OLDEST
        return store.list_logs(connection, task, after=after, limit=limit, oldest=oldest, mark=asked.mark)


def _log(context: HubContext, user: UUID, task_id: UUID, body: WorklogRequest) -> tuple[dict[str, Any], Effects]:
    """`POST /v1/tasks/{task}/worklogs` in one transaction."""
    store.adjusted(body.adjust, body.remaining_seconds)
    entry = store.Entry(
        id=UUID(body.worklog_id),
        user_id=None if body.user_id is None else UUID(body.user_id),
        started_at=store.started(body.started_at),
        seconds=body.seconds,
        adjust=body.adjust,
        remaining=body.remaining_seconds,
        replaces_id=None if body.replaces_id is None else UUID(body.replaces_id),
    )
    now, effects = context.clock(), Effects()
    with concurrent(), context.pool.connection() as connection, connection.transaction():
        readable_task(connection, user, task_id)  # `404` for a task the caller cannot read, before any `403`
        task = task_for_write(connection, user, task_id)
        answer = store.log_work(connection, context.config.features, task, user, entry, now=now, effects=effects)
    return answer, effects


def _void(
    context: HubContext, user: UUID, task_id: UUID, log_id: UUID, remaining: int | None
) -> tuple[dict[str, Any], Effects]:
    """`POST /v1/tasks/{task}/worklogs/{worklog}/void` in one transaction."""
    now, effects = context.clock(), Effects()
    with concurrent(), context.pool.connection() as connection, connection.transaction():
        readable_task(connection, user, task_id)
        task = task_for_write(connection, user, task_id)
        answer = store.void(
            connection, context.config.features, task, user, log_id, remaining=remaining, now=now, effects=effects
        )
    return answer, effects


@router.get(
    "/v1/tasks/{task}/worklogs",
    auth="browser",
    right="task:read",
    read_resource="task.worklogs",
    feature=WORK_MANAGEMENT,
)
async def get_worklogs(
    context: Context,
    principal: CurrentPrincipal,
    task: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    count = _count(limit, store.LIST_DEFAULT, 1, store.LIST_MAX)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_list, context, user, path_id(task), before, count, sort=sort)


@router.post("/v1/tasks/{task}/worklogs", auth="browser", right="task:write", feature=WORK_MANAGEMENT)
async def post_worklog(
    context: Context, principal: CurrentPrincipal, task: str, body: WorklogRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    answer, effects = await asyncio.to_thread(_log, context, user, path_id(task), body)
    effects.flush()
    return answer


@router.post("/v1/tasks/{task}/worklogs/{worklog}/void", auth="browser", right="task:write", feature=WORK_MANAGEMENT)
async def post_void(
    context: Context, principal: CurrentPrincipal, task: str, worklog: str, body: VoidRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    task_id, log_id = path_id(task), path_id(worklog)
    answer, effects = await asyncio.to_thread(_void, context, user, task_id, log_id, body.remaining_seconds)
    effects.flush()
    return answer
