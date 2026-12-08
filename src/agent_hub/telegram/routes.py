"""Routes of the Telegram status (03-api.md sections 4.8 and 6.1; metadata only, never a token or a text).

| Route | Right |
|---|---|
| `PUT /v1/device/telegram/{owner}` | `device:session` of the newest main session of the user's hosted orchestrator |
| `GET /v1/me/telegram` | `user`: the status of the caller's bot |

The bridge of the runner that runs the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`,
also when closed) talks to Telegram and reports here what the page "Telegram" shows: the state of the bot (`unchecked`,
`ok`, `token_revoked`, `conflict`, `unreachable`, `mismatch`) and the counters of refused and blocked updates
(`agent_hub.telegram.store.report`). Only the newest main session of that orchestrator
(`agent_hub.agents.hosted.newest_main`), named as `session_id`, on its device reports; any other device or session, and
every device for a user without such a session on a device (also an unknown or malformed ID), is `403
device_not_assigned` alike (the code of the device request `telegram.link` for a device that does not serve the
channel), so the route tells no device whether a user has a hosted orchestrator. The serving device of an owner without
a `telegram_bot` record gets `404 not_found`. With `ok` the device names the `bot_id` its `getMe` confirmed and the
record (`record_id`, `record_version`) whose token it used (`400 request_invalid` with a pointer for each of them that
is missing, and for each sent with any other state); an `ok` of another record or of an older version than the stored
one is `409 version_conflict` with reason `record_outdated` (the stored version as `expected`; nothing written: the
device checks the newer version first). A `bot_id` that is not the row's is stored as the state
`mismatch` (the record's claim on its bot released, `state_at` moved, the counters kept) and answered `400
request_invalid` `/bot_id` (the owner's write named another bot than its sealed token's). The report also decides the
claim (`store.report`: `409 id_conflict` with reason `bot_in_use` when another user's claim holds the bot). A change of
the state, the claim or the reporting device is audited as `telegram.status` (state, counters and the claim afterwards;
with another reporting device also the former device and the counters it had reported, which the new device's own
counters replace; a stored mismatch with result `rejected`); so is a lower counter of the same device (a reset of its
local store), with that device and the counters it replaced; higher counters of the same device alone are stored
without a row of their own (a stranger
who writes to the bot raises `refused` on every pass), so the pipeline's windowed `request.write` is its trace
(`agent_hub.audit.generic_routes`); an unchanged report - also a repeated mismatch - writes nothing.
`GET /v1/me/telegram` answers `{"telegram": null}` without a record, else `{"telegram": {bot_id, state, state_at,
refused, blocked}}` (read audit `read.me.telegram`). The routes add no write of the hosted orchestrator's agent
(`agent_hub.agents.scope.ORCHESTRATION_WRITES`); its reads stay open as for every agent.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.agents import hosted
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.credentials.routes import MAX_SAFE_INTEGER, BotId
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
BOT_POINTER = {"pointers": ["/bot_id"]}
RecordVersion = Annotated[int, Field(strict=True, ge=1, le=MAX_SAFE_INTEGER)]
"""The version of the `telegram_bot` record whose token the device's `getMe` used (a record header's `version`)."""
CONFIRMED = ("bot_id", "record_id", "record_version")
"""The fields of a report `ok`: what the device's `getMe` confirmed, with which record version; absent otherwise."""


class StatusBody(BaseModel):
    """Body of `PUT /v1/device/telegram/{owner}`."""

    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    state: store.Reported
    refused: Counter
    blocked: Counter
    bot_id: BotId | None = None
    record_id: UUID | None = None
    record_version: RecordVersion | None = None


@router.put("/v1/device/telegram/{owner}", auth="device", right="device:session")
async def put_status(context: Context, principal: ActiveDevice, owner: str, body: StatusBody) -> dict[str, Any]:
    device, owner_id, now = device_id(principal), parse_id(owner), context.clock()
    confirming = body.state == "ok"
    # `bot_id`, `record_id` and `record_version` with `ok` and only there
    wrong = [f"/{name}" for name in CONFIRMED if confirming != (getattr(body, name) is not None)]
    if wrong:
        raise HubError("request_invalid", detail={"pointers": wrong})
    record = None if body.record_id is None or body.record_version is None else (body.record_id, body.record_version)
    found = store.Report(body.state, body.refused, body.blocked, body.bot_id, record)

    def work(connection: Any) -> bool:
        serving = None if owner_id is None else hosted.newest_main(connection, owner_id)
        if owner_id is None or serving != (body.session_id, device):
            raise HubError(NOT_SERVING)
        outcome = store.report(connection, owner_id, device, found, now)
        if outcome is None:
            raise HubError("not_found")
        if not outcome.changed:  # also a repeated mismatch: nothing written, nothing audited
            unchanged()
            return not outcome.mismatch
        if not outcome.audited:  # higher counters alone: stored, the pipeline's windowed `request.write` is their trace
            return True
        # a mismatch is stored (state `mismatch`, the claim released) and audited; the report is refused afterwards
        detail = store.audit_detail(connection, owner_id, outcome.previous)
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="device",
                actor_id=device,
                action="telegram.status",
                result="rejected" if outcome.mismatch else "ok",
                device_id=device,
                target_kind="user",
                target_id=str(owner_id),
                detail=detail,
            ),
        )
        return not outcome.mismatch

    if not await in_transaction(context, work):
        raise HubError("request_invalid", detail=BOT_POINTER)
    return {}


@router.get("/v1/me/telegram", auth="browser", right="user", read_resource="me.telegram")
async def get_status(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user: UUID = user_id(principal)
    return {"telegram": await in_transaction(context, lambda connection: store.status(connection, user))}
