"""Outbox extension of the Mac bookings (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-1106 sections 2 and 4).

`operation_transition` (after the base handler stored the transition): when the item ends the `mac.request` that
created a `pending` booking,

- `succeeded`: the booking starts at this push's time (`store.activate`: its minimum period from now), and its minimum
  charge is booked (`charge_minimum`): `minimum_hours` Mac hours (`prices.mac_charge`, the Mac hour derived from the
  package price) on the booking's organization and workgroup, with the session and task of the request, at the start,
  under the price list in force then - only for a platform device and only while a price list is in force, the gating
  of every charge (`agent_hub.billing.outbox`); otherwise nothing, and nothing later either;
- `failed` or `expired`: no Mac was booked, the booking is `void`.

Every other item, and an item of an operation that created no booking, changes nothing. A repeated item finds the
booking no longer `pending` and changes nothing either.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from agent_hub.billing import outbox as billing
from agent_hub.billing import prices
from agent_hub.macbooking import store
from agent_hub.operations.steps import FINISHED_STATES
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import OperationTransitionBody


def charge_minimum(item: ItemContext, booking: store.Booking, started: datetime) -> bool:
    """Book the minimum charge of the booking that started at `started` (module docstring); True when it was
    booked."""
    if not billing.platform_device(item):
        return False
    version = prices.in_force(item.connection, started)
    if version is None:
        return False
    task, session, person = cast(
        tuple[UUID, UUID, UUID | None],
        item.connection.execute(
            "SELECT task_id, session_id, triggered_by FROM hub.operation WHERE id = %s", (booking.operation_id,)
        ).fetchone(),
    )
    runtime_ms = booking.minimum_hours * prices.HOUR
    billing.book(
        item,
        (booking.org_id, booking.wg_id, task, session),
        kind="runtime",
        at=started,
        amount=prices.mac_charge(version.prices, runtime_ms),
        version=version.version,
        quantity={
            "runtime_ms": runtime_ms,
            "vm_kind": "mac",
            "size": "mac",
            "booking_id": str(booking.id),
            "minimum": True,
        },
        count=runtime_ms,
        triggered_by=None if person is None else str(person),
    )
    store.charged(item.connection, booking.id)
    return True


def operation_ended(item: ItemContext, body: OperationTransitionBody) -> None:
    """Start or void the booking of the ended `mac.request` (module docstring)."""
    if body.state not in FINISHED_STATES:
        return
    booking = store.by_operation(item.connection, UUID(body.operation_id))
    if booking is None or booking.state != "pending":
        return
    if body.state != "succeeded":
        store.void(item.connection, booking, item.now)
        return
    charge_minimum(item, store.activate(item.connection, booking, item.now), item.now)


HANDLERS: Mapping[str, Handler] = {"operation_transition": operation_ended}
