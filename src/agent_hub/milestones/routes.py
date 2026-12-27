"""Routes of milestones (ADR-1049 section 7; 03-api.md section 4.18), behind the feature `milestones`.

Every route: `auth="browser"`, `right="org:member"` on `{org}`, the finer rights of section 5 in
`agent_hub.milestones.service`. The request bodies are closed and strict: an unknown field or a wrong type is
`400 request_invalid`. Each write runs in one transaction; its notification rows are published after the commit.

- `POST /v1/orgs/{org}/milestones` `{id, wg_id?, responsible_id, target {day, time?, zone}, event}` -> `{milestone}`;
- `GET /v1/orgs/{org}/milestones?state=open|ended&status=open|at_risk|overdue&wg=&task=&limit=&cursor=` ->
  `{items, counts, next_cursor, profiles}` (read log `read.milestones`);
- `GET /v1/orgs/{org}/milestones/{milestone}?limit=` -> `{milestone, prs, tasks, items, hidden, missing, profiles,
  item_texts}`, with `limit` the first rows of each part and `{totals, missing_items}` (read log `read.milestone`);
- `GET .../prs`, `GET .../tasks`, `GET .../items` `?limit=&cursor=` -> `{prs|tasks|items, total, next_cursor}`, the
  items with `item_texts`: one page of a part (read logs `read.milestone.prs`, `.tasks`, `.items`);
- `PUT /v1/orgs/{org}/milestones/{milestone}` `{target?, responsible_id?, event?}` -> `{milestone}`;
- `POST .../cancel` `{}` -> `{milestone}`;
- `POST .../prs` `{wg_id, epoch, tag}` -> `{pr, created, milestone}`; `POST .../prs/{link}/end` `{}` ->
  `{pr, milestone}`;
- `POST .../tasks` `{task_id}` -> `{task, created, milestone}`; `POST .../tasks/{link}/end` `{}` -> `{task, milestone}`;
- `POST .../items` `{id, event}` -> `{item, milestone}`; `PUT .../items/{item}/done` `{done}` -> `{item, milestone}`;
  `POST .../items/{item}/end` `{}` -> `{item, milestone}`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt, StrictStr

from agent_hub.agents.identity import actor as event_actor
from agent_hub.auth.fields import Empty, Strict, Uuid7
from agent_hub.contexts.routes import MAX_EPOCH, Tag
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count, parse_uuid
from agent_hub.features import MILESTONES
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.milestones import service
from agent_hub.notifications.rules import publish_rows
from agent_hub.workgroups.routes import path_id

router = HubRouter()
_BASE = "/v1/orgs/{org}/milestones"
_ONE = _BASE + "/{milestone}"


class TargetBody(Strict):
    """A target: the day `YYYY-MM-DD`, an optional local time `HH:MM` and the zone (ADR-1049 section 3)."""

    day: StrictStr
    time: StrictStr | None = None
    zone: StrictStr


class CreateRequest(Strict):
    id: Uuid7
    wg_id: Uuid7 | None = None
    responsible_id: Uuid7
    target: TargetBody
    event: dict[str, Any]


class EditRequest(Strict):
    target: TargetBody | None = None
    responsible_id: Uuid7 | None = None
    event: dict[str, Any] | None = None


class PrRequest(Strict):
    wg_id: Uuid7
    epoch: StrictInt = Field(ge=1, le=MAX_EPOCH)
    tag: Tag


class TaskRequest(Strict):
    task_id: Uuid7


class ItemRequest(Strict):
    id: Uuid7
    event: dict[str, Any]


class DoneRequest(Strict):
    done: StrictBool


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


def _target(body: TargetBody | None) -> service.Target | None:
    return None if body is None else service.check_target(body.day, body.time, body.zone)


def _write(context: HubContext, work: Callable[[Any], service.Outcome]) -> dict[str, Any]:
    """Run a write in one transaction, then publish its notification rows (after the commit, on this worker thread)."""
    with transaction(context.pool) as connection:
        outcome = work(connection)
    publish_rows(outcome.notices, context.pool)
    return outcome.body


async def _run(context: HubContext, work: Callable[[Any], service.Outcome]) -> dict[str, Any]:
    return await asyncio.to_thread(_write, context, work)


def _read(context: HubContext, work: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return work(connection)


@router.post(_BASE, auth="browser", right="org:member", feature=MILESTONES)
async def create_milestone(
    context: Context, principal: CurrentPrincipal, org: str, body: CreateRequest
) -> dict[str, Any]:
    target = cast(service.Target, _target(body.target))
    given = service.Creation(
        id=UUID(body.id),
        wg_id=None if body.wg_id is None else UUID(body.wg_id),
        responsible_id=UUID(body.responsible_id),
        target=target,
        event=body.event,
    )
    user, author, org_id, now = _user(principal), event_actor(principal).id, path_id(org), context.clock()
    root = context.config.platform_root_key
    return await _run(context, lambda c: service.create(c, user, author, org_id, given, now=now, root_key=root))


def _query_id(value: str | None, pointer: str) -> UUID | None:
    try:
        return parse_uuid(value)
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": [pointer]}) from None


def _limit(text: str | None) -> int:
    """The page size of a query, its length bounded first (a text of thousands of digits is refused before any
    conversion)."""
    if text is not None and len(text) > len(str(service.PAGE_MAX)):
        raise HubError("request_invalid")
    return parse_count(text, service.PAGE_DEFAULT, 1, service.PAGE_MAX)


@router.get(_BASE, auth="browser", right="org:member", read_resource="milestones", feature=MILESTONES)
async def list_milestones(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    state: str | None = None,
    status: str | None = None,
    wg: str | None = None,
    task: str | None = None,
    limit: str | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    if state is not None and state not in (service.OPEN, service.ENDED):
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    if status is not None and (status not in service.STATUSES or state == service.ENDED):
        raise HubError("request_invalid", detail={"pointers": ["/status"]})
    query = service.Query(
        state=state or service.OPEN,
        status=status,
        wg_id=_query_id(wg, "/wg"),
        task_id=_query_id(task, "/task"),
        limit=_limit(limit),
        cursor=cursor,
    )
    user, org_id, now = _user(principal), path_id(org), context.clock()
    return await asyncio.to_thread(_read, context, lambda c: service.list_milestones(c, user, org_id, query, now))


@router.get(_ONE, auth="browser", right="org:member", read_resource="milestone", feature=MILESTONES)
async def get_milestone(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, *, limit: str | None = None
) -> dict[str, Any]:
    user, org_id, milestone_id, now = _user(principal), path_id(org), path_id(milestone), context.clock()
    rows = None if limit is None else _limit(limit)
    return await asyncio.to_thread(
        _read, context, lambda c: service.show(c, user, org_id, milestone_id, now, limit=rows)
    )


def _part_query(limit: str | None, cursor: str | None) -> service.PartQuery:
    return service.PartQuery(_limit(limit), cursor)


@router.get(_ONE + "/prs", auth="browser", right="org:member", read_resource="milestone.prs", feature=MILESTONES)
async def list_prs(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    milestone: str,
    *,
    limit: str | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    user, org_id, milestone_id = _user(principal), path_id(org), path_id(milestone)
    query = _part_query(limit, cursor)
    return await asyncio.to_thread(_read, context, lambda c: service.list_prs(c, user, org_id, milestone_id, query))


@router.get(_ONE + "/tasks", auth="browser", right="org:member", read_resource="milestone.tasks", feature=MILESTONES)
async def list_tasks(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    milestone: str,
    *,
    limit: str | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    user, org_id, milestone_id = _user(principal), path_id(org), path_id(milestone)
    query = _part_query(limit, cursor)
    return await asyncio.to_thread(_read, context, lambda c: service.list_tasks(c, user, org_id, milestone_id, query))


@router.get(_ONE + "/items", auth="browser", right="org:member", read_resource="milestone.items", feature=MILESTONES)
async def list_items(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    milestone: str,
    *,
    limit: str | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    user, org_id, milestone_id = _user(principal), path_id(org), path_id(milestone)
    query = _part_query(limit, cursor)
    return await asyncio.to_thread(_read, context, lambda c: service.list_items(c, user, org_id, milestone_id, query))


def _ids(principal: Any, org: str, milestone: str) -> tuple[service.Actor, UUID, UUID]:
    """The acting person and the IDs of the path (a malformed ID is `404 not_found`, `path_id`)."""
    return service.Actor(_user(principal)), path_id(org), path_id(milestone)


@router.put(_ONE, auth="browser", right="org:member", feature=MILESTONES)
async def edit_milestone(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, body: EditRequest
) -> dict[str, Any]:
    if body.target is None and body.responsible_id is None and body.event is None:
        raise HubError("request_invalid", detail={"pointers": [""]})
    given = service.Edit(
        target=_target(body.target),
        responsible_id=None if body.responsible_id is None else UUID(body.responsible_id),
        event=body.event,
    )
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    author, now, root = event_actor(principal).id, context.clock(), context.config.platform_root_key
    return await _run(
        context,
        lambda c: service.edit(c, actor.user, org_id, milestone_id, author=author, given=given, now=now, root_key=root),
    )


@router.post(_ONE + "/cancel", auth="browser", right="org:member", feature=MILESTONES)
async def cancel_milestone(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, body: Empty
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    now = context.clock()
    return await _run(context, lambda c: service.cancel(c, actor.user, org_id, milestone_id, now=now))


@router.post(_ONE + "/prs", auth="browser", right="org:member", feature=MILESTONES)
async def add_pr(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, body: PrRequest
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    link, now = service.PrLink(UUID(body.wg_id), body.epoch, body.tag), context.clock()
    return await _run(context, lambda c: service.link_pr(c, actor, org_id, milestone_id, link, now=now))


@router.post(_ONE + "/prs/{link}/end", auth="browser", right="org:member", feature=MILESTONES)
async def end_pr(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, *, link: str, body: Empty
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    link_id, now = path_id(link), context.clock()
    return await _run(context, lambda c: service.unlink_pr(c, actor, org_id, milestone_id, link_id, now=now))


@router.post(_ONE + "/tasks", auth="browser", right="org:member", feature=MILESTONES)
async def add_task(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, body: TaskRequest
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    task_id, now = UUID(body.task_id), context.clock()
    return await _run(context, lambda c: service.link_task(c, actor, org_id, milestone_id, task_id, now=now))


@router.post(_ONE + "/tasks/{link}/end", auth="browser", right="org:member", feature=MILESTONES)
async def end_task(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, *, link: str, body: Empty
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    link_id, now = path_id(link), context.clock()
    return await _run(context, lambda c: service.unlink_task(c, actor, org_id, milestone_id, link_id, now=now))


@router.post(_ONE + "/items", auth="browser", right="org:member", feature=MILESTONES)
async def add_item(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, body: ItemRequest
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    author, now, root = event_actor(principal).id, context.clock(), context.config.platform_root_key
    item_id = UUID(body.id)
    return await _run(
        context,
        lambda c: service.add_item(
            c, actor, org_id, milestone_id, author=author, item_id=item_id, event=body.event, now=now, root_key=root
        ),
    )


@router.put(_ONE + "/items/{item}/done", auth="browser", right="org:member", feature=MILESTONES)
async def tick_item(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, *, item: str, body: DoneRequest
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    item_id, now = path_id(item), context.clock()
    return await _run(
        context, lambda c: service.tick_item(c, actor, org_id, milestone_id, item_id, done=body.done, now=now)
    )


@router.post(_ONE + "/items/{item}/end", auth="browser", right="org:member", feature=MILESTONES)
async def end_item(
    context: Context, principal: CurrentPrincipal, org: str, milestone: str, *, item: str, body: Empty
) -> dict[str, Any]:
    actor, org_id, milestone_id = _ids(principal, org, milestone)
    item_id, now = path_id(item), context.clock()
    return await _run(context, lambda c: service.remove_item(c, actor, org_id, milestone_id, item_id, now=now))
