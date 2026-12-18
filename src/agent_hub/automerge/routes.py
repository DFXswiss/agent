"""Routes of auto-merge (ADR-695 section 10 point 1; 03-api.md sections 4.5 and 4.6):

- `GET /v1/workgroups/{wg}/auto-merge` (`wg:read`) and `PUT /v1/workgroups/{wg}/auto-merge` (`org:admin`): the
  workgroup switch and its merge account (`store.release`, `store.set_release`).
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` (`wg:write`): a person sets auto-merge of one link
  (`store.set_link`); an agent that acts as a session (`modes.choice.session_agent`) may only set `off` without
  conditions (ADR-695 section 1), anything else is `403 mode_needs_instruction`; the user's hosted orchestrator sets
  it for its user (ADR-1528).
- `GET /v1/workgroups/{wg}/merge-orders` (`wg:read`), `POST /v1/workgroups/{wg}/merge-orders` and
  `POST /v1/workgroups/{wg}/merge-orders/{order}/end` (`org:admin`, never a session: `403 mode_needs_instruction`;
  the user's hosted orchestrator for its user, ADR-1528): the merge orders of a person, set centrally and carried out
  by the hub (ADR-1433, `orders`).

The device's part - the assignment and the report of `GET`/`POST /v1/device/pr-watch` - goes through the watch of
linked pull requests (`agent_hub.contexts.watch`).
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.keys import Principal
from agent_hub.automerge import orders, store
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.models import LinkRequest, OrderRequest, ReleaseRequest
from agent_hub.contexts.routes import EPOCH_RE, MAX_EPOCH, TAG_RE
from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def _get(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return store.release(connection, user, wg)


def _put(context: HubContext, user: UUID, wg: UUID, body: ReleaseRequest) -> dict[str, Any]:
    identity = None if body.identity_id is None else UUID(body.identity_id)
    with context.pool.connection() as connection, connection.transaction():
        return store.set_release(connection, user, wg, enabled=body.enabled, identity_id=identity, now=context.clock())


@router.get("/v1/workgroups/{wg}/auto-merge", auth="browser", right="wg:read", read_resource="workgroup.auto_merge")
async def get_auto_merge(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_get, context, user, path_id(wg))


@router.put("/v1/workgroups/{wg}/auto-merge", auth="browser", right="org:admin")
async def put_auto_merge(
    context: Context, principal: CurrentPrincipal, wg: str, body: ReleaseRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_put, context, user, path_id(wg), body)


def _link_path(wg: str, epoch: str, tag: str) -> tuple[UUID, int, str]:
    """The link a path names, as the link routes read it (`agent_hub.contexts.routes`); anything else names nothing."""
    wg_id = path_id(wg)
    if EPOCH_RE.fullmatch(epoch) is None or int(epoch) > MAX_EPOCH or TAG_RE.fullmatch(tag) is None:
        raise HubError("not_found")
    return wg_id, int(epoch), tag


def _set_link(
    context: HubContext,
    principal: Principal,
    link: tuple[UUID, int, str],
    *,
    setting: str,
    conditions: Conditions | None,
) -> dict[str, Any]:
    wg, epoch, tag = link
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        # an agent that acts as a session is a session (as for a working mode, `modes.choice.session_agent`)
        session = session_agent(connection, principal)
        return store.set_link(
            connection,
            user,
            wg,
            epoch,
            tag,
            setting=setting,
            conditions=conditions,
            now=context.clock(),
            session=session,
        )


def _orders(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return orders.list_orders(connection, user, wg)


@router.get("/v1/workgroups/{wg}/merge-orders", auth="browser", right="wg:read", read_resource="workgroup.merge_orders")
async def get_merge_orders(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_orders, context, user, path_id(wg))


def _create_order(context: HubContext, principal: Principal, wg: UUID, body: OrderRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        return orders.create(
            connection,
            user,
            wg,
            person=UUID(body.person_id),
            repo=body.repo,
            base=body.base,
            until=None if body.until is None else parse_time(body.until),
            now=context.clock(),
            session=session_agent(connection, principal),
        )


@router.post("/v1/workgroups/{wg}/merge-orders", auth="browser", right="org:admin")
async def post_merge_order(
    context: Context, principal: CurrentPrincipal, wg: str, body: OrderRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_create_order, context, principal, path_id(wg), body)


def _end_order(context: HubContext, principal: Principal, wg: UUID, order: UUID) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        return orders.end(connection, user, wg, order, now=context.clock(), session=session)


@router.post("/v1/workgroups/{wg}/merge-orders/{order}/end", auth="browser", right="org:admin")
async def post_merge_order_end(context: Context, principal: CurrentPrincipal, wg: str, order: str) -> dict[str, Any]:
    return await asyncio.to_thread(_end_order, context, principal, path_id(wg), path_id(order))


@router.put("/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge", auth="browser", right="wg:write")
async def put_link_auto_merge(
    context: Context, principal: CurrentPrincipal, wg: str, epoch: str, tag: str, *, body: LinkRequest
) -> dict[str, Any]:
    link = _link_path(wg, epoch, tag)
    # absent: the stored conditions stay (the agent tool sends none without a condition option); `{}` clears them
    conditions = None if body.conditions is None else body.conditions.conditions()
    return await asyncio.to_thread(
        functools.partial(_set_link, setting=body.setting, conditions=conditions), context, principal, link
    )
