"""The booking decisions of the registration of `mac.request` and `mac.release` (ADR-1106 section 3; step 5 of
`agent_hub.operations.register`).

Only while the switch `mac_booking` is on and the registering runner announced `mac.booking` (`applies`): otherwise the
registration decides as before and the runner orders a Mac per task or session (ADR-325).

- The runner names the request's duration in plaintext (`mac_booking.duration_minutes`, `MacFacts`; the hub never
  sees the parameters); without it the duration of ADR-325, 240 minutes.
- `refusal` (before the decision is written): a `mac.request` of a workgroup whose live booking holds a box of
  another device is `rejected` with `workvm_unavailable` - the box is steered by the runner of the device whose stock
  holds it, so only a session on that device can work on it. So is a `mac.request` while the workgroup's booking is
  `pending` on the `mac.request` that created it (`store.pending_request`): only that request holds a pending booking.
  When it ends the booking is `active` (the next request takes it) or `void` (the next request books anew), so a
  second session never holds a booking whose creator failed while the runner keeps its box.
- `order` (after an accepted decision is written): for `mac.request` the workgroup's live booking, taken by the session
  (`store.take`), or a new one (`store.book`): `{booking_id, ends_at, minimum_hours, holder_seq}`; for `mac.release` of
  the session that holds the booked Mac `{booking_id}` (`store.release`), else none. The answer names it as
  `mac_booking`; the runner carries it out (`agent_runner.mac.manager.Macs.request`, `.release`).
- `replayed`: a repeated registration answers the order its first registration wrote, from the stored rows.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.auth.fields import Strict
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import MAC_BOOKING as RUNNER_FEATURE
from agent_hub.device.features import announced
from agent_hub.features import MAC_BOOKING, Switches
from agent_hub.macbooking import store

Connection = psycopg.Connection[Any]
REQUEST = "mac.request"
RELEASE = "mac.release"
TYPES = frozenset({REQUEST, RELEASE})
DEFAULT_MINUTES = 240
"""The duration of a `mac.request` that names none (ADR-325 section 2)."""
ELSEWHERE = "workvm_unavailable"
"""The error code of a `mac.request` whose workgroup's booked box is in the stock of another device."""
PENDING = "workvm_unavailable"
"""The error code of a `mac.request` while the workgroup's booking waits for the `mac.request` that created it: the
request is asked again (the existing retryable code of "no Mac now"; the closed list of error codes stays as it is)."""


class MacFacts(Strict):
    """`mac_booking` of the registration of a `mac.request` (module docstring)."""

    duration_minutes: Annotated[int, Field(ge=15, le=10080)] | None = None


def applies(connection: Connection, operation_type: str, device: UUID, switches: Switches) -> bool:
    """The registration decides a booking (module docstring)."""
    return operation_type in TYPES and switches.enabled(MAC_BOOKING) and announced(connection, device, RUNNER_FEATURE)


def refusal(connection: Connection, session: store.Session, operation_type: str, now: datetime) -> str | None:
    """`workvm_unavailable` for a `mac.request` whose workgroup's booked box is in another device's stock, or whose
    workgroup's booking is still pending on the `mac.request` that created it (module docstring)."""
    if operation_type != REQUEST:
        return None
    booking = store.live(connection, session.wg_id, now, lock=True)
    if booking is None:
        return None
    if booking.device_id != session.device_id:
        return ELSEWHERE
    return PENDING if store.pending_request(booking) else None


def _request_answer(connection: Connection, booking: store.Booking, seq: int) -> dict[str, Any]:
    return {
        "booking_id": str(booking.id),
        "ends_at": format_time(booking.ends_at),
        "minimum_hours": booking.minimum_hours,
        "holder_seq": seq,
    }


def _holder_seq(connection: Connection, booking: store.Booking) -> int:
    found = store.holder(connection, booking.id)
    assert found is not None  # the request just assigned it
    return found.seq


def order(
    connection: Connection,
    operation_type: str,
    session: store.Session,
    *,
    operation: UUID,
    facts: MacFacts | None,
    now: datetime,
) -> dict[str, Any] | None:
    """The order of an accepted `mac.request` or `mac.release` (module docstring)."""
    booking = store.live(connection, session.wg_id, now, lock=True)
    if operation_type == RELEASE:
        if booking is None or not store.release(connection, booking, session.id, operation, now):
            return None
        return {"booking_id": str(booking.id)}
    minutes = DEFAULT_MINUTES if facts is None or facts.duration_minutes is None else facts.duration_minutes
    duration = timedelta(minutes=minutes)
    if booking is None:
        booked = store.book(connection, session, duration=duration, now=now, operation=operation)
    else:
        booked = store.take(connection, booking, session, operation=operation, duration=duration, now=now)
    return _request_answer(connection, booked, _holder_seq(connection, booked))


def replayed(connection: Connection, operation_type: str, operation: UUID) -> dict[str, Any] | None:
    """The order the first registration of the operation wrote (module docstring)."""
    if operation_type == RELEASE:
        released = store.released_by(connection, operation)
        return None if released is None else {"booking_id": str(released)}
    held = store.holder_of_operation(connection, operation)
    if held is None:
        return None
    found = store.by_id(connection, store.booking_of_holder(connection, held.id))
    return None if found is None else _request_answer(connection, found, held.seq)
