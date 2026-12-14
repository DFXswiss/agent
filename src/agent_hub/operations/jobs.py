"""The expiry job of the operations area (03-api.md section 12, ADR-027 section 4 `<area>/jobs.py:JOBS`).

`operations.expire` runs every `INTERVAL_SECONDS` and ends operations that cannot finish any more:

- `received` for `RECEIVED_LIMIT` (10 min after the session's request time, `created_at`) - `expired` with
  `hub_unreachable` (a registration is decided in its own transaction, so this is a safety net);
- `accepted` for `ACCEPTED_LIMIT` (30 min after the decision) without `executing` - `expired` with `timeout`.

Each expiry writes the operation row (`finished_at`), a transition (`by_id` NULL = the hub), releases the dedupe slot,
writes the audit row `operation.expired` (actor: the hub), refreshes the task's attention record
(`agent_hub.attention.store`, ADR-076) and, after the commit, sends the `operation` frame and the
signal `operation.finished`. An expired `mac.request` that created a booking still `pending` voids it (ADR-1106: no Mac
was booked), in a transaction of its own after the expiry's, so the workgroup can book anew at once and is not blocked
until the booking's end (`agent_hub.macbooking.outbox` does the same for a request the runner ends). A later `operation_transition` of the runner for such an operation is answered by the
outbox's state rules (`expired` again changes nothing; any other step is refused as `rejected`).

The job takes the global audit lock **before** it locks operation rows and skips operation rows another transaction
holds (`FOR UPDATE SKIP LOCKED`), so it never waits for an operation row. The slot of an operation it locked can only
be held by a transaction that holds the audit lock (a registration claiming the slot) or that operation's row (the
outbox base handler), so the job never waits in a cycle. At most `BATCH` operations expire per transaction; the job
repeats until none is left.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.attention import store as attention
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.jobs import Job
from agent_hub.macbooking import registration as mac_registration
from agent_hub.macbooking import store as mac_store
from agent_hub.operations import dedupe
from agent_hub.operations.steps import FINISHED_SIGNAL, OperationRef, add_transition, audit_step
from agent_hub.outbox.handlers_operation import operation_row
from agent_hub.sessions.effects import Effects

INTERVAL_SECONDS = 30.0
RECEIVED_LIMIT = timedelta(minutes=10)
ACCEPTED_LIMIT = timedelta(minutes=30)
BATCH = 100
CODES = {"received": "hub_unreachable", "accepted": "timeout"}


def _void_bookings(context: Any, requests: list[UUID], now: datetime) -> None:
    """Void the pending booking each expired `mac.request` created (module docstring), each in its own transaction
    after the expiry's: a booking row is locked only without the audit lock, as the booking routes lock it before."""
    for operation in requests:
        with context.pool.connection() as connection, connection.transaction():
            booking = mac_store.by_operation(connection, operation)
            if booking is not None and booking.state == "pending":
                mac_store.void(connection, booking, now)


def _expire_batch(context: Any) -> int:
    now = context.clock()
    effects = Effects()
    requests: list[UUID] = []
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        found = connection.execute(
            "SELECT id, org_id, wg_id, task_id, session_id, device_id, type, state, github_identity, triggered_by"
            " FROM hub.operation"
            " WHERE (state = 'received' AND created_at <= %s) OR (state = 'accepted' AND decided_at <= %s)"
            " ORDER BY created_at, id LIMIT %s FOR UPDATE SKIP LOCKED",
            (now - RECEIVED_LIMIT, now - ACCEPTED_LIMIT, BATCH),
        ).fetchall()
        for row in found:
            ref = replace(OperationRef(*row[:7]), github_identity=row[8], triggered_by=row[9])
            code = CODES[row[7]]
            connection.execute(
                "UPDATE hub.operation SET state = 'expired', error_code = %s, finished_at = %s WHERE id = %s",
                (code, now, ref.id),
            )
            add_transition(connection, ref.id, "expired", code, at=now, by_id=None)
            dedupe.release(connection, ref.id)
            if ref.type == mac_registration.REQUEST:
                requests.append(ref.id)
            audit_step(connection, ref, "expired", now, actor_kind="hub", actor_id=None, error_code=code)
            effects.org_frame(ref.org_id, "operation", operation_row(connection, ref.id))
            attention.refresh(connection, ref.task_id, now, effects)
            effects.signal(
                FINISHED_SIGNAL,
                operation_id=ref.id,
                session_id=ref.session_id,
                task_id=ref.task_id,
                org_id=ref.org_id,
                state="expired",
            )
    _void_bookings(context, requests, now)
    effects.flush()
    return len(found)


def expire(context: Any) -> int:
    """Expire every overdue operation (module docstring); how many expired."""
    total = 0
    while True:
        count = _expire_batch(context)
        total += count
        if count < BATCH:
            return total


JOBS = (Job("operations.expire", INTERVAL_SECONDS, expire, initial_delay_seconds=30.0),)
