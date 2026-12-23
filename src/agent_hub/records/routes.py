"""Routes of the to-do list of a task (docs/platform/pull-request-records.md, "The Agent API"). Every route belongs to
the feature `task_todos`: while it is off the route does not exist (`404 not_found`).

| Route | Right | |
|---|---|---|
| `GET /v1/tasks/{task}/todos?after` | `task:read` | → `{todos, next_after, open_todos}`, 50 by position |
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos?before` | `org:member` | → `{todos, next_before}`, the
  to-dos the pull request left, newest first, 50 a page |
| `POST /v1/tasks/{task}/todos` | `task:write` | `{todo_id}` → `{todo, open_todos}`, a person's to-do (origin
  `person`) |
| `POST /v1/tasks/{task}/todos/{todo}/done` | `task:write` | `{repo, number, head_sha}` → `{todo, open_todos}` |
| `POST /v1/tasks/{task}/todos/{todo}/drop` | `task:write` | `{}` → `{todo, open_todos}`, naming the person |

The text of a person's to-do is the sealed event `task.todo` of the task's workgroup with `ref` = `todo_id`, which the
client stores through the event routes; the hub never reads it. Records are for members only: the task routes need the
task's read or write right (a task the caller cannot read is `404 not_found` like an unknown one, a caller who may read
and not write is `403 forbidden`), the pull request route the membership of the organization - also for a public
repository. A repository is `owner/name` of a listed and coordinated core repository of the organization (`404
not_found` otherwise, also for one the hub reads only for the overview, ADR-1516 section 2).

Each route is one transaction of a bounded number of statements, each one index range or primary key
(`agent_hub.records.store`, `agent_hub.records.todos`): a list reads the right, the task or the repository, the
store's read of the owning row's organization by its key, one page (`lists.PAGE` + 1 rows of `task_todo_item_position`
or `task_todo_item_pull`), the names of the page's repositories and the task's kept count; a write reads the right and
the task, then the store's three or four statements (module docstring of the store), one audit row and the answer's
two reads. The store's refusals answer as they are (`404`, `409 conflict` with `todo_state` or
`todo_exists`, `413 quota_exceeded` with `open_todos_limit`), its `params_invalid` as `400 request_invalid`. The hub
call
inventory (docs/platform/hub-call-inventory/) names every statement with its measured time.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.features import TASK_TODOS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.records import operations, store, todos
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.tasks.links import readable_task
from agent_hub.tasks.service import writable
from agent_hub.workgroups.routes import path_id

router = HubRouter()
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
NUMBER_RE = re.compile(r"[1-9][0-9]{0,9}")
NUMBER_MAX = 2**31 - 1
POSITION_MAX = 2**31 - 1
TASK_ORG = "SELECT org_id FROM hub.task WHERE id = %s"
"""The organization of a task (its primary key; `_member_task`)."""


class AddRequest(Strict):
    """Body of `POST /v1/tasks/{task}/todos`: the ID the client sealed the text under."""

    todo_id: Uuid7


class DoneRequest(Strict):
    """Body of `POST /v1/tasks/{task}/todos/{todo}/done`: the pull request and head that did it."""

    repo: Annotated[str, Field(pattern=operations.REPO_RE, max_length=140)]
    number: Annotated[int, Field(ge=1, le=NUMBER_MAX)]
    head_sha: Annotated[str, Field(pattern=operations.SHA_RE)]


class DropRequest(Strict):
    """Body of `POST /v1/tasks/{task}/todos/{todo}/drop`: nothing; the caller is the person who drops it."""


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def _run[T](context: HubContext, work: Callable[[Any], T]) -> T:
    """`work` in one transaction; the store's `params_invalid` answers `400 request_invalid`."""
    try:
        with transaction(context.pool) as connection:
            return work(connection)
    except HubError as error:
        if error.code == "params_invalid":
            raise HubError("request_invalid", detail=error.detail) from error
        raise


