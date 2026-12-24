"""Outbox extensions of the Mac bookings (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-1106 sections 2 and 4).

A booking starts when its box is assigned, and its minimum charge is booked then (`charge_minimum`): `minimum_hours` Mac
hours (`agent_hub.billing.mac.mac_charge`, the Mac hour derived from the package price) on the booking's organization
and workgroup, at the start, under the price list in force then - only for a platform device and only while a price
list is in force, the gating of every charge (`agent_hub.billing.outbox`); otherwise nothing, and nothing later either.

- `operation_transition` (after the base handler stored the transition): the item ends the `mac.request` that created
  a `pending` booking - `succeeded`: the booking starts at this push's time, with the request's session and task;
  `failed` or `expired`: no Mac was booked, the booking is `void`.
- `runtime` (after the base handler checked the item, and after its charge, which follows the event phase of the push
  like this start, `ItemContext.after_events`): a member's booking (`booked_by`, no operation) has
  no operation that reports its start; the first runtime item of a dedicated Mac (`vm_kind` `mac`) of a session of the
  workgroup from the booking's device starts it, at the item's `from` (never before the booking was made), with the
  item's session and task. Its charge is part 1 of the item (part 0 is the item's own runtime charge).

Every other item changes nothing; a repeated item finds the booking no longer `pending` and changes nothing either.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from functools import partial
from typing import cast
from uuid import UUID

from agent_hub.billing import mac, prices
from agent_hub.billing import outbox as billing
from agent_hub.crypto.encoding import parse_time
from agent_hub.macbooking import store
from agent_hub.operations.steps import FINISHED_STATES
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import OperationTransitionBody, RuntimeBody


def charge_minimum(
    item: ItemContext,
    booking: store.Booking,
    started: datetime,
    by: tuple[UUID, UUID, str | None],
    *,
    part: int = 0,
) -> bool:
    """Book the minimum charge of the booking that started at `started` (module docstring), with the task, session
    and person `by`; True when it was booked."""
    if not billing.platform_device(item):
        return False
    version = prices.in_force(item.connection, started)
    if version is None:
        return False
    task, session, person = by
    runtime_ms = booking.minimum_hours * mac.HOUR
    billing.book(
        item,
        (booking.org_id, booking.wg_id, task, session),
        kind="runtime",
        at=started,
        amount=mac.mac_charge(version.prices, runtime_ms),
        version=version.version,
        quantity={
            "runtime_ms": runtime_ms,
            "vm_kind": "mac",
            "size": "mac",
            "booking_id": str(booking.id),
            "minimum": True,
        },
        count=runtime_ms,
        part=part,
        triggered_by=person,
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
    task, session, person = cast(
        tuple[UUID, UUID, UUID | None],
        item.connection.execute(
            "SELECT task_id, session_id, triggered_by FROM hub.operation WHERE id = %s", (booking.operation_id,)
        ).fetchone(),
    )
    started = store.activate(item.connection, booking, item.now)
    charge_minimum(item, started, item.now, (task, session, None if person is None else str(person)))


def mac_runtime(item: ItemContext, body: RuntimeBody) -> None:
    """Start a member's booking with the first runtime of its Mac (module docstring). An item no session bore (a
    dedicated Mac between tasks, `bearer_kind` `mac`, ADR-1085 D15) starts no booking: the booking starts with an
    agent's runtime, and the base handler records such an item as unheld consumption. The booking and its minimum
    charge follow the event phase of the push, as the item's own charge does (`ItemContext.after_events`, ADR-1191)."""
    if body.vm_kind != "mac" or body.bearer_kind != "session":
        return
    item.after_events.append(partial(start_booking, item, body))


def start_booking(item: ItemContext, body: RuntimeBody) -> None:
    """The start of a member's booking by a session's Mac runtime item (`mac_runtime`)."""
    row = item.connection.execute("SELECT wg_id, task_id FROM hub.session WHERE id = %s", (body.session_id,)).fetchone()
    assert row is not None  # the base handler checked the session
    booking = store.pending_booked(item.connection, row[0], item.device)
    if booking is None:
        return
    at = max(min(parse_time(body.from_), item.now), booking.created_at)
    started = store.activate(item.connection, booking, at)
    person = None if booking.booked_by is None else str(booking.booked_by)
    charge_minimum(item, started, at, (row[1], UUID(body.session_id), person), part=1)


HANDLERS: Mapping[str, Handler] = {"operation_transition": operation_ended, "runtime": mac_runtime}
