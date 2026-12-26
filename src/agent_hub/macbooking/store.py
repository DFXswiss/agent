"""The booking of a dedicated Mac and its holders (ADR-1106 sections 2 and 3; migration `20261214091252_mac_booking`).

- **One live booking per workgroup** (`pending` or `active`, the unique index `mac_booking_live`). A booking whose
  `ends_at` passed is closed first, wherever it is read (`close_passed`): `active` becomes `ended`, a `pending` one that
  never started `void`, and its open holder row ends with reason `ended`.
- **Book** (`book`): the first `mac.request` of a session of a workgroup without a live booking creates one, or a
  member books one for a session of the workgroup in the web client (`booked_by`); `pending` until the box is assigned
  (`agent_hub.macbooking.outbox`), on the session's device - the box comes from that device's stock. Its minimum period
  is `minimum_hours` (the price list in force, else the licence minimum of 24 hours,
  `agent_hub.billing.mac.LICENCE_MINIMUM_HOURS`) from now; `ends_at` is the requested duration from now, never
  before the minimum period ends. The booking keeps the longest requested duration of the requests and members that
  booked or took it (`duration_minutes`, migration `20261214170512_mac_booking_duration`), and the start counts the
  minimum period and that duration from the start (`activate`).
- **Take** (`take`): a `mac.request` of another session of the same workgroup, or a member's assignment, moves the
  booked Mac to that session - no new booking, no new minimum period, `ends_at` only extended to the request's duration
  from now. The previous holder's row ends with reason `moved`. Each assignment has the next `seq`, which the runner
  compares, so a stale order never moves the Mac back. A booking is never taken by a session of another workgroup
  (`OtherWorkgroup`): the booking is looked up by the session's own workgroup, and `take` checks it once more.
- **Release** (`release`): the holder's `mac.release` ends its row with reason `released`; the booking goes on
  without a holder until it ends.
- **A hold that holds nothing** (`end_holds`, `end_hold_of_request`, migration
  `20261225070813_mac_booking_holder_end_reasons`): the hub ends the open row when the holding session ends
  (`session_ended`), when the holder's task closes (`task_closed`) and when the `mac.request` that took it fails or
  expires (`request_failed`); the booking goes on without a holder, as after a release.
- **End** (`end`): a member ends the booking early, never before its minimum period passed (`MinimumNotPassed`); a
  member's booking still waiting for its box is cancelled at once (`cancellable`: `void`, `ended_by`, nothing charged);
  the device state names it cancelled for its minimum period (`cancelled_on_device`), so the runner releases a box it
  booked for it meanwhile at once, and the runtime of that box is charged nothing (`agent_hub.billing.mac.cancelled`).
- **Agents** (`agents`): the live sessions of the workgroup a member may give the Mac to, each with whether its device
  can carry a booking (it announced `mac.booking` and reports a stock of Macs) and whether it is the booking's device.

Every write is a new row or a change of a live row; nothing is deleted (KONZEPT E-66).

**Lock order.** Every writer of a booking takes the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`) first and
the booking's row (`live(..., lock=True)`, `by_operation`, `pending_booked`) after it: the registration of `mac.request`
and `mac.release` (`agent_hub.operations.register`, the audit lock before step 5c), the operation handler of the outbox
(`agent_hub.outbox.handlers_operation`, the audit lock before `agent_hub.macbooking.outbox`), the runtime handler that
starts a member's booking (`agent_hub.macbooking.outbox.mac_runtime`, the audit lock before `pending_booked`) and the
members' writes
(`agent_hub.macbooking.routes`, the audit lock before the row). So no two writers of a workgroup's booking wait for
each other.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.billing import mac, prices
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import MAC_BOOKING

Connection = psycopg.Connection[Any]
LIVE = ("pending", "active")
GONE = ("stopping", "stopped", "failed")
"""Session states in which a session takes no Mac."""
COLUMNS = (
    "id, org_id, wg_id, device_id, operation_id, booked_by, state, minimum_hours, created_at, started_at,"
    " minimum_until, ends_at, ended_at, ended_by, minimum_charged, duration_minutes"
)
HOLDER_COLUMNS = "id, seq, session_id, task_id, operation_id, assigned_by, assigned_at, unassigned_at, reason"
_ON_DEVICE = (
    f"SELECT {', '.join('b.' + name.strip() for name in COLUMNS.split(','))},"
    f" {', '.join('h.' + name.strip() for name in HOLDER_COLUMNS.split(','))} FROM hub.mac_booking b"
    " LEFT JOIN hub.mac_booking_holder h ON h.booking_id = b.id AND h.unassigned_at IS NULL"
    " WHERE b.device_id = %s AND b.state IN ('pending', 'active') ORDER BY b.created_at, b.id"
)
"""The live bookings of a device, each with its holder (`on_device`)."""
HOLDERS_MAX = 100
"""The most holders the members' view of a booking lists (ADR-086 section 2): the newest, the current one among
them (each assignment ends the one before it, so the open row is the newest); `holders_truncated` says that older
ones exist."""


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
    operation_id: UUID | None
    booked_by: UUID | None
    state: str
    minimum_hours: int
    created_at: datetime
    started_at: datetime | None
    minimum_until: datetime
    ends_at: datetime
    ended_at: datetime | None
    ended_by: UUID | None
    minimum_charged: bool
    duration_minutes: int | None = None
    """The longest duration a request or member that booked or took the booking asked for (None: a booking made before
    migration `20261214170512_mac_booking_duration`); the start counts it from the start (`activate`)."""


@dataclass(frozen=True)
class Holder:
    id: UUID
    seq: int
    session_id: UUID
    task_id: UUID
    operation_id: UUID | None
    assigned_by: UUID | None
    assigned_at: datetime
    unassigned_at: datetime | None
    reason: str | None


@dataclass(frozen=True)
class Session:
    """The session that books or takes the Mac: who, in which workgroup and organization, on which device."""

    id: UUID
    task_id: UUID
    wg_id: UUID
    org_id: UUID
    device_id: UUID


def _booking(row: tuple[Any, ...] | None) -> Booking | None:
    return None if row is None else Booking(*row)


def minimum_hours(connection: Connection, at: datetime) -> int:
    """The minimum period of a booking made at `at`: the price list in force then, else the licence minimum."""
    version = prices.in_force(connection, at)
    return mac.LICENCE_MINIMUM_HOURS if version is None else mac.minimum_hours(version.prices)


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


def pending_booked(connection: Connection, wg_id: UUID, device_id: UUID, *, lock: bool = True) -> Booking | None:
    """The workgroup's `pending` booking a member made on the device (no operation reports its start), its row locked
    (only after the audit lock, "Lock order") unless `lock` is False."""
    return _booking(
        connection.execute(
            f"SELECT {COLUMNS} FROM hub.mac_booking WHERE wg_id = %s AND device_id = %s AND state = 'pending'"
            f" AND operation_id IS NULL{' FOR UPDATE' if lock else ''}",
            (wg_id, device_id),
        ).fetchone()
    )


def pending_request(booking: Booking) -> bool:
    """The booking waits for the `mac.request` that created it (a member's booking has no such request): nobody else
    takes or is given it until that request ended (`agent_hub.macbooking.registration.refusal`)."""
    return booking.state == "pending" and booking.operation_id is not None


def holders(connection: Connection, booking_id: UUID, limit: int = HOLDERS_MAX) -> tuple[list[Holder], bool]:
    """The newest `limit` holders of the booking, oldest first, and whether older ones exist."""
    rows = connection.execute(
        f"SELECT {HOLDER_COLUMNS} FROM hub.mac_booking_holder WHERE booking_id = %s ORDER BY seq DESC LIMIT %s",
        (booking_id, limit + 1),
    ).fetchall()
    return [Holder(*row) for row in reversed(rows[:limit])], len(rows) > limit


def holder(connection: Connection, booking_id: UUID) -> Holder | None:
    """The session that holds the booked Mac now."""
    row = connection.execute(
        f"SELECT {HOLDER_COLUMNS} FROM hub.mac_booking_holder WHERE booking_id = %s AND unassigned_at IS NULL",
        (booking_id,),
    ).fetchone()
    return None if row is None else Holder(*row)


def holder_of_operation(connection: Connection, operation_id: UUID) -> Holder | None:
    """The holder row a `mac.request` wrote (for a repeated registration)."""
    row = connection.execute(
        f"SELECT {HOLDER_COLUMNS}, booking_id FROM hub.mac_booking_holder WHERE operation_id = %s", (operation_id,)
    ).fetchone()
    return None if row is None else Holder(*row[:-1])


def booking_of_holder(connection: Connection, holder_id: UUID) -> UUID:
    row = connection.execute("SELECT booking_id FROM hub.mac_booking_holder WHERE id = %s", (holder_id,)).fetchone()
    assert row is not None  # rows are never deleted
    return cast(UUID, row[0])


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


SESSION_ENDED = "session_ended"
TASK_CLOSED = "task_closed"
REQUEST_FAILED = "request_failed"


def end_holds(
    connection: Connection,
    *,
    sessions: list[UUID] | None = None,
    tasks: list[UUID] | None = None,
    reason: str,
    at: datetime,
) -> None:
    """End the open holds of the sessions, or of the tasks when `tasks` is given (module docstring): the holding session
    ended (`SESSION_ENDED`, `agent_hub.sessions.transitions.record_all`) or its task closed (`TASK_CLOSED`,
    `agent_hub.sessions.taskstate.close_tasks`); the booking goes on without a holder, like after a `mac.release`. One
    statement, served by the partial indexes `mac_booking_holder_open_session` and `mac_booking_holder_open_task` of
    the open holds (at most one per booking), and none while `ids` is empty; no answer is read, so a caller that sends
    its statements in a pipeline waits for none of it. Called under the audit lock ("Lock order")."""
    column, ids = ("session_id", sessions) if tasks is None else ("task_id", tasks)
    if ids:
        connection.execute(
            f"UPDATE hub.mac_booking_holder SET unassigned_at = %s, reason = %s WHERE {column} = ANY(%s::uuid[])"
            " AND unassigned_at IS NULL",
            (at, reason, ids),
        )


NEW_TO_THE_MAC = (
    "NOT EXISTS (SELECT 1 FROM hub.mac_booking_holder p WHERE p.booking_id = h.booking_id AND p.seq = h.seq - 1"
    " AND p.session_id = h.session_id AND p.reason = 'moved')"
)
"""The hold `h` a `mac.request` took did not keep the Mac with the session that held it right before (`take` moves the
Mac from a session to itself as well): the one hold the hub ends when that request fails (`end_hold_of_request`). The
previous hold is found by the unique `(booking_id, seq)`."""


def end_hold_of_request(connection: Connection, operation_id: UUID, at: datetime) -> bool:
    """End the open hold the `mac.request` `operation_id` took when that request failed or expired (`REQUEST_FAILED`,
    `agent_hub.macbooking.outbox.operation_ended`, `agent_hub.operations.jobs.void_bookings`): the box never reached
    the session. A request of the session that held the Mac already (`NEW_TO_THE_MAC`) ends nothing: the runner keeps
    that session as the holder, so the hold stays open. True when a hold ended."""
    return (
        connection.execute(
            "UPDATE hub.mac_booking_holder h SET unassigned_at = %s, reason = %s WHERE h.operation_id = %s"
            f" AND h.unassigned_at IS NULL AND {NEW_TO_THE_MAC}",
            (at, REQUEST_FAILED, operation_id),
        ).rowcount
        > 0
    )


def _assign(
    connection: Connection,
    booking: Booking,
    session: Session,
    now: datetime,
    *,
    operation: UUID | None,
    user: UUID | None,
) -> None:
    if session.wg_id != booking.wg_id:
        raise OtherWorkgroup(str(booking.id))
    row = cast(
        tuple[int],
        connection.execute(
            "SELECT COALESCE(max(seq), 0) + 1 FROM hub.mac_booking_holder WHERE booking_id = %s", (booking.id,)
        ).fetchone(),
    )
    connection.execute(
        "INSERT INTO hub.mac_booking_holder (id, booking_id, seq, session_id, task_id, operation_id, assigned_by,"
        " assigned_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            UUID(uuid7(int(now.timestamp() * 1000))),
            booking.id,
            int(row[0]),
            session.id,
            session.task_id,
            operation,
            user,
            now,
        ),
    )


def book(
    connection: Connection,
    session: Session,
    *,
    duration: timedelta,
    now: datetime,
    operation: UUID | None = None,
    user: UUID | None = None,
) -> Booking:
    """A new booking of the session's workgroup with the session as its first holder (module docstring): by the
    session's `mac.request` (`operation`) or by a member (`user`)."""
    hours = minimum_hours(connection, now)
    minimum_until = now + timedelta(hours=hours)
    booking_id = UUID(uuid7(int(now.timestamp() * 1000)))
    connection.execute(
        "INSERT INTO hub.mac_booking (id, org_id, wg_id, device_id, operation_id, booked_by, state, minimum_hours,"
        " created_at, minimum_until, ends_at, duration_minutes)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s, %s)",
        (
            booking_id,
            session.org_id,
            session.wg_id,
            session.device_id,
            operation,
            user if operation is None else None,
            hours,
            now,
            minimum_until,
            max(now + duration, minimum_until),
            _minutes(duration),
        ),
    )
    found = cast(Booking, by_id(connection, booking_id))
    _assign(connection, found, session, now, operation=operation, user=user if operation is None else None)
    return found


def take(
    connection: Connection,
    booking: Booking,
    session: Session,
    *,
    duration: timedelta,
    now: datetime,
    operation: UUID | None = None,
    user: UUID | None = None,
) -> Booking:
    """Move the booked Mac to the session, or keep it with it, and extend `ends_at` (module docstring)."""
    if session.wg_id != booking.wg_id:
        raise OtherWorkgroup(str(booking.id))
    current = holder(connection, booking.id)
    if current is not None:
        _unassign(connection, booking.id, now, "moved")
    _assign(connection, booking, session, now, operation=operation, user=user if operation is None else None)
    connection.execute(
        "UPDATE hub.mac_booking SET ends_at = GREATEST(ends_at, %s),"
        " duration_minutes = GREATEST(duration_minutes, %s) WHERE id = %s",
        (now + duration, _minutes(duration), booking.id),
    )
    return cast(Booking, by_id(connection, booking.id))


def _minutes(duration: timedelta) -> int | None:
    """The requested duration as the column keeps it; None for a member's assignment, which asks for no duration."""
    minutes = int(duration.total_seconds() // 60)
    return minutes if minutes > 0 else None


def release(connection: Connection, booking: Booking, session_id: UUID, operation: UUID, now: datetime) -> bool:
    """The holder gives the booked Mac back with the `mac.release` `operation`; False when the session does not hold
    it."""
    current = holder(connection, booking.id)
    if current is None or current.session_id != session_id:
        return False
    _unassign(connection, booking.id, now, "released", operation)
    return True


def activate(connection: Connection, booking: Booking, now: datetime) -> Booking:
    """The booking's box is assigned: the booking starts now, its minimum period with it, and the requested duration
    counts from the start (ADR-1106 section 2): `ends_at` is at least the start plus the longest requested duration
    (`duration_minutes`) and never before the end of the minimum period."""
    minimum_until = now + timedelta(hours=booking.minimum_hours)
    requested = now + timedelta(minutes=booking.duration_minutes or 0)
    ends_at = max(booking.ends_at, requested, minimum_until)
    connection.execute(
        "UPDATE hub.mac_booking SET state = 'active', started_at = %s, minimum_until = %s, ends_at = %s WHERE id = %s",
        (now, minimum_until, ends_at, booking.id),
    )
    return cast(Booking, by_id(connection, booking.id))


def void(connection: Connection, booking: Booking, now: datetime, *, user: UUID | None = None) -> None:
    """No Mac was booked: the booking's `mac.request` failed or expired, or the member `user` cancelled a booking that
    has no box yet (`end`, `ended_by`)."""
    connection.execute(
        "UPDATE hub.mac_booking SET state = 'void', ended_at = %s, ended_by = %s WHERE id = %s", (now, user, booking.id)
    )
    _unassign(connection, booking.id, now, "ended")


def charged(connection: Connection, booking_id: UUID) -> None:
    connection.execute("UPDATE hub.mac_booking SET minimum_charged = true WHERE id = %s", (booking_id,))


def cancellable(booking: Booking) -> bool:
    """A member's booking that waits for its box (`pending`, no `mac.request` created it): a member cancels it at once,
    since nothing was started or charged (`end`). A booking pending on the `mac.request` that created it is not: that
    request may be assigning the box right now (`pending_request`)."""
    return booking.state == "pending" and booking.operation_id is None


def can_end(booking: Booking | None, now: datetime) -> bool:
    """Whether a member may end the booking now (`end`): cancel it without a box, or end it once active and its minimum
    period passed."""
    if booking is None:
        return False
    return cancellable(booking) or (booking.state == "active" and now >= booking.minimum_until)


def end(connection: Connection, booking: Booking, user: UUID, now: datetime) -> Booking:
    """A member ends the booking now (module docstring): a booking without a box becomes `void` (`cancellable`), an
    active one `ended`; `MinimumNotPassed` before its minimum period passed or while its creating request runs."""
    if cancellable(booking):
        void(connection, booking, now, user=user)
        return cast(Booking, by_id(connection, booking.id))
    if not can_end(booking, now):
        raise MinimumNotPassed(str(booking.id))
    connection.execute(
        "UPDATE hub.mac_booking SET state = 'ended', ends_at = %s, ended_at = %s, ended_by = %s WHERE id = %s",
        (now, now, user, booking.id),
    )
    _unassign(connection, booking.id, now, "ended")
    return cast(Booking, by_id(connection, booking.id))


def on_device(connection: Connection, device_id: UUID, now: datetime) -> list[tuple[Booking, Holder | None]]:
    """The live bookings whose box is in the device's stock with their holders (`holder`), oldest first, in one
    statement; bookings that passed are closed first (once each: only then it is read again)."""
    found = _on_device(connection, device_id)
    passed = sorted({booking.wg_id for booking, _held in found if booking.ends_at <= now})
    if not passed:
        return found
    for wg_id in passed:
        close_passed(connection, wg_id, now)
    return _on_device(connection, device_id)


def _on_device(connection: Connection, device_id: UUID) -> list[tuple[Booking, Holder | None]]:
    width = len(fields(Booking))
    return [
        (Booking(*row[:width]), None if row[width] is None else Holder(*row[width:]))
        for row in connection.execute(_ON_DEVICE, (device_id,)).fetchall()
    ]


CANCELLED_MAX = 100
"""The most cancelled bookings the device state names to one device (`cancelled_on_device`), newest first."""


def cancelled_on_device(connection: Connection, device_id: UUID, now: datetime) -> list[Booking]:
    """The bookings a member cancelled on the device (`end` of a `cancellable` booking: `void` with `ended_by`) within
    their minimum period from the cancel, newest first, at most `CANCELLED_MAX`: the runner may have booked a box for
    one before the cancel reached it, and it would keep that box until its own minimum period passed; the device state
    names them so the runner releases the box at once (`agent_hub.macbooking.device_state`). Served by the index
    `mac_booking_device`."""
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.mac_booking WHERE device_id = %s AND state = 'void' AND ended_by IS NOT NULL"
        " AND ended_at + make_interval(hours => minimum_hours) > %s ORDER BY ended_at DESC, id LIMIT %s",
        (device_id, now, CANCELLED_MAX),
    ).fetchall()
    return [Booking(*row) for row in rows]


def device_of_live(connection: Connection, wg_id: UUID | str, now: datetime) -> str | None:
    """The device of the workgroup's live booking (read only, for the scheduler's preference)."""
    row = connection.execute(
        "SELECT device_id FROM hub.mac_booking WHERE wg_id = %s AND state IN ('pending', 'active') AND ends_at > %s",
        (wg_id, now),
    ).fetchone()
    return None if row is None else str(row[0])


def session_of(connection: Connection, session_id: UUID) -> tuple[Session, str] | None:
    """A session as a booking reads it, with its state; None for an unknown session or one without a device."""
    row = connection.execute(
        "SELECT id, task_id, wg_id, org_id, device_id, state FROM hub.session WHERE id = %s", (session_id,)
    ).fetchone()
    if row is None or row[4] is None:
        return None
    return Session(row[0], row[1], row[2], row[3], row[4]), str(row[5])


def ready_devices(connection: Connection, devices: list[UUID]) -> set[str]:
    """The devices that can carry a booking: they announced `mac.booking` and report a stock of Macs."""
    rows = connection.execute(
        "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND %s = ANY(features)"
        " AND COALESCE((capacity->>'macs_total')::int, 0) > 0",
        (devices, MAC_BOOKING),
    ).fetchall()
    return {str(row[0]) for row in rows}


def agents(connection: Connection, wg_id: UUID, booking: Booking | None) -> list[dict[str, Any]]:
    """The live sessions of the workgroup a member may give the Mac to (module docstring), newest first."""
    rows = connection.execute(
        "SELECT s.id, s.task_id, t.number, s.device_id, s.parent_session_id IS NOT NULL FROM hub.session s"
        " JOIN hub.task t ON t.id = s.task_id WHERE s.wg_id = %s AND s.device_id IS NOT NULL"
        " AND s.state <> ALL(%s) ORDER BY s.created_at DESC, s.id DESC LIMIT 200",
        (wg_id, list(GONE)),
    ).fetchall()
    ready = ready_devices(connection, [row[3] for row in rows])
    return [
        {
            "session_id": str(session),
            "task_id": str(task),
            "task_number": None if number is None else int(number),
            "subagent": bool(child),
            "device_id": str(device),
            "takes_mac": str(device) in ready if booking is None else device == booking.device_id,
        }
        for session, task, number, device, child in rows
    ]


def view(connection: Connection, booking: Booking) -> dict[str, Any]:
    """A booking as its members read it (`GET /v1/workgroups/{wg}/mac-booking`): at most `HOLDERS_MAX` holders."""
    shown, truncated = holders(connection, booking.id)
    return {
        "booking_id": str(booking.id),
        "state": booking.state,
        "device_id": str(booking.device_id),
        "booked_by": None if booking.booked_by is None else str(booking.booked_by),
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
                "assigned_by": None if found.assigned_by is None else str(found.assigned_by),
                "assigned_at": format_time(found.assigned_at),
                "unassigned_at": None if found.unassigned_at is None else format_time(found.unassigned_at),
                "reason": found.reason,
            }
            for found in shown
        ],
        "holders_truncated": truncated,
    }
