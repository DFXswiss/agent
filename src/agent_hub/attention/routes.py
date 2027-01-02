"""Routes of the attention area (03-api.md section 4.6, ADR-076): `GET /v1/orgs/{org}/attention`,
`GET /v1/orgs/{org}/attention/summary` and `GET /v1/me/attention/summary` (the counters of every org of the caller and
their sums, right `user`; rule E-58; with `subscription_requests`, the caller's subscriptions that ask their owner to
act, `agent_hub.subscriptions.summary.owner_requests`, and those of the organizations they are an admin of, which
`org_subscription_requests` names alone as well, `org_requests`), `GET /v1/me/attention/organizations` (the caller's
other organizations with tasks of one situation, a page at a time with their stored number, right `user`, KONZEPT E-101,
`agent_hub.attention.organizations`), and `GET /v1/me/open-steps` (the steps that wait
for the caller across all their organizations, right `user`, ADR-2911, `agent_hub.attention.steps`).

The two routes of an org need `org:member` (`404 not_found` for an unknown org, a malformed ID and a non-member
alike); all five answer only records of the workgroups the caller reads (`agent_hub.attention.read`). Query values
outside their form are
`400 request_invalid` with the pointer of the parameter. The list takes either `category` or `overview` (the open
tasks of one overview of the start page, `working`, `waiting` or `no_agent`) or `situation` (HOT-53: the open tasks of
one situation, `answer`, `person`, `merge`, `decision`, `stuck`, `paused`, `result`, `todo` or `working`, or
`closed`, the closed tasks); two of them together are `request_invalid` with the pointer `/category` (with
`situation`: of the other one).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.attention import organizations, read, steps
from agent_hub.attention.derive import CATEGORIES, OVERVIEW
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.features import MULTI_AGENT, ORG_SUBSCRIPTIONS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions.summary import org_requests, owner_requests
from agent_hub.workgroups.routes import path_id

router = HubRouter()
MINE = {None: False, "0": False, "1": True}


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def parse_since(text: str | None) -> datetime | None:
    """The `since` parameter (contract time, `request_invalid` otherwise)."""
    if text is None:
        return None
    try:
        return parse_time(text)
    except CryptoError:
        raise _invalid("since") from None


def _limit(text: str | None) -> int:
    """The `limit` of the list (`agent_hub.events.routes.parse_count`), with its length bounded first: a text longer
    than the largest number it may name is refused like any other number out of bounds, before the conversion, which
    does not convert a text of thousands of digits."""
    if text is not None and len(text) > len(str(read.LIST_MAX)):
        raise _invalid("limit")
    try:
        return parse_count(text, read.LIST_DEFAULT, 1, read.LIST_MAX)
    except HubError:
        raise _invalid("limit") from None


def _list(context: HubContext, user: UUID, org: UUID, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return read.list_attention(connection, org, user, **options)


@router.get("/v1/orgs/{org}/attention", auth="browser", right="org:member", read_resource="org.attention")
async def list_attention(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    category: str | None = None,
    mine: str | None = None,
    since: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    overview: str | None = None,
    situation: str | None = None,
) -> dict[str, Any]:
    if situation is not None:
        if situation not in read.LIST_SITUATIONS:
            raise _invalid("situation")
        if category is not None or overview is not None:
            raise _invalid("category" if category is not None else "overview")
    elif overview is not None:
        if overview not in OVERVIEW:
            raise _invalid("overview")
        if category is not None:
            raise _invalid("category")
    elif category not in CATEGORIES:
        raise _invalid("category")
    if mine not in MINE:
        raise _invalid("mine")
    count = _limit(limit)
    options = {
        "category": category,
        "overview": overview,
        "situation": situation,
        "mine": MINE[mine],
        "since": parse_since(since),
        "before": before,
        "limit": count,
    }
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_list, context, user, path_id(org), **options)


def _summary(context: HubContext, user: UUID, org: UUID, since: datetime | None) -> dict[str, int]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return read.summary(connection, org, user, since, context.clock())


@router.get(
    "/v1/orgs/{org}/attention/summary", auth="browser", right="org:member", read_resource="org.attention.summary"
)
async def attention_summary(
    context: Context, principal: CurrentPrincipal, org: str, *, since: str | None = None
) -> dict[str, int]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_summary, context, user, path_id(org), parse_since(since))


def _summary_across(context: HubContext, user: UUID, since: datetime | None) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection:
        found = read.summary_across(connection, user, since, now)
        # the subscriptions that ask their owner to act, counted from the database (owner rule 2026-12-10)
        platform = platform_state(connection, context.config.platform_root_key)
        # with the switch `multi_agent` on also the caller's own subscription login of the second agent program
        programs = context.config.features.enabled(MULTI_AGENT)
        own = owner_requests(connection, user, platform, now, programs=programs)
        # with the switch `org_subscriptions` on also those of the organizations the caller is an admin of (ADR-1892),
        # of both programs by the same switch
        switched = context.config.features.enabled(ORG_SUBSCRIPTIONS)
        orgs = org_requests(connection, user, platform, now, programs=programs) if switched else 0
        # the part of the organizations by itself (SUB-OVERVIEW-COUNTS): no client derives it from two counts
        return {**found, "subscription_requests": own + orgs, "org_subscription_requests": orgs}


@router.get("/v1/me/attention/summary", auth="browser", right="user", read_resource="me.attention.summary")
async def attention_summary_across(
    context: Context, principal: CurrentPrincipal, *, since: str | None = None
) -> dict[str, Any]:
    """The counters of every org of the caller and their sums (`agent_hub.attention.read.summary_across`, E-58)."""
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_summary_across, context, user, parse_since(since))


def _organizations(context: HubContext, user: UUID, wanted: organizations.Asked) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return organizations.page(connection, user, wanted)


@router.get("/v1/me/attention/organizations", auth="browser", right="user", read_resource="me.attention.organizations")
async def attention_organizations(
    context: Context,
    principal: CurrentPrincipal,
    *,
    of: str | None = None,
    without: str | None = None,
    since: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """The caller's other organizations with tasks of a situation, a page at a time
    (`agent_hub.attention.organizations`, E-101)."""
    user = cast(UUID, principal.principal_id)
    day, now = parse_since(since), context.clock()
    wanted = organizations.asked(of, without, since=day, before=before, limit=limit, sort=sort, now=now)
    return await asyncio.to_thread(_organizations, context, user, wanted)


def _steps(context: HubContext, user: UUID, before: str | None, limit: int) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return steps.list_steps(connection, user, before=before, limit=limit)


@router.get("/v1/me/open-steps", auth="browser", right="user", read_resource="me.open_steps")
async def open_steps(
    context: Context, principal: CurrentPrincipal, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    """The steps that wait for the caller across all their organizations (`agent_hub.attention.steps`, ADR-2911)."""
    try:
        count = parse_count(limit, read.LIST_DEFAULT, 1, read.LIST_MAX)
    except HubError:
        raise _invalid("limit") from None
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_steps, context, user, before, count)
