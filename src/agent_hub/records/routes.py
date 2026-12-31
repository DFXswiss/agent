"""Routes of the to-do list of a task (docs/platform/pull-request-records.md, "The Agent API"). Every route belongs to
the feature `task_todos`: while it is off the route does not exist (`404 not_found`).

| Route | Right | |
|---|---|---|
| `GET /v1/tasks/{task}/todos?after&limit` | `task:read` | → `{todos, next_after, open_todos, review_runs,
  review_texts, total}`, `limit` (1 to 50, default 50) by position, with the run of each review record of the page
  (#2413), the `review.verdict` whose sealed parameters hold the words of its to-dos (#4476) and the number of the
  task's to-dos over all pages (#2825) |
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos?before` | `org:member` | → `{todos, next_before}`, the
  to-dos the pull request left, newest first, 50 a page |
| `POST /v1/tasks/{task}/todos` | `task:write` | `{todo_id}` → `{todo, open_todos}`, a person's to-do (origin
  `person`) |
| `POST /v1/tasks/{task}/todos/{todo}/done` | `task:write` | `{repo, number, head_sha}` → `{todo, open_todos}` |
| `POST /v1/tasks/{task}/todos/{todo}/drop` | `task:write` | `{}` → `{todo, open_todos}`, naming the person |
| `POST /v1/tasks/{task}/todos/{todo}/reopen` | `task:write` | `{}` → `{todo, open_todos}`, a done or dropped to-do
  open again, the audit row naming the person |

The text of a person's to-do is the sealed event `task.todo` of the task's workgroup with `ref` = `todo_id`, which the
client stores through the event routes; the hub never reads it. Records are for members only: the task routes need the
task's read or write right (a task the caller cannot read is `404 not_found` like an unknown one, a caller who may read
and not write is `403 forbidden`), the pull request route the membership of the organization - also for a public
repository. A repository is `owner/name` of a listed and coordinated core repository of the organization (`404
not_found` otherwise, also for one the hub reads only for the overview, ADR-1516 section 2).

Each route is one transaction of a bounded number of statements, each one index range or primary key
(`agent_hub.records.store`, `agent_hub.records.todos`): a list reads the right, the task or the repository, the
store's read of the owning row's organization by its key, one page (`lists.PAGE` + 1 rows of `task_todo_item_position`
or `task_todo_item_pull`), the names of the page's repositories, for a page of the task with review to-dos the verdicts
that hold their words (`store.REVIEW_TEXTS`), the task's kept count and its highest position, which
is the list's total (`store.todos_total`); a write reads the right and the task, then the store's three or four
statements (module docstring of the store), one audit row and the answer's two reads. The store's refusals answer as
they are (`404`, `409 conflict` with `todo_state` or `todo_exists`, `413 quota_exceeded` with `open_todos_limit`), its
`params_invalid` as `400 request_invalid`. The hub call inventory (docs/platform/hub-call-inventory/) names every
statement with its measured time.

The records of a pull request (03-api.md section 4.20) belong to the feature `pull_records`; while it is off each
answers as an unknown route:

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records?before&limit&heads&sort` | `org:member`: read
  resource `org.pull_records` |
| `GET /v1/orgs/{org}/records/{record}/findings?after&limit&order` | `org:member`: read resource
  `org.pull_record_findings` |

Both check the membership of the organization first (`rights.ORG_MEMBER`), and a record or pull request of another
organization is `404 not_found` like an unknown one.

- `records`: the records of a pull request of a listed core repository, newest first, `limit` a page (1 to `PAGE`,
  `PAGE` without it; `{records, next, total}`); `before` is the `next` of the page before, `<time>,<id>` of the last
  record of that page, the time with microseconds (`CURSOR_RE`). `sort=oldest` reads the same range the other way
  round; its `next` is a cursor of that order and of `heads` alone (`agent_hub.events.views`). Three rows by key
  (`records.store.pull_of`, the same pull requests `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` answers, and the
  repository's organization) and one range of `pull_record_by_pull`. `heads=earlier` answers only the records of the
  other heads than the pull request's current one, which the same transaction read. `total` counts the records of every
  page under the same `heads`, the same on each page up to a new record, at most `RECORDS_TOTAL_MAX` + 1 ("more than
  `RECORDS_TOTAL_MAX`"): one bounded range of the same index, for the earlier heads the two bounded ranges of
  `pull_record_head` beside the current head. The page and its total are read from one snapshot, so a record written
  meanwhile is in both or in neither.
- `findings`: the record (`{record, findings, next, total}`) and its findings, `limit` a page (1 to `MAX_FINDINGS`,
  `MAX_FINDINGS` without it), by position or with `order=class` by class in the order of `FINDING_CLASSES` (merge
  blockers first) and position; `after` is the `next` of the page before, the position of its last finding, and `total`
  the record's findings. The hub reads the at most `MAX_FINDINGS` findings of the record in one range and cuts the page
  from them. Only for a record of a listed and coordinated repository of the organization, as `records`
  (`records.store.coordinated`; another one is `404 not_found`): three rows by key (the record, its repository, its
  organization) and one range of the key of `hub.pull_finding`.

Who repairs the ignored entries of a core repository's lists (ADR-2778; no switch):

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/repairs/{owner}/{name}?after` | `org:member`: read resource `org.repairs` |

It answers `{repairs, next}`, the open assignments by list and entry (`agent_hub.tasks.repairs.page`): the workgroups
the caller reads (`pulls.overview.readable`), the repository by name (`404 not_found` with the reason `repo` for one
that is no listed and coordinated core repository of the organization) and one range of the key of `hub.entry_repair`
with the states of its targets by key. `after` is the `next` of the page before, `<list>,<entry>` (`REPAIR_CURSOR_RE`).

The notes tasks wrote about a pull request (ADR-2925; no switch):

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes?before&limit` | `org:member`: read resource `org.pull_notes` |

It answers `{notes, next, total}`, the clear facts of the notes, newest first, `limit` a page (at most `notes.PAGE`,
the default); `before` is the `next` of the page before, the ID of its last note, and `total` the number of all of
them, null beyond `notes.TOTAL_MAX`. The pull request is one the hub keeps (`notes.place_of`: at most three rows by
key, `404 not_found` otherwise), then two bounded reads of one range of `pull_note_by_pull` or
`pull_note_outside_by_pull`. The text of a note is the sealed event with its ID as `ref` in the workgroup the note
names, which the client reads and opens itself.

Outside the core repositories (switch `pull_records_all_repositories`, `agent_hub.records.outside`): for a pull request
of no listed coordinated core repository, `records` probes whether the organization lists the repository at all
(`outside.listed`; one listed for the overview only is `404 not_found`, also with a row kept from before), reads its
row of `hub.pull_record_pull` by key (`store.outside_of`, after the one row of `pull_of` that finds nothing) and one
range of `pull_record_outside_by_pull`; the first page (no `before`) adds the row as `pull` (`store.Outside.api`:
repository, number, head, task, the counts `open_blockers` and `todos_left`, its times, and in `hold` why the hub does
not merge it and who can, while it merges such pull requests at all, from one more read of the row by key,
`outside_merge.merger_of`) and the records of the row's head as
`head_records` (`store.head_records` with `outside`: the review record of each run and the newest record of every other
kind, one statement of at most ten rows on `pull_record_outside_head`), so the page shows the reviews of the current
head also when they lie beyond the first page. `findings` answers a record of such a pull request only
while the switch is on and the organization does not list its repository at all (`_shown`: the record's row of
`hub.pull_record_pull` by key and `outside.listed`, instead of `store.coordinated`), and the to-dos route reads the row
the same way (`todos.pull_rows`, at most three rows by key) and one range of `task_todo_item_outside`. While the switch
is off such a pull request is `404 not_found`, as before.

The extension of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (`counts`, `head_records`) is
`agent_hub.records.store.pull_extension`, which `agent_hub.pulls.routes.get_pull` calls in its transaction while the
switch is on. Each record route observes the time of its transaction, the right's check included, in
`agent_hub.pulls.metrics.READ_SECONDS` (labels `records`, `findings`), and so do `repairs` and `notes`.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.events.routes import parse_count
from agent_hub.features import PULL_RECORDS, TASK_TODOS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.pulls import overview
from agent_hub.pulls import routes as pull_routes
from agent_hub.records import contained, lists, notes, operations, outside, outside_merge, outside_read, store, todos
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.tasks import repairs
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


class ReopenRequest(Strict):
    """Body of `POST /v1/tasks/{task}/todos/{todo}/reopen`: nothing; the audit row names the person who reopens it."""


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


def _count(text: str | None, default: int, minimum: int, maximum: int) -> int:
    """A count of a query (`agent_hub.events.routes.parse_count`), with its length bounded first: a text longer than the
    largest number it may name is `400 request_invalid` like any other number out of bounds, before the conversion,
    which does not convert a text of thousands of digits."""
    if text is not None and len(text) > len(str(maximum)):
        raise HubError("request_invalid")
    return parse_count(text, default, minimum, maximum)


@router.get("/v1/tasks/{task}/todos", auth="browser", right="task:read", read_resource="task.todos", feature=TASK_TODOS)
async def get_task_todos(
    context: Context, principal: CurrentPrincipal, task: str, *, after: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    position = _count(after, 0, 0, POSITION_MAX)
    count = _count(limit, lists.PAGE, 1, lists.PAGE)

    def work(connection: Any) -> dict[str, Any]:
        found = _member_task(connection, user, task_id)
        return operations.listed(connection, found, position, limit=count, route=True)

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
    switches = context.config.features

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        repo, beyond = todos.pull_rows(connection, org_id, f"{owner}/{name}", int(number), switches=switches)
        page = store.todos_of_pull(connection, org_id, repo, int(number), cursor, outside=beyond)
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
    counted = contained.on(context.config.features)

    def work(connection: Any, found: Any) -> dict[str, Any]:
        return todos.add(connection, found, user, UUID(body.todo_id), now=now, count_contained=counted)

    return await asyncio.to_thread(_write, context, user, task_id, work)


@router.post("/v1/tasks/{task}/todos/{todo}/done", auth="browser", right="task:write", feature=TASK_TODOS)
async def post_todo_done(
    context: Context, principal: CurrentPrincipal, task: str, todo: str, body: DoneRequest
) -> dict[str, Any]:
    user, task_id, todo_id = cast(UUID, principal.principal_id), path_id(task), path_id(todo)
    now = context.clock()
    beyond = outside.on(context.config.features)
    counted = contained.on(context.config.features)

    def work(connection: Any, found: Any) -> dict[str, Any]:
        return todos.done(
            connection,
            found,
            user,
            todo_id,
            repo=body.repo,
            number=body.number,
            head=body.head_sha,
            now=now,
            beyond=beyond,
            count_contained=counted,
        )

    return await asyncio.to_thread(_write, context, user, task_id, work)


@router.post("/v1/tasks/{task}/todos/{todo}/drop", auth="browser", right="task:write", feature=TASK_TODOS)
async def post_todo_drop(
    context: Context, principal: CurrentPrincipal, task: str, todo: str, body: DropRequest
) -> dict[str, Any]:
    user, task_id, todo_id = cast(UUID, principal.principal_id), path_id(task), path_id(todo)
    now = context.clock()
    counted = contained.on(context.config.features)

    def work(connection: Any, found: Any) -> dict[str, Any]:
        return todos.drop(connection, found, user, todo_id, now=now, count_contained=counted)

    return await asyncio.to_thread(_write, context, user, task_id, work)


@router.post("/v1/tasks/{task}/todos/{todo}/reopen", auth="browser", right="task:write", feature=TASK_TODOS)
async def post_todo_reopen(
    context: Context, principal: CurrentPrincipal, task: str, todo: str, body: ReopenRequest
) -> dict[str, Any]:
    user, task_id, todo_id = cast(UUID, principal.principal_id), path_id(task), path_id(todo)
    now = context.clock()
    counted = contained.on(context.config.features)

    def work(connection: Any, found: Any) -> dict[str, Any]:
        return todos.reopen(connection, found, user, todo_id, now=now, count_contained=counted)

    return await asyncio.to_thread(_write, context, user, task_id, work)


CURSOR_RE = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z),"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
"""`before`: the time and the ID of the last record of the page before (`next`). The time keeps its microseconds, the
exact stored time the range of `store.RECORDS_OF_PULL_BEFORE` compares: a time cut to milliseconds would skip a record
of the same millisecond before the boundary."""
CURSOR_TIME = "%Y-%m-%dT%H:%M:%S.%fZ"


def _record_cursor(value: str | None) -> tuple[datetime, UUID] | None:
    """`before` as (time, ID); `400 request_invalid` at `/before` for any other form."""
    if value is None:
        return None
    found = CURSOR_RE.fullmatch(value)
    if found is None:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    try:
        return datetime.strptime(found.group(1), CURSOR_TIME).replace(tzinfo=UTC), UUID(found.group(2))
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def _limit(value: str | None, default: int, maximum: int) -> int:
    """`limit` of a page, `default` without one; `400 request_invalid` at `/limit` for anything but 1 to `maximum`
    (`_count`)."""
    try:
        return _count(value, default, 1, maximum)
    except HubError:
        raise _invalid("limit") from None


EARLIER_HEADS = "earlier"
"""The one value of `heads`: only the records of the other heads than the current one."""
FINDING_ORDERS = ("position", "class")
"""The values of `order` of the findings; the first without one."""


def _record_place(asked: views.View, before: str | None) -> tuple[datetime, UUID] | None:
    """The record a page goes on behind: `before` newest first is its time and ID as such (`_record_cursor`), oldest
    first the cursor of that order and of the heads asked for (`agent_hub.events.views`)."""
    return asked.after(before) if asked.mark else _record_cursor(before)


def _next_record_cursor(page: store.Page, asked: views.View) -> str | None:
    if page.next is None:
        return None
    at, record_id = page.next
    if asked.mark:
        return paging.encode_cursor(at, f"{asked.mark}{record_id}")
    return f"{at.astimezone(UTC).strftime(CURSOR_TIME)},{record_id}"


def _pull_key(owner: str, name: str, number: str) -> tuple[str, int]:
    """`owner/name` in lower case and the number of the path, `404 not_found` for a malformed one (the checks of
    `get_pull_todos`, with this module's `OWNER_RE`, `NAME_RE`, `NUMBER_RE` and `NUMBER_MAX`)."""
    valid = OWNER_RE.fullmatch(owner) and NAME_RE.fullmatch(name) and NUMBER_RE.fullmatch(number)
    if not valid or int(number) > NUMBER_MAX:
        raise HubError("not_found")
    return f"{owner}/{name}".lower(), int(number)


@router.get(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/records",
    auth="browser",
    right="org:member",
    read_resource="org.pull_records",
    feature=PULL_RECORDS,
)
async def get_records(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str,
    owner: str,
    name: str,
    number: str,
    before: str | None = None,
    limit: str | None = None,
    heads: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    full_name, wanted = _pull_key(owner, name, number)
    if heads not in (None, EARLIER_HEADS):
        raise _invalid("heads")
    asked = views.view(sort).bound_to(heads=heads)
    after, count = _record_place(asked, before), _limit(limit, lists.PAGE, lists.PAGE)
    oldest = asked.sort == views.OLDEST
    every = outside.on(context.config.features)

    def read(connection: Any, org_id: UUID, key: UUID, head: str, *, beyond: bool) -> dict[str, Any]:
        other = None if heads is None else head
        page = store.records_of_pull(
            connection, org_id, key, wanted, after, outside=beyond, limit=count, head=other, oldest=oldest
        )
        records = [record.api() for record in page.rows]
        return {"records": records, "next": _next_record_cursor(page, asked), "total": page.total}

    def work(connection: Any, org_id: UUID, _user: UUID) -> dict[str, Any]:
        pull = store.pull_of(connection, org_id, full_name, wanted)
        if pull is not None:
            return read(connection, org_id, pull.repo, pull.head, beyond=False)
        # a repository the organization lists only for the overview keeps its comments: its retained row is not read
        unlisted = every and outside.listed(connection, org_id, full_name) is None
        row = store.outside_of(connection, org_id, full_name, wanted) if unlisted else None
        if row is None:
            raise HubError("not_found")
        answer = read(connection, org_id, row.id, row.head, beyond=True)
        if after is not None:
            return answer
        head = store.head_records(connection, org_id, row.id, wanted, row.head, outside=True)
        acting = outside_read.acting(context.config.features)
        named = outside_merge.merger_of(connection, org_id, row) if acting else None
        return {**answer, "pull": row.api(named), "head_records": [record.api() for record in head]}

    return await pull_routes.read_route(context, principal, org, "records", work, one_state=True)


@router.get(
    "/v1/orgs/{org}/records/{record}/findings",
    auth="browser",
    right="org:member",
    read_resource="org.pull_record_findings",
    feature=PULL_RECORDS,
)
async def get_findings(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str,
    record: str,
    after: str | None = None,
    limit: str | None = None,
    order: str | None = None,
) -> dict[str, Any]:
    record_id = path_id(record)
    count = _limit(limit, lists.MAX_FINDINGS, lists.MAX_FINDINGS)
    if order is not None and order not in FINDING_ORDERS:
        raise _invalid("order")
    every = outside.on(context.config.features)

    def work(connection: Any, org_id: UUID, _user: UUID) -> dict[str, Any]:
        found = store.record(connection, org_id, record_id)
        if found is None or not _shown(connection, org_id, found, every=every):
            raise HubError("not_found")
        rows = store.findings(connection, org_id, record_id)
        if order == "class":
            rows.sort(key=lambda row: (lists.FINDING_CLASSES.index(row.cls), row.position))
        start = _place(rows, after)
        page = rows[start : start + count]
        return {
            "record": found.api(),
            "findings": [row.api() for row in page],
            "next": page[-1].position if start + count < len(rows) else None,
            "total": len(rows),
        }

    return await pull_routes.read_route(context, principal, org, "findings", work)


def _place(rows: list[store.FindingRow], after: str | None) -> int:
    """Where the page begins in the findings `rows` of the record: behind the finding at the position `after`; `400
    request_invalid` at `/after` for a value that is the position of no finding of the record."""
    if after is None:
        return 0
    places = [str(row.position) for row in rows]
    if after not in places:
        raise _invalid("after")
    return places.index(after) + 1


def _shown(connection: Any, org_id: UUID, found: store.Record, *, every: bool) -> bool:
    """Whether `findings` answers the record `found`: the same repositories as the records of a pull request. A record
    of a core repository only while the hub lists and coordinates it (`store.coordinated`, by its key); a record outside
    them only with the switch (`every`) and while the organization does not list its repository at all
    (`outside.listed`, also for the overview only), its name read from its row of `hub.pull_record_pull` (`found.repo`,
    `store.outside_names`, by key) - that row is never a repository's key."""
    if not found.outside:
        return store.coordinated(connection, org_id, found.repo)
    if not every:
        return False
    name = store.outside_names(connection, [found.repo]).get(found.repo)
    return name is not None and outside.listed(connection, org_id, name) is None


REPAIR_CURSOR_RE = re.compile(rf"({'|'.join(repairs.LISTS)}),({repairs.ENTRY_RE[1:-1]})")
"""`after` of the open assignments: the list and the entry of the last row the page before read (`next`)."""


@router.get("/v1/orgs/{org}/repairs/{owner}/{name}", auth="browser", right="org:member", read_resource="org.repairs")
async def get_repairs(
    context: Context, principal: CurrentPrincipal, *, org: str, owner: str, name: str, after: str | None = None
) -> dict[str, Any]:
    if OWNER_RE.fullmatch(owner) is None or NAME_RE.fullmatch(name) is None:
        raise HubError("not_found")
    found = None if after is None else REPAIR_CURSOR_RE.fullmatch(after)
    if after is not None and found is None:
        raise _invalid("after")
    cursor = ("", "") if found is None else (found.group(1), found.group(2))

    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        readable = overview.readable(connection, org_id, user)
        return repairs.page(connection, org_id, f"{owner}/{name}", cursor, readable)

    return await pull_routes.read_route(context, principal, org, "repairs", work)


@router.get(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes",
    auth="browser",
    right="org:member",
    read_resource="org.pull_notes",
)
async def get_notes(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str,
    owner: str,
    name: str,
    number: str,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    full_name, wanted = _pull_key(owner, name, number)
    cursor = None if before is None else _cursor(before)
    size = _count(limit, notes.PAGE, 1, notes.PAGE)
    every = outside.on(context.config.features)

    def work(connection: Any, org_id: UUID, _user: UUID) -> dict[str, Any]:
        place = notes.place_of(connection, org_id, full_name, wanted, beyond=every)
        if place is None:
            raise HubError("not_found")
        shown = notes.page(connection, place, cursor, size=size)
        return {**shown.api(), "total": notes.total(connection, place)}

    return await pull_routes.read_route(context, principal, org, "notes", work)
