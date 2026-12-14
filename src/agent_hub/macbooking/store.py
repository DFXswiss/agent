"""The booking of a dedicated Mac and its holders (ADR-1106 sections 2 and 3; migration `20261214091252_mac_booking`).

- **One live booking per workgroup** (`pending` or `active`, the unique index `mac_booking_live`). A booking whose
  `ends_at` passed is closed first, wherever it is read (`close_passed`): `active` becomes `ended`, a `pending` one that
  never started `void`, and its open holder row ends with reason `ended`.
- **Book** (`book`): the first `mac.request` of a session of a workgroup without a live booking creates one, `pending`
  until its operation succeeded (`agent_hub.macbooking.outbox`), on the session's device - the box comes from that
  device's stock. Its minimum period is `minimum_hours` (the price list in force, else the licence minimum of 24 hours,
  `agent_hub.billing.prices.LICENCE_MINIMUM_HOURS`) from now; `ends_at` is the request's duration from now, never
  before the minimum period ends.
- **Take** (`take`): a `mac.request` of another session of the same workgroup moves the booked Mac to it - no new
  booking, no new minimum period, `ends_at` only extended to the request's duration from now. The previous holder's row
  ends with reason `moved`. A booking is never taken by a session of another workgroup (`OtherWorkgroup`): the
  booking is looked up by the session's own workgroup, and `take` checks it once more.
- **Release** (`release`): the holder's `mac.release` ends its row with reason `released`; the booking goes on
  without a holder until it ends.
- **End** (`end`): a member ends the booking early, never before its minimum period passed (`MinimumNotPassed`).

Every write is a new row or a change of a live row; nothing is deleted (KONZEPT E-66).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.billing import prices
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7

Connection = psycopg.Connection[Any]
LIVE = ("pending", "active")
COLUMNS = (
    "id, org_id, wg_id, device_id, operation_id, state, minimum_hours, created_at, started_at, minimum_until, ends_at,"
    " ended_at, ended_by, minimum_charged"
)
HOLDER_COLUMNS = "seq, session_id, task_id, operation_id, assigned_at, unassigned_at, reason"


class OtherWorkgroup(Exception):
    """A session of another workgroup than the booking's (ADR-1106 section 3: never another customer)."""


class MinimumNotPassed(Exception):
    """The minimum period of the booking has not passed yet (ADR-1106 section 2)."""


@dataclass(frozen=True)
class Booking:
    id: UUID
    org_id: UUID
    wg_id: UUID
    device_id: UUID
    operation_id: UUID
    state: str
    minimum_hours: int
    created_at: datetime
    started_at: datetime | None
    minimum_until: datetime
    ends_at: datetime
    ended_at: datetime | None
    ended_by: UUID | None
    minimum_charged: bool


@dataclass(frozen=True)
class Holder:
    seq: int
    session_id: UUID
    task_id: UUID
    operation_id: UUID
    assigned_at: datetime
    unassigned_at: datetime | None
    reason: str | None


def _booking(row: tuple[Any, ...] | None) -> Booking | None:
    return None if row is None else Booking(*row)


def minimum_hours(connection: Connection, at: datetime) -> int:
    """The minimum period of a booking made at `at`: the price list in force then, else the licence minimum."""
    version = prices.in_force(connection, at)
    return prices.LICENCE_MINIMUM_HOURS if version is None else version.prices.minimum_hours()


def close_passed(connection: Connection, wg_id: UUID, now: datetime) -> None:
    """Close the live booking of the workgroup whose `ends_at` passed (module docstring)."""
    rows = connection.execute(
        "UPDATE hub.mac_booking SET state = CASE state WHEN 'active' THEN 'ended' ELSE 'void' END, ended_at = ends_at"
        " WHERE wg_id = %s AND state IN ('pending', 'active') AND ends_at <= %s RETURNING id, ends_at",
        (wg_id, now),
    ).fetchall()
    for booking_id, ended in rows:
        _unassign(connection, booking_id, ended, "ended")


def live(connection: Connection, wg_id: UUID, now: datetime, *, lock: bool = False) -> Booking | None:
    """The live booking of the workgroup (after closing a passed one), locked with `lock`."""
    close_passed(connection, wg_id, now)
    query = f"SELECT {COLUMNS} FROM hub.mac_booking WHERE wg_id = %s AND state IN ('pending', 'active')"
    return _booking(connection.execute(query + (" FOR UPDATE" if lock else ""), (wg_id,)).fetchone())


