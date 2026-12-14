"""Routes of the Mac booking of a workgroup (ADR-1106 section 5; 03-api.md section 4.5), only while the switch
`mac_booking` is on (ADR-906 section 11: off, the app is built without them).

- `GET /v1/workgroups/{wg}/mac-booking` (`wg:read`): the workgroup's live booking (`store.view`: state, device, minimum
  period, end, whether the minimum was charged, every holder in order), `null` without one. Read-logged
  (`read.workgroup.mac_booking`).
- `POST /v1/workgroups/{wg}/mac-booking/end` (`wg:write`, body `{booking_id}`): a member ends the live booking now;
  only once its minimum period passed (`409 conflict`, reason `minimum_not_passed`, before), only the live booking of
  that workgroup (`404 not_found` for any other ID), never by a member without write access nor on an archived
  workgroup (`403 forbidden`, `rights.require` of a write; an unknown workgroup `404`). The booking's
  device ends the Mac at its next desired state (`mac_bookings`) and erases the box. Audited `mac_booking.end`
  `{booking_id, minimum_until}`.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import MAC_BOOKING
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.macbooking import store
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
END = "mac_booking.end"
MINIMUM_NOT_PASSED = "minimum_not_passed"


class EndRequest(Strict):
    """Body of `POST /v1/workgroups/{wg}/mac-booking/end`: the booking the member means to end."""

    booking_id: Uuid7


def read(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        booking = store.live(connection, wg, context.clock())
        return {"booking": None if booking is None else store.view(connection, booking)}


def end(context: HubContext, user: UUID, wg: UUID, booking_id: UUID) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        # a member without write access or an archived workgroup `403`, an unknown workgroup `404`
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        booking = store.live(connection, wg, now, lock=True)
        if booking is None or booking.id != booking_id:
            raise HubError("not_found")
        try:
            ended = store.end(connection, booking, user, now)
        except store.MinimumNotPassed:
            raise HubError("conflict", detail={"reason": MINIMUM_NOT_PASSED}) from None
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action=END,
                result="ok",
                org_id=booking.org_id,
                wg_id=wg,
                device_id=booking.device_id,
                target_kind="workgroup",
                target_id=str(wg),
                detail={"booking_id": str(booking.id), "minimum_until": format_time(booking.minimum_until)},
            ),
        )
        return {"booking": store.view(connection, ended)}


@router.get(
    "/v1/workgroups/{wg}/mac-booking",
    auth="browser",
    right="wg:read",
    read_resource="workgroup.mac_booking",
    feature=MAC_BOOKING,
)
async def get_mac_booking(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    return await asyncio.to_thread(read, context, cast(UUID, principal.principal_id), path_id(wg))


@router.post("/v1/workgroups/{wg}/mac-booking/end", auth="browser", right="wg:write", feature=MAC_BOOKING)
async def post_mac_booking_end(
    context: Context, principal: CurrentPrincipal, wg: str, body: EndRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(end, context, user, path_id(wg), UUID(body.booking_id))
