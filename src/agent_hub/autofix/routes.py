"""Routes of auto-fix (ADR-1088 sections 2 and 7; 03-api.md section 4.6; feature `auto_fix_conflicts`):

- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix` (`wg:write`): a person switches auto-fix of one link on or
  off (`store.set_setting`); an agent whose pairing belongs to a session (`modes.choice.session_of_agent`) is refused
  `403 forbidden`: a session neither switches it on nor off.
- `POST /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/recheck` (`wg:write`): a client's fresh read found a conflict the
  kept state does not show; the link goes first in the next assignment of its watching device, which gets the hint
  `pr_watch_now` after the commit (`store.recheck`).

While the feature is off neither route exists (`agent_hub.http.routing`). The device's part - the assignment and the
report of `GET`/`POST /v1/device/pr-watch` - goes through the watch of linked pull requests
(`agent_hub.contexts.watch`).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.keys import Principal
from agent_hub.autofix import store
from agent_hub.autofix.models import RecheckRequest, SettingRequest
from agent_hub.contexts.routes import EPOCH_RE, MAX_EPOCH, TAG_RE
from agent_hub.errors import HubError
from agent_hub.features import AUTO_FIX_CONFLICTS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_of_agent
from agent_hub.sessions.effects import Effects
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def _link_path(wg: str, epoch: str, tag: str) -> tuple[UUID, int, str]:
    """The link a path names, as the link routes read it (`agent_hub.contexts.routes`); anything else names nothing."""
    wg_id = path_id(wg)
    if EPOCH_RE.fullmatch(epoch) is None or int(epoch) > MAX_EPOCH or TAG_RE.fullmatch(tag) is None:
        raise HubError("not_found")
    return wg_id, int(epoch), tag


def _set(context: HubContext, principal: Principal, link: tuple[UUID, int, str], setting: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        session = session_of_agent(connection, principal) is not None
        return store.set_setting(
            connection,
            user,
            link,
            setting=setting,
            now=context.clock(),
            session=session,
            switches=context.config.features,
        )


@router.put(
    "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix", auth="browser", right="wg:write", feature=AUTO_FIX_CONFLICTS
)
async def put_link_auto_fix(
    context: Context, principal: CurrentPrincipal, wg: str, epoch: str, tag: str, *, body: SettingRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_set, context, principal, _link_path(wg, epoch, tag), body.setting)


def _recheck(context: HubContext, user: UUID, link: tuple[UUID, int, str], effects: Effects) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return store.recheck(connection, user, link, now=context.clock(), effects=effects)


@router.post(
    "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/recheck", auth="browser", right="wg:write", feature=AUTO_FIX_CONFLICTS
)
async def post_link_recheck(
    context: Context, principal: CurrentPrincipal, wg: str, epoch: str, tag: str, *, body: RecheckRequest
) -> dict[str, Any]:
    del body  # empty: the route takes no field
    effects = Effects()
    user = cast(UUID, principal.principal_id)
    found = await asyncio.to_thread(_recheck, context, user, _link_path(wg, epoch, tag), effects)
    effects.flush()  # the hint `pr_watch_now` after the commit
    return found