def by_id(connection: Connection, booking_id: UUID) -> Booking | None:
    return _booking(
        connection.execute(f"SELECT {COLUMNS} FROM hub.mac_booking WHERE id = %s", (booking_id,)).fetchone()
    )


def by_operation(connection: Connection, operation_id: UUID) -> Booking | None:
    """The booking a `mac.request` created (None for one that took or extended a booking)."""
    return _booking(
        connection.execute(
            f"SELECT {COLUMNS} FROM hub.mac_booking WHERE operation_id = %s FOR UPDATE", (operation_id,)
        ).fetchone()
    )


def holders(connection: Connection, booking_id: UUID) -> list[Holder]:
    """Every holder of the booking, oldest first."""
    rows = connection.execute(
        f"SELECT {HOLDER_COLUMNS} FROM hub.mac_booking_holder WHERE booking_id = %s ORDER BY seq", (booking_id,)
    ).fetchall()
    return [Holder(*row) for row in rows]


def holder(connection: Connection, booking_id: UUID) -> Holder | None:
    """The session that holds the booked Mac now."""
    row = connection.execute(
        f"SELECT {HOLDER_COLUMNS} FROM hub.mac_booking_holder WHERE booking_id = %s AND unassigned_at IS NULL",
        (booking_id,),
    ).fetchone()
    return None if row is None else Holder(*row)


def holder_of_operation(connection: Connection, operation_id: UUID) -> tuple[UUID, int] | None:
    """The booking and holder row an operation wrote (for a repeated registration)."""
    row = connection.execute(
        "SELECT booking_id, seq FROM hub.mac_booking_holder WHERE operation_id = %s", (operation_id,)
    ).fetchone()
    return None if row is None else (cast(UUID, row[0]), int(row[1]))


def released_by(connection: Connection, operation_id: UUID) -> UUID | None:
    """The booking whose holder a `mac.release` released (for a repeated registration)."""
    row = connection.execute(
        "SELECT booking_id FROM hub.mac_booking_holder WHERE release_operation_id = %s", (operation_id,)
    ).fetchone()
    return None if row is None else cast(UUID, row[0])


def _unassign(
    connection: Connection, booking_id: UUID, at: datetime, reason: str, operation: UUID | None = None
) -> None:
    connection.execute(
        "UPDATE hub.mac_booking_holder SET unassigned_at = %s, reason = %s, release_operation_id = %s"
        " WHERE booking_id = %s AND unassigned_at IS NULL",
        (at, reason, operation, booking_id),
    )


def _assign(connection: Connection, booking: Booking, session: Session, operation: UUID, now: datetime) -> None:
    if session.wg_id != booking.wg_id:
        raise OtherWorkgroup(str(booking.id))
    row = cast(
        tuple[int],
        connection.execute(
            "SELECT COALESCE(max(seq), 0) + 1 FROM hub.mac_booking_holder WHERE booking_id = %s", (booking.id,)
        ).fetchone(),
    )
    connection.execute(
        "INSERT INTO hub.mac_booking_holder (booking_id, seq, session_id, task_id, operation_id, assigned_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (booking.id, int(row[0]), session.id, session.task_id, operation, now),
    )


@dataclass(frozen=True)
class Session:
    """The session of a registration: who asks, in which workgroup and organization, on which device."""

    id: UUID
    task_id: UUID
    wg_id: UUID
    org_id: UUID
    device_id: UUID


def book(connection: Connection, session: Session, operation: UUID, duration: timedelta, now: datetime) -> Booking:
    """A new booking of the session's workgroup with the session as its first holder (module docstring)."""
    hours = minimum_hours(connection, now)
    minimum_until = now + timedelta(hours=hours)
    booking_id = UUID(uuid7(int(now.timestamp() * 1000)))
    connection.execute(
        "INSERT INTO hub.mac_booking (id, org_id, wg_id, device_id, operation_id, state, minimum_hours, created_at,"
        " minimum_until, ends_at) VALUES (%s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s)",
        (
            booking_id,
            session.org_id,
            session.wg_id,
            session.device_id,
            operation,
            hours,
            now,
            minimum_until,
            max(now + duration, minimum_until),
        ),
    )
    found = cast(Booking, by_id(connection, booking_id))
    _assign(connection, found, session, operation, now)
    return found


