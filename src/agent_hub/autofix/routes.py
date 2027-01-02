"""Routes of auto-fix (ADR-1088 sections 6, 7 and 13; 03-api.md sections 4.6 and 6.1; feature `auto_fix_conflicts`):

- `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<n>` (`org:member`, repeated 1 to 50 times): each named pull
  request's `auto_fix`, null for one the hub's central state does not hold (`store.by_ref`). Clients name a pull
  request by repository and number, which they hold in the clear; the hub holds the central state in the clear
  (ADR-1137), so no link is mapped.
- `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` (`wg:write` on the workgroup of the pull request's
  newest task link, or `org:admin` while that workgroup is not archived; `org:admin` alone for one no task is linked
  to yet): a person switches auto-fix of one pull request on or off (`setting.set_setting`); an agent that acts as a
  session (`modes.choice.session_agent`) is refused `403 forbidden`; the user's hosted orchestrator switches it for
  its user (ADR-1528).
- `GET /v1/device/fix-orders` and `POST /v1/device/fix-orders/{id}` (`device:wg`): the hand-over of the hub's orders to
  the device of the responsible task's newest main session (`delivery`).

While the feature is off no route exists (`agent_hub.http.routing`).
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub import repo_names
from agent_hub.auth.keys import Principal
from agent_hub.device.keys import ActiveDevice
from agent_hub.errors import HubError
from agent_hub.features import AUTO_FIX_CONFLICTS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.orgs import rights
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
from agent_hub.sessions.effects import Effects
from agent_hub.workgroups.routes import path_id

from . import delivery, setting, store
from .models import OutcomeRequest, SettingRequest

router = HubRouter()
PULLS_MAX = 50
REF = re.compile(rf"({OWNER_RE.pattern}/{NAME_RE.pattern})#({NUMBER_RE.pattern})")
"""`owner/name#n`, with the path patterns of the core pull requests' routes (`agent_hub.pulls.routes`)."""


def _number(value: str) -> int:
    if not NUMBER_RE.fullmatch(value) or int(value) > NUMBER_MAX:
        raise HubError("not_found")
    return int(value)


def refs(pulls: list[str] | None) -> list[tuple[str, int]]:
    """The `pull` parameters as `(owner/name in lower case, number)`; `400 request_invalid` at `/pull` otherwise."""
    if not pulls or len(pulls) > PULLS_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/pull"]})
    found = []
    for value in pulls:
        matched = REF.fullmatch(value)
        if matched is None or int(matched.group(2)) > NUMBER_MAX:
            raise HubError("request_invalid", detail={"pointers": ["/pull"]})
        found.append((repo_names.present(matched.group(1)), int(matched.group(2))))
    return found


def _read(context: HubContext, principal: Principal, org: UUID, wanted: list[tuple[str, int]]) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, cast(UUID, principal.principal_id), rights.ORG_MEMBER, org_id=org)
        shown = store.by_ref(connection, org, wanted)
    return {"items": [{"pull": f"{repo}#{number}", "auto_fix": shown[(repo, number)]} for repo, number in wanted]}


@router.get(
    "/v1/orgs/{org}/pulls/auto-fix",
    auth="browser",
    right="org:member",
    read_resource="org.pulls_auto_fix",
    feature=AUTO_FIX_CONFLICTS,
)
async def get_pulls_auto_fix(
    context: Context, principal: CurrentPrincipal, org: str, *, pull: Annotated[list[str] | None, Query()] = None
) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, principal, path_id(org), refs(pull))


def _set(context: HubContext, principal: Principal, org: UUID, ref: tuple[str, int], value: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        return setting.set_setting(
            connection,
            user,
            org,
            ref,
            setting=value,
            now=context.clock(),
            session=session,
            switches=context.config.features,
        )


@router.put(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix",
    auth="browser",
    right=("wg:write", "org:admin"),
    feature=AUTO_FIX_CONFLICTS,
)
async def put_pull_auto_fix(
    context: Context, principal: CurrentPrincipal, org: str, *, owner: str, name: str, number: str, body: SettingRequest
) -> dict[str, Any]:
    if not OWNER_RE.fullmatch(owner) or not NAME_RE.fullmatch(name):
        raise HubError("not_found")
    ref = (repo_names.present(f"{owner}/{name}"), _number(number))
    return await asyncio.to_thread(_set, context, principal, path_id(org), ref, body.setting)


@router.get(
    "/v1/device/fix-orders",
    auth="device",
    right="device:wg",
    read_resource="device.fix_orders",
    feature=AUTO_FIX_CONFLICTS,
)
async def get_fix_orders(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import this package

    return await _device_work(context, principal, delivery.fix_orders, read=True)


@router.post("/v1/device/fix-orders/{id}", auth="device", right="device:wg", feature=AUTO_FIX_CONFLICTS)
async def post_fix_order(context: Context, principal: ActiveDevice, id: str, body: OutcomeRequest) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import this package

    order_id, now, effects = path_id(id), context.clock(), Effects()
    switches = context.config.features
    answer, events = await _device_work(
        context,
        principal,
        lambda connection, view, device: delivery.outcome(
            connection, view, device, order_id, body, now=now, switches=switches, effects=effects
        ),
    )
    effects.flush()
    for event in events:
        store.count(event)
    return answer
