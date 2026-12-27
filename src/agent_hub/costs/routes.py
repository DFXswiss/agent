"""Routes of the cost monitoring (ADR-1010 section 5, 03-api.md section 4.11b), only while the feature
`cost_monitoring` is on (ADR-906 section 11: off, the app is built without them and their paths answer like unknown
paths), and of the AI value overview (ADR-1164), only while the feature `ai_value` is on.

- `GET /v1/orgs/{org}/costs/value` (`org:member`): the tokens of a span as API value and subscription value
  (`agent_hub.costs.value.overview`). Read-logged (`read.org.costs.value`).
- `GET /v1/orgs/{org}/costs/value/settings` (`org:admin`): the stored settings (`agent_hub.costs.value.stored`). A
  read: anyone but an active member of the organization, an unknown or a malformed organization `404 not_found`
  alike; an active member who is no admin `403 forbidden`. Read-logged (`read.org.costs.value.settings`).
- `PUT /v1/orgs/{org}/costs/value/settings` (`org:admin`): the monthly prices per tier and the tiers of subscriptions
  (`agent_hub.costs.value.put_settings`); the form and `value.check` before the right, a caller who is no admin of a
  known organization `403 forbidden`. Audited (`org.ai_value_settings`).

- `GET /v1/orgs/{org}/costs` (`org:member`): the organization's real and computed costs of a span
  (`agent_hub.costs.read.overview`); `people=all` and `tasks=all` list every person and up to 1000 tasks.
  Read-logged (`read.org.costs`).
- `GET /v1/orgs/{org}/costs/people/{user}` (`org:member`): one person's costs and tasks
  (`agent_hub.costs.read.person`), a page of 50 tasks after `before`; any user ID (a person without costs answers
  zeros). Read-logged (`read.org.costs.person`).

`limit` shortens the lists of the three reads of a span, `part` with `before` and `limit` reads one page of one list
(`agent_hub.costs.pages`); neither goes together with `people=all` or `tasks=all`.

Every active member of the organization reads the whole organization's figures (ADR-896); anyone else, an unknown or
a malformed organization (or user) answer `404 not_found` alike. Both read one snapshot (`REPEATABLE READ`). The
period parameters are checked before the database is asked (`agent_hub.costs.periods`, `400 request_invalid`).
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query
from pydantic import Field

from agent_hub import features
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.costs import pages, read, value
from agent_hub.costs.periods import Span, invalid, span
from agent_hub.db.pool import transaction
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
ALL = "all"
PRICE_MAX = 1_000_000_000_000
"""The highest monthly price of a tier in micro-USD (1 000 000 USD; the contract and the table's CHECK)."""
ASSIGNMENTS_MAX = 500
"""Assignments in one write (the contract): the largest body, every tier and 500 assignments, holds the 100 ms of
ADR-1191 on the volume data set with room for a full collection of the hub process; 1 000 did not (ADR-1164,
"Consequences")."""


def _all(value: str | None, pointer: str) -> bool:
    if value is None:
        return False
    if value != ALL:
        raise invalid(pointer)
    return True


def _asked(
    parts: tuple[str, ...], part: str | None, before: str | None, limit: str | None, **whole: bool
) -> pages.Wanted | None:
    """What `part`, `before` and `limit` ask for; `400 request_invalid` when a parameter of `whole` asks for a whole
    list at the same time."""
    wanted = pages.asked(parts, part=part, before=before, limit=limit)
    for name, given in whole.items():
        if wanted is not None and given:
            raise invalid(f"/{name}")
    return wanted


WORK_MEM = "32MB"
"""The memory of the sums of these reads (`agent_hub.costs.read.grouped`), as `agent_hub.monitoring.capacity.WORK_MEM`:
with the default of 4 MB the planner sorted the hour rows by task first (15 of 60 ms for 90 000 rows)."""


def _snapshot(connection: read.Connection) -> None:
    """One snapshot for every statement of the transaction, the sums in memory (`WORK_MEM`) and no JIT compilation: the
    planner's estimate of the joined base relations grows far faster than their rows, and compiling then took more than
    a second, against the bound of 100 ms for every single request (CONTRIBUTING.md, "Every hub call within 100 ms").
    And no parallel workers: starting two of them and joining their parts took longer than these sums."""
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    connection.execute("SET LOCAL jit = off")
    connection.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    connection.execute(f"SET LOCAL work_mem = '{WORK_MEM}'")


def _overview(
    context: HubContext, answer: Callable[..., dict[str, Any]], user: UUID, org: UUID, found: Span, **choices: Any
) -> dict[str, Any]:
    """An organization's figures of a span for an active member, from one snapshot: `answer` is the cost monitoring's
    (`read.overview`, `read.page`) or the AI value overview's (`value.overview`, `value.page`)."""
    with context.pool.connection() as connection, connection.transaction():
        _snapshot(connection)
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return answer(connection, org, user, found, context.clock(), **choices)


def _person(context: HubContext, user: UUID, org: UUID, person: UUID, **choices: Any) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        _snapshot(connection)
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
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    org_id = path_id(org)
    found = span(period=period, start=start, end=end, bucket=bucket, tz=tz, now=context.clock())
    choices: dict[str, Any] = {
        "all_people": _all(people, "/people"),
        "all_tasks": _all(tasks, "/tasks"),
        "people_sort": read.parse_sort(people_sort, read.PEOPLE_SORTS, "/people_sort"),
        "tasks_sort": read.parse_sort(tasks_sort, read.TASK_SORTS, "/tasks_sort"),
        "models_sort": read.parse_sort(models_sort, read.MODEL_SORTS, "/models_sort"),
    }
    wanted = _asked(read.PARTS, part, before, limit, people=people is not None, tasks=tasks is not None)
    answer: Callable[..., dict[str, Any]] = read.overview
    if wanted is not None and wanted.part is not None:
        answer, choices = read.page, {"wanted": wanted, "sort": choices[f"{wanted.part}_sort"]}
    elif wanted is not None:
        choices["limit"] = wanted.limit
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(functools.partial(_overview, context, answer, user, org_id, found, **choices))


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
    part: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    org_id, person = path_id(org), path_id(user)
    found = span(period=period, start=start, end=end, bucket=bucket, tz=tz, now=context.clock())
    # the form of every parameter is checked before the membership, for anyone (03-api.md section 4.11b)
    # without `part`, `before` goes on with the tasks as it always did
    after = None if before is None or part is not None else read.parse_cursor(before)
    wanted = _asked(read.PERSON_PARTS, part, None if part is None else before, limit)
    choices: dict[str, Any] = {
        "span": found,
        "after": after,
        "sort": read.parse_sort(sort, read.TASK_SORTS, "/sort"),
        "models_sort": read.parse_sort(models_sort, read.MODEL_SORTS, "/models_sort"),
    }
    caller = cast(UUID, principal.principal_id)
    if wanted is not None and wanted.part is not None:
        order = choices["models_sort" if wanted.part == pages.MODELS else "sort"]
        answer = functools.partial(read.page, wanted=wanted, sort=order, person=person)
        return await asyncio.to_thread(functools.partial(_overview, context, answer, caller, org_id, found))
    if wanted is not None:
        choices["limit"] = wanted.limit
    return await asyncio.to_thread(functools.partial(_person, context, caller, org_id, person, **choices))


# --- the AI value overview (ADR-1164) ---


@router.get(
    "/v1/orgs/{org}/costs/value",
    auth="browser",
    right="org:member",
    read_resource="org.costs.value",
    feature=features.AI_VALUE,
)
async def get_value(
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
    tasks_sort: str | None = None,
    people_sort: str | None = None,
    models_sort: str | None = None,
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    """The AI value overview (`agent_hub.costs.value.overview`); read-logged (`read.org.costs.value`)."""
    org_id = path_id(org)
    found = span(period=period, start=start, end=end, bucket=bucket, tz=tz, now=context.clock())
    root_key = context.config.platform_root_key
    choices: dict[str, Any] = {
        "root_key": root_key,
        "all_people": _all(people, "/people"),
        "all_tasks": _all(tasks, "/tasks"),
        "tasks_sort": read.parse_sort(tasks_sort, value.TASK_SORTS, "/tasks_sort", value.DEFAULT_SORT),
        "people_sort": read.parse_sort(people_sort, value.PEOPLE_SORTS, "/people_sort", value.DEFAULT_SORT),
        "models_sort": read.parse_sort(models_sort, value.MODEL_SORTS, "/models_sort", value.DEFAULT_SORT),
    }
    wanted = _asked(value.PARTS, part, before, limit, people=people is not None, tasks=tasks is not None)
    answer: Callable[..., dict[str, Any]] = value.overview
    if wanted is not None and wanted.part is not None:
        # the subscriptions have one order, most cost first
        order = choices.get(f"{wanted.part}_sort", value.DEFAULT_SORT)
        answer, choices = value.page, {"root_key": root_key, "wanted": wanted, "sort": order}
    elif wanted is not None:
        choices["limit"] = wanted.limit
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(functools.partial(_overview, context, answer, user, org_id, found, **choices))


class PriceEntry(Strict):
    """One monthly price of `PUT /v1/orgs/{org}/costs/value/settings`."""

    tier: value.Tier
    monthly_price_micro_usd: Annotated[int, Field(ge=0, le=PRICE_MAX)] | None


class AssignmentEntry(Strict):
    """One tier of a subscription of `PUT /v1/orgs/{org}/costs/value/settings`."""

    subscription_id: Uuid7
    tier: value.Tier | None


class SettingsBody(Strict):
    """Body of `PUT /v1/orgs/{org}/costs/value/settings` (`contracts/api/org-costs-value-settings-put.request.json`)."""

    prices: Annotated[list[PriceEntry], Field(min_length=1, max_length=len(value.TIERS))] | None = None
    assignments: Annotated[list[AssignmentEntry], Field(min_length=1, max_length=ASSIGNMENTS_MAX)] | None = None


def _get_value_settings(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        # a read: anyone but an active member learns nothing of the organization (404), a member who is no admin is
        # refused as by the write (403)
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        return value.stored(connection, org, context.clock())


@router.get(
    "/v1/orgs/{org}/costs/value/settings",
    auth="browser",
    right="org:admin",
    read_resource="org.costs.value.settings",
    feature=features.AI_VALUE,
)
async def get_value_settings(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    """The stored prices per tier and tiers of subscriptions (`agent_hub.costs.value.stored`); read-logged
    (`read.org.costs.value.settings`); the refusals of the write."""
    org_id = path_id(org)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_get_value_settings, context, user, org_id)


def _put_value_settings(context: HubContext, user: UUID, org: UUID, body: SettingsBody) -> dict[str, Any]:
    prices = [(entry.tier, entry.monthly_price_micro_usd) for entry in body.prices or ()]
    assignments = [(UUID(entry.subscription_id), entry.tier) for entry in body.assignments or ()]
    value.check(prices, assignments)
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        return value.put_settings(
            connection, org, user, prices, assignments, now=context.clock(), root_key=context.config.platform_root_key
        )


@router.put("/v1/orgs/{org}/costs/value/settings", auth="browser", right="org:admin", feature=features.AI_VALUE)
async def put_value_settings(
    context: Context, principal: CurrentPrincipal, org: str, body: SettingsBody
) -> dict[str, Any]:
    """The monthly prices per tier and the tiers of subscriptions (`agent_hub.costs.value.put_settings`); audited."""
    org_id = path_id(org)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_put_value_settings, context, user, org_id, body)
