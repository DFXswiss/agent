"""Routes of the cost monitoring (ADR-1010 section 5, 03-api.md section 4.11b), only while the feature
`cost_monitoring` is on (ADR-906 section 11: off, the app is built without them and their paths answer like unknown
paths).

- `GET /v1/orgs/{org}/costs` (`org:member`): the organization's real and computed costs of a span
  (`agent_hub.costs.read.overview`); `people=all` and `tasks=all` list every person and up to 1000 tasks.
  Read-logged (`read.org.costs`).
- `GET /v1/orgs/{org}/costs/people/{user}` (`org:member`): one person's costs and tasks
  (`agent_hub.costs.read.person`), a page of 50 tasks after `before`; any user ID (a person without costs answers
  zeros). Read-logged (`read.org.costs.person`).

Every active member of the organization reads the whole organization's figures (ADR-896); anyone else, an unknown or
a malformed organization (or user) answer `404 not_found` alike. Both read one snapshot (`REPEATABLE READ`). The
period parameters are checked before the database is asked (`agent_hub.costs.periods`, `400 request_invalid`).
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub import features
from agent_hub.costs import read
from agent_hub.costs.periods import Span, invalid, span
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
ALL = "all"


def _all(value: str | None, pointer: str) -> bool:
    if value is None:
        return False
    if value != ALL:
        raise invalid(pointer)
    return True


def _overview(context: HubContext, user: UUID, org: UUID, found: Span, **choices: Any) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return read.overview(connection, org, user, found, context.clock(), **choices)


def _person(context: HubContext, user: UUID, org: UUID, person: UUID, **choices: Any) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return read.person(connection, org, caller=user, user=person, now=context.clock(), **choices)


@router.get(
    "/v1/orgs/{org}/costs",
    auth="browser",
    right="org:member",
    read_resource="org.costs",
    feature=features.COST_MONITORING,
)
async def get_costs(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    period: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    bucket: str | None = None,
    tz: str | None = None,
    people: str | None = None,
    tasks: str | None = None,
    people_sort: str | None = None,
    tasks_sort: str | None = None,
    models_sort: str | None = None,
) -> dict[str, Any]:
    org_id = path_id(org)
    found = span(period=period, start=start, end=end, bucket=bucket, tz=tz, now=context.clock())
    choices = {
        "all_people": _all(people, "/people"),
        "all_tasks": _all(tasks, "/tasks"),
        "people_sort": read.parse_sort(people_sort, read.PEOPLE_SORTS, "/people_sort"),
        "tasks_sort": read.parse_sort(tasks_sort, read.TASK_SORTS, "/tasks_sort"),
        "models_sort": read.parse_sort(models_sort, read.MODEL_SORTS, "/models_sort"),
    }
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(functools.partial(_overview, context, user, org_id, found, **choices))


@router.get(
    "/v1/orgs/{org}/costs/people/{user}",
    auth="browser",
    right="org:member",
    read_resource="org.costs.person",
    feature=features.COST_MONITORING,
)
async def get_person_costs(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    user: str,
    *,
    period: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    bucket: str | None = None,
    tz: str | None = None,
    before: str | None = None,
    sort: str | None = None,
    models_sort: str | None = None,
) -> dict[str, Any]:
    org_id, person = path_id(org), path_id(user)
    found = span(period=period, start=start, end=end, bucket=bucket, tz=tz, now=context.clock())
    # the form of every parameter is checked before the membership, for anyone (03-api.md section 4.11b)
    after = None if before is None else read.parse_cursor(before)
    choices = {
        "span": found,
        "after": after,
        "sort": read.parse_sort(sort, read.TASK_SORTS, "/sort"),
        "models_sort": read.parse_sort(models_sort, read.MODEL_SORTS, "/models_sort"),
    }
    caller = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(functools.partial(_person, context, caller, org_id, person, **choices))
