"""Routes of the wraps area (03-api.md section 4.3): `GET/POST /v1/wraps` and `GET /v1/orgs/{org}/catch-up`.

`GET /v1/wraps` lists the caller's wraps newest first (`created_at`, then the slot); `POST /v1/wraps` stores wraps under
W3 (`agent_hub.wraps.rules`) and publishes the `wraps` frame/hint `{}` to every recipient of a new wrap;
`GET /v1/orgs/{org}/catch-up` lists the slots the calling member may fill (`agent_hub.wraps.catchup`).

The caller is the cryptographic actor (`agents.identity.actor`): an own-identity agent lists its own wraps
(recipient = the agent ID), wraps as itself (`wrapped_by` = the agent ID) and gets the catch-up slots it may fill as
its user's agent, including the user's `cred` scope (ADR-082). Rights stay the user's.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub import signals
from agent_hub.agents.identity import actor, audience_of
from agent_hub.device.wraps import WRAPS_SIGNAL
from agent_hub.errors import HubError
from agent_hub.features import ORG_SUBSCRIPTIONS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.log.wraps import CRED
from agent_hub.orgs import logs, rights
from agent_hub.orgs.append import Appender
from agent_hub.orgs.routes import parse_id
from agent_hub.stream.publish import Audience, publish
from agent_hub.wraps.audit import audit_wraps
from agent_hub.wraps.catchup import catch_up
from agent_hub.wraps.rules import Stored, store_wraps, wraps_for

router = HubRouter()
KEY_SCOPES = frozenset({"org", "wg", CRED})
MAX_EPOCH = 2**31 - 1


class WrapsRequest(BaseModel):
    """Body of `POST /v1/wraps`."""

    model_config = ConfigDict(extra="forbid")
    wraps: list[dict[str, Any]] = Field(min_length=1, max_length=1000)


def _list(context: HubContext, recipient: str, scope: str | None, scope_id: str | None, epoch: int | None) -> Any:
    with context.pool.connection() as connection:
        found = wraps_for(connection, recipient, scope=scope, scope_id=scope_id, epoch=epoch)
    return sorted(found, key=lambda wrap: wrap["created_at"], reverse=True)


@router.get("/v1/wraps", auth="browser", right="user", read_resource="wraps")
async def get_wraps(
    context: Context,
    principal: CurrentPrincipal,
    scope: str | None = None,
    scope_id: str | None = None,
    epoch: str | None = None,
) -> dict[str, Any]:
    if scope is not None and scope not in KEY_SCOPES:
        raise HubError("request_invalid")
    if scope_id is not None and parse_id(scope_id) is None:
        raise HubError("request_invalid")
    number = None
    if epoch is not None:
        if not (epoch.isascii() and epoch.isdigit()) or epoch != str(int(epoch)) or not 1 <= int(epoch) <= MAX_EPOCH:
            raise HubError("request_invalid")
        number = int(epoch)
    found = await asyncio.to_thread(_list, context, actor(principal).id, scope, scope_id, number)
    return {"wraps": found}


def _store(context: HubContext, wrapper: Appender, wraps: list[dict[str, Any]]) -> tuple[Stored, list[Audience]]:
    with context.pool.connection() as connection, connection.transaction():
        now = context.clock()
        root = context.config.platform_root_key
        org_admins = context.config.features.enabled(ORG_SUBSCRIPTIONS)
        stored = store_wraps(connection, wraps, wrapper=wrapper.id, now=now, root_key=root, org_admins=org_admins)
        audit_wraps(connection, stored, actor_kind="user", actor_id=UUID(wrapper.actor_id), now=now)
        kinds = {
            str(row[0]): str(row[1])
            for row in connection.execute(
                "SELECT id, kind FROM hub.principal WHERE id = ANY(%s::uuid[])", (sorted(stored.recipients),)
            )
        }
        audiences = [audience_of(connection, item, kinds.get(item)) for item in sorted(stored.recipients)]
    return stored, audiences


@router.post("/v1/wraps", auth="browser", right="user", max_body=EVENT_BATCH_BYTES)
async def post_wraps(context: Context, principal: CurrentPrincipal, body: WrapsRequest) -> dict[str, Any]:
    stored, audiences = await asyncio.to_thread(_store, context, actor(principal), body.wraps)
    for audience in audiences:
        publish(audience, "wraps", {})
        if audience.kind == "device":
            # a device that got a key may now take a waiting task (`keys_pending`, ADR-075 section 3)
            signals.emit(WRAPS_SIGNAL, device_id=audience.id)
    return {"stored": stored.stored, "ignored": stored.ignored}


def _catch_up(context: HubContext, org_id: UUID, caller: Appender) -> list[dict[str, Any]]:
    with context.pool.connection() as connection:
        rights.require(connection, caller.actor_id, rights.ORG_MEMBER, org_id=org_id)
        org = cast(logs.OrgRow, logs.org_row(connection, org_id))  # an active member implies the org
        slots = catch_up(connection, org, caller.id, context.config.platform_root_key, owner=caller.actor_id)
    return [slot.to_json() for slot in slots]


@router.get("/v1/orgs/{org}/catch-up", auth="browser", right="org:member", read_resource="org.catch_up")
async def get_catch_up(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    org_id = parse_id(org)
    if org_id is None:
        raise HubError("not_found")
    return {"missing": await asyncio.to_thread(_catch_up, context, org_id, actor(principal))}