def take(
    connection: Connection, booking: Booking, session: Session, *, operation: UUID, duration: timedelta, now: datetime
) -> Booking:
    """Move the booked Mac to the session, or keep it with it, and extend `ends_at` (module docstring)."""
    if session.wg_id != booking.wg_id:
        raise OtherWorkgroup(str(booking.id))
    current = holder(connection, booking.id)
    if current is not None:
        _unassign(connection, booking.id, now, "moved")
    _assign(connection, booking, session, operation, now)
    connection.execute(
        "UPDATE hub.mac_booking SET ends_at = GREATEST(ends_at, %s) WHERE id = %s", (now + duration, booking.id)
    )
    return cast(Booking, by_id(connection, booking.id))


def release(connection: Connection, booking: Booking, session_id: UUID, operation: UUID, now: datetime) -> bool:
    """The holder gives the booked Mac back with the `mac.release` `operation`; False when the session does not hold
    it."""
    current = holder(connection, booking.id)
    if current is None or current.session_id != session_id:
        return False
    _unassign(connection, booking.id, now, "released", operation)
    return True


def activate(connection: Connection, booking: Booking, now: datetime) -> Booking:
    """The booking's `mac.request` succeeded: the booking starts now, its minimum period with it."""
    minimum_until = now + timedelta(hours=booking.minimum_hours)
    connection.execute(
        "UPDATE hub.mac_booking SET state = 'active', started_at = %s, minimum_until = %s,"
        " ends_at = GREATEST(ends_at, %s) WHERE id = %s",
        (now, minimum_until, minimum_until, booking.id),
    )
    return cast(Booking, by_id(connection, booking.id))


def void(connection: Connection, booking: Booking, now: datetime) -> None:
    """The booking's `mac.request` failed or expired: no Mac was booked."""
    connection.execute("UPDATE hub.mac_booking SET state = 'void', ended_at = %s WHERE id = %s", (now, booking.id))
    _unassign(connection, booking.id, now, "ended")


def charged(connection: Connection, booking_id: UUID) -> None:
    connection.execute("UPDATE hub.mac_booking SET minimum_charged = true WHERE id = %s", (booking_id,))


def end(connection: Connection, booking: Booking, user: UUID, now: datetime) -> Booking:
    """A member ends the booking now (module docstring); `MinimumNotPassed` before its minimum period passed."""
    if booking.state != "active" or now < booking.minimum_until:
        raise MinimumNotPassed(str(booking.id))
    connection.execute(
        "UPDATE hub.mac_booking SET state = 'ended', ends_at = %s, ended_at = %s, ended_by = %s WHERE id = %s",
        (now, now, user, booking.id),
    )
    _unassign(connection, booking.id, now, "ended")
    return cast(Booking, by_id(connection, booking.id))


def on_device(connection: Connection, device_id: UUID, now: datetime) -> list[Booking]:
    """The live bookings whose box is in the device's stock, oldest first (bookings that passed are closed)."""
    passed = connection.execute(
        "SELECT DISTINCT wg_id FROM hub.mac_booking WHERE device_id = %s AND state IN ('pending', 'active')"
        " AND ends_at <= %s",
        (device_id, now),
    ).fetchall()
    for (wg_id,) in passed:
        close_passed(connection, wg_id, now)
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.mac_booking WHERE device_id = %s AND state IN ('pending', 'active')"
        " ORDER BY created_at, id",
        (device_id,),
    ).fetchall()
    return [Booking(*row) for row in rows]


def view(connection: Connection, booking: Booking) -> dict[str, Any]:
    """A booking as its members read it (`GET /v1/wgs/{wg}/mac-booking`)."""
    return {
        "booking_id": str(booking.id),
        "state": booking.state,
        "device_id": str(booking.device_id),
        "minimum_hours": booking.minimum_hours,
        "created_at": format_time(booking.created_at),
        "started_at": None if booking.started_at is None else format_time(booking.started_at),
        "minimum_until": format_time(booking.minimum_until),
        "ends_at": format_time(booking.ends_at),
        "ended_at": None if booking.ended_at is None else format_time(booking.ended_at),
        "ended_by": None if booking.ended_by is None else str(booking.ended_by),
        "minimum_charged": booking.minimum_charged,
        "holders": [
            {
                "session_id": str(found.session_id),
                "task_id": str(found.task_id),
                "assigned_at": format_time(found.assigned_at),
                "unassigned_at": None if found.unassigned_at is None else format_time(found.unassigned_at),
                "reason": found.reason,
            }
            for found in holders(connection, booking.id)
        ],
    }
