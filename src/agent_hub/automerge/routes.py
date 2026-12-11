"""Routes of auto-merge (ADR-695 section 10 point 1; 03-api.md sections 4.5 and 4.6):

- `GET /v1/workgroups/{wg}/auto-merge` (`wg:read`) and `PUT /v1/workgroups/{wg}/auto-merge` (`org:admin`): the
  workgroup switch and its merge account (`store.release`, `store.set_release`).
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` (`wg:write`): a person sets auto-merge of one link
  (`store.set_link`); an agent whose pairing belongs to a session (`modes.choice.session_of_agent`) may only set `off`
  without conditions (ADR-695 section 1), anything else is `403 mode_needs_instruction`.

The device's part - the assignment and the report of `GET`/`POST /v1/device/pr-watch` - goes through the watch of
linked pull requests (`agent_hub.contexts.watch`).
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.keys import Principal
from agent_hub.automerge import store
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.models import LinkRequest, ReleaseRequest
from agent_hub.contexts.routes import EPOCH_RE, MAX_EPOCH, TAG_RE
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_of_agent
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
        # an agent whose pairing belongs to a session is a session (as for a working mode, `modes.choice`)
        session = session_of_agent(connection, principal) is not None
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