def _member_task(connection: Any, user: UUID, task_id: UUID) -> TaskRow:
    """The task when the caller reads it and is a member of its organization (`org:member`): the records of a task are
    for members only (pull-request-records.md, "The Agent API"), so a support person whom a workgroup's release lets
    read the task (`task:read`, ADR-096) gets `404 not_found` as for a task it cannot read. The membership is checked
    first, so a refused caller leaves no first access of the release behind (`support.note_access`): the task's
    organization (`TASK_ORG`, its primary key) and the caller's role in it (`rights.org_role`, one row by key), then
    the task's right (`readable_task`)."""
    found = connection.execute(TASK_ORG, (task_id,)).fetchone()
    if found is None or not rights.can(connection, user, rights.ORG_MEMBER, org_id=found[0]):
        raise HubError("not_found")
    return readable_task(connection, user, task_id)


def _write(
    context: HubContext, user: UUID, task_id: UUID, work: Callable[[Any, Any], dict[str, Any]]
) -> dict[str, Any]:
    """A person's write: the task is readable by a member (`404` first, `_member_task`) and writable (`403`), then
    `work` (connection, task)."""

    def run(connection: Any) -> dict[str, Any]:
        task = _member_task(connection, user, task_id)
        writable(connection, user, task_id)
        return work(connection, task)

    return _run(context, run)


@router.get("/v1/tasks/{task}/todos", auth="browser", right="task:read", read_resource="task.todos", feature=TASK_TODOS)
async def get_task_todos(
    context: Context, principal: CurrentPrincipal, task: str, *, after: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    position = parse_count(after, 0, 0, POSITION_MAX)

    def work(connection: Any) -> dict[str, Any]:
        return operations.listed(connection, _member_task(connection, user, task_id), position)

    return await asyncio.to_thread(_run, context, work)


@router.get(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos",
    auth="browser",
    right="org:member",
    read_resource="org.pull_todos",
    feature=TASK_TODOS,
)
async def get_pull_todos(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str,
    owner: str,
    name: str,
    number: str,
    before: str | None = None,
) -> dict[str, Any]:
    user, org_id = cast(UUID, principal.principal_id), path_id(org)
    if OWNER_RE.fullmatch(owner) is None or NAME_RE.fullmatch(name) is None or NUMBER_RE.fullmatch(number) is None:
        raise HubError("not_found")
    if int(number) > NUMBER_MAX:
        raise HubError("not_found")
    cursor = None if before is None else _cursor(before)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        repo = todos.listed_repo(connection, org_id, f"{owner}/{name}")
        page = store.todos_of_pull(connection, org_id, repo, int(number), cursor)
        return {
            "todos": todos.shown(connection, page.rows),
            "next_before": None if page.next is None else str(page.next),
        }

    return await asyncio.to_thread(_run, context, work)


def _cursor(text: str) -> UUID:
    try:
        return UUID(text)
    except ValueError as error:
        raise _invalid("before") from error


@router.post("/v1/tasks/{task}/todos", auth="browser", right="task:write", feature=TASK_TODOS)
async def post_todo(context: Context, principal: CurrentPrincipal, task: str, body: AddRequest) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    now = context.clock()

    def work(connection: Any, found: Any) -> dict[str, Any]:
        return todos.add(connection, found, user, UUID(body.todo_id), now=now)

    return await asyncio.to_thread(_write, context, user, task_id, work)


@router.post("/v1/tasks/{task}/todos/{todo}/done", auth="browser", right="task:write", feature=TASK_TODOS)
async def post_todo_done(
    context: Context, principal: CurrentPrincipal, task: str, todo: str, body: DoneRequest
) -> dict[str, Any]:
    user, task_id, todo_id = cast(UUID, principal.principal_id), path_id(task), path_id(todo)
    now = context.clock()

    def work(connection: Any, found: Any) -> dict[str, Any]:
        return todos.done(
            connection, found, user, todo_id, repo=body.repo, number=body.number, head=body.head_sha, now=now
        )

    return await asyncio.to_thread(_write, context, user, task_id, work)


@router.post("/v1/tasks/{task}/todos/{todo}/drop", auth="browser", right="task:write", feature=TASK_TODOS)
async def post_todo_drop(
    context: Context, principal: CurrentPrincipal, task: str, todo: str, body: DropRequest
) -> dict[str, Any]:
    user, task_id, todo_id = cast(UUID, principal.principal_id), path_id(task), path_id(todo)
    now = context.clock()

    def work(connection: Any, found: Any) -> dict[str, Any]:
        return todos.drop(connection, found, user, todo_id, now=now)

    return await asyncio.to_thread(_write, context, user, task_id, work)
