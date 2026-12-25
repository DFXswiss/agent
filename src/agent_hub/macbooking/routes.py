"""Routes of the Mac booking of a workgroup (ADR-1106 section 5; 03-api.md section 4.5), only while the switch
`mac_booking` is on (ADR-906 section 11: off, the app is built without them). Every figure the web client shows comes
from here (KONZEPT E-58): the client computes none.

- `GET /v1/workgroups/{wg}/mac-booking` (`wg:read`): the workgroup's live booking (`store.view`: state, device, minimum
  period, end, whether the minimum was charged, the newest `store.HOLDERS_MAX` holders in order with
  `holders_truncated`), `null` without one; whether a member may end
  it now (`can_end`, `store.can_end`: active and its minimum period passed, or a member's booking still waiting for its
  box - the client computes nothing); the agents a member may
  give the Mac to (`store.agents`); the bounds of a booking's hours; and the prices of the list in force now
  (`mac_hour_micro_usd`, `minimum_charge_micro_usd` - for the live booking its own minimum, else the minimum of a new
  booking; both null while no price list is in force: nothing is charged then). Read-logged
  (`read.workgroup.mac_booking`).
- `POST /v1/workgroups/{wg}/mac-booking` (`wg:write`, body `{session_id, hours}`): a member books the Mac for an agent
  of the workgroup for `hours` (24 to 168; never shorter than the minimum period). `409 conflict` with `exists` while
  the workgroup has a live booking, with `no_mac` when the agent's device carries no booking (it did not announce
  `mac.booking` or reports no Mac); `400 request_invalid` at `/session_id` for a session that is not a live session of
  the workgroup. The device books a box at its next desired state (`mac_bookings`). Audited `mac_booking.book`.
- `PUT /v1/workgroups/{wg}/mac-booking/holder` (`wg:write`, body `{booking_id, session_id}`): a member gives the booked
  Mac to another agent of the workgroup at once (no new minimum, no erase; the previous agent's running jobs end).
  `409 conflict` with `other_device` for an agent on another device than the box's (the scheduler starts the
  workgroup's sessions there while the booking lives, `agent_hub.scheduler.load.inputs`), and with `booking_pending`
  while the booking waits for the `mac.request` that created it (`store.pending_request`; asked again after it). Audited
  `mac_booking.assign`, also when the agent already holds it (nothing changes then).
- `POST /v1/workgroups/{wg}/mac-booking/end` (`wg:write`, body `{booking_id}`): a member ends the live booking now;
  only once its minimum period passed (`409 conflict`, reason `minimum_not_passed`, before). A member's booking that
  still waits for its box is cancelled at once (state `void`, nothing charged; `store.cancellable`); one pending on the
  `mac.request` that created it is `409 conflict` with `booking_pending` (asked again after it). Audited
  `mac_booking.end` `{booking_id, minimum_until, cancelled}`.

The writes answer `404 not_found` for any booking ID but the workgroup's live booking, and `403 forbidden` for a member
without write access or on an archived workgroup (`rights.require` of a write).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import Field

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.billing import mac, prices
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import MAC_BOOKING
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.macbooking import store
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
BOOK = "mac_booking.book"
ASSIGN = "mac_booking.assign"
END = "mac_booking.end"
MINIMUM_NOT_PASSED = "minimum_not_passed"
EXISTS = "exists"
NO_MAC = "no_mac"
OTHER_DEVICE = "other_device"
BOOKING_PENDING = "booking_pending"
MIN_HOURS = 24
MAX_HOURS = 168
"""The longest booking a member makes at once: one week, the longest `mac.request`; a later request extends it."""


class BookRequest(Strict):
    """Body of `POST /v1/workgroups/{wg}/mac-booking`."""

    session_id: Uuid7
    hours: Annotated[int, Field(ge=MIN_HOURS, le=MAX_HOURS)]


class AssignRequest(Strict):
    """Body of `PUT /v1/workgroups/{wg}/mac-booking/holder`."""

    booking_id: Uuid7
    session_id: Uuid7


class EndRequest(Strict):
    """Body of `POST /v1/workgroups/{wg}/mac-booking/end`: the booking the member means to end."""

    booking_id: Uuid7


def _prices(connection: Any, booking: store.Booking | None, now: datetime) -> dict[str, int | None]:
    at = now if booking is None else (booking.started_at or booking.created_at)
    version = prices.in_force(connection, at)
    if version is None:
        return {"mac_hour_micro_usd": None, "minimum_charge_micro_usd": None}
    hours = mac.minimum_hours(version.prices) if booking is None else booking.minimum_hours
    return {
        "mac_hour_micro_usd": mac.mac_charge(version.prices, mac.HOUR),
        "minimum_charge_micro_usd": mac.mac_charge(version.prices, hours * mac.HOUR),
    }


def _answer(connection: Any, wg: UUID, booking: store.Booking | None, now: datetime) -> dict[str, Any]:
    return {
        "booking": None if booking is None else store.view(connection, booking),
        "can_end": store.can_end(booking, now),
        "agents": store.agents(connection, wg, booking),
        "hours": {"minimum": store.minimum_hours(connection, now), "maximum": MAX_HOURS},
        **_prices(connection, booking, now),
    }


def read(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        return _answer(connection, wg, store.live(connection, wg, now), now)


def _audit(connection: Any, action: str, user: UUID, booking: store.Booking, now: datetime, **detail: Any) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=booking.org_id,
            wg_id=booking.wg_id,
            device_id=booking.device_id,
            target_kind="workgroup",
            target_id=str(booking.wg_id),
            detail={"booking_id": str(booking.id), **detail},
        ),
    )


def _agent(connection: Any, wg: UUID, session_id: UUID) -> store.Session:
    """A live session of the workgroup, else `400 request_invalid` at `/session_id`."""
    found = store.session_of(connection, session_id)
    if found is None or found[0].wg_id != wg or found[1] in store.GONE:
        raise HubError("request_invalid", detail={"pointers": ["/session_id"]})
    return found[0]


def _locked_live(connection: Any, wg: UUID, now: datetime) -> store.Booking | None:
    """The workgroup's live booking, locked in the one lock order of the bookings: the global audit lock first, then
    the booking's row ("Lock order" of `agent_hub.macbooking.store`), as the registration of `mac.request` and the
    operation handler take them, so a member's write never waits for a `mac.request` of the workgroup that waits for
    it."""
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    return store.live(connection, wg, now, lock=True)


def book(context: HubContext, user: UUID, wg: UUID, body: BookRequest) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        if _locked_live(connection, wg, now) is not None:
            raise HubError("conflict", detail={"reason": EXISTS})
        session = _agent(connection, wg, UUID(body.session_id))
        if str(session.device_id) not in store.ready_devices(connection, [session.device_id]):
            raise HubError("conflict", detail={"reason": NO_MAC})
        booked = store.book(connection, session, duration=timedelta(hours=body.hours), now=now, user=user)
        _audit(connection, BOOK, user, booked, now, session_id=body.session_id, hours=body.hours)
        return _answer(connection, wg, booked, now)


def assign(context: HubContext, user: UUID, wg: UUID, body: AssignRequest) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        booking = _locked_live(connection, wg, now)
        if booking is None or booking.id != UUID(body.booking_id):
            raise HubError("not_found")
        session = _agent(connection, wg, UUID(body.session_id))
        if session.device_id != booking.device_id:
            raise HubError("conflict", detail={"reason": OTHER_DEVICE})
        if store.pending_request(booking):
            raise HubError("conflict", detail={"reason": BOOKING_PENDING})
        current = store.holder(connection, booking.id)
        if current is None or current.session_id != session.id:
            booking = store.take(connection, booking, session, duration=timedelta(0), now=now, user=user)
        _audit(connection, ASSIGN, user, booking, now, session_id=body.session_id)
        return _answer(connection, wg, booking, now)


def end(context: HubContext, user: UUID, wg: UUID, booking_id: UUID) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        # a member without write access or an archived workgroup `403`, an unknown workgroup `404`
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        booking = _locked_live(connection, wg, now)
        if booking is None or booking.id != booking_id:
            raise HubError("not_found")
        if store.pending_request(booking):
            raise HubError("conflict", detail={"reason": BOOKING_PENDING})
        cancelled = store.cancellable(booking)
        try:
            ended = store.end(connection, booking, user, now)
        except store.MinimumNotPassed:
            raise HubError("conflict", detail={"reason": MINIMUM_NOT_PASSED}) from None
        _audit(
            connection, END, user, booking, now, minimum_until=format_time(booking.minimum_until), cancelled=cancelled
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


@router.post("/v1/workgroups/{wg}/mac-booking", auth="browser", right="wg:write", feature=MAC_BOOKING)
async def post_mac_booking(context: Context, principal: CurrentPrincipal, wg: str, body: BookRequest) -> dict[str, Any]:
    return await asyncio.to_thread(book, context, cast(UUID, principal.principal_id), path_id(wg), body)


@router.put("/v1/workgroups/{wg}/mac-booking/holder", auth="browser", right="wg:write", feature=MAC_BOOKING)
async def put_mac_booking_holder(
    context: Context, principal: CurrentPrincipal, wg: str, body: AssignRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(assign, context, cast(UUID, principal.principal_id), path_id(wg), body)


@router.post("/v1/workgroups/{wg}/mac-booking/end", auth="browser", right="wg:write", feature=MAC_BOOKING)
async def post_mac_booking_end(
    context: Context, principal: CurrentPrincipal, wg: str, body: EndRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(end, context, user, path_id(wg), UUID(body.booking_id))
