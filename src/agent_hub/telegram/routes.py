"""Routes of the Telegram status (03-api.md sections 4.8 and 6.1; metadata only, never a token or a text).

| Route | Right |
|---|---|
| `PUT /v1/device/telegram/{owner}` | `device:session` of the owner's newest hosted orchestrator's newest main session |
| `GET /v1/me/telegram` | `user`: the status of the caller's bot |

The bridge of the runner that runs the owner's hosted orchestrator talks to Telegram and reports here what the page
"Telegram" shows: the state of the bot (`unchecked`, `ok`, `token_revoked`, `conflict`, `unreachable`, `mismatch`) and
the counters of refused and blocked updates (`agent_hub.telegram.store.report`). Only the newest main session of the
owner's newest hosted orchestrator (`agent_hub.agents.hosted.newest_main`), named as `session_id`, on its device
reports: an owner without an open hosted orchestrator with such a session on a device (also an unknown or malformed ID)
is `404 not_found`, another device or another session `403 device_not_assigned` (the code of the device request
`telegram.link` for a device that does not serve the channel), an owner without a `telegram_bot` record
`404 not_found`. The report also decides the record's claim on its bot (`store.report`: `409 id_conflict` with reason
`bot_in_use` when another user's claim holds the bot). A change is audited as `telegram.status` (state and counters);
an unchanged report writes nothing. `GET /v1/me/telegram` answers `{"telegram": null}` without a record, else
`{"telegram": {bot_id, state, state_at, refused, blocked}}` (read audit `read.me.telegram`). The routes add no write of
the hosted orchestrator's agent (`agent_hub.agents.scope.ORCHESTRATION_WRITES`); its reads stay open as for every agent.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.agents import hosted
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.platform.routes import in_transaction
from agent_hub.telegram import store

router = HubRouter()
Counter = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
NOT_SERVING = "device_not_assigned"
"""The refusal of a device or session that does not serve the owner's Telegram channel (also of `telegram.link`)."""


class StatusBody(BaseModel):
    """Body of `PUT /v1/device/telegram/{owner}`."""

    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    state: store.Reported
    refused: Counter
    blocked: Counter


@router.put("/v1/device/telegram/{owner}", auth="device", right="device:session")
async def put_status(context: Context, principal: ActiveDevice, owner: str, body: StatusBody) -> dict[str, Any]:
    device, owner_id, now = device_id(principal), parse_id(owner), context.clock()
    found = store.Report(body.state, body.refused, body.blocked)

    def work(connection: Any) -> None:
        serving = None if owner_id is None else hosted.newest_main(connection, owner_id)
        if owner_id is None or serving is None or serving[1] is None:
            raise HubError("not_found")
        if serving != (body.session_id, device):
            raise HubError(NOT_SERVING)
        changed = store.report(connection, owner_id, device, found, now)
        if changed is None:
            raise HubError("not_found")
        if not changed:
            unchanged()
            return
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="device",
                actor_id=device,
                action="telegram.status",
                result="ok",
                device_id=device,
                target_kind="user",
                target_id=str(owner_id),
                detail={"state": found.state, "refused": found.refused, "blocked": found.blocked},
            ),
        )

    await in_transaction(context, work)
    return {}


@router.get("/v1/me/telegram", auth="browser", right="user", read_resource="me.telegram")
async def get_status(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user: UUID = user_id(principal)
    return {"telegram": await in_transaction(context, lambda connection: store.status(connection, user))}
