"""U-HUB-macbooking: the one lock order of the Mac bookings ("Lock order" of `agent_hub.macbooking.store`) - the
members' writes take the global audit lock before the booking's row, as the registration of `mac.request` and the
operation handler of the outbox do, so a member's assignment or end never deadlocks with a `mac.request` of the same
workgroup (Review 2 of #1106, finding 11)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from agent_hub.audit.chain import AUDIT_LOCK
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.macbooking.test_booking import ask, member_scene, scene
from tests.platform.hub.operations.support import Ops

WAITING = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND objid = %s AND objsubid = 1"
    " AND NOT granted"
)


def under_the_audit_lock(bill: Bill, call: Callable[[], Any], booking_id: str | None) -> Any:
    """Run `call` in a thread while this test holds the audit lock: it waits for that lock, and while it waits the
    booking's row is free (no lock on it before the audit lock); its answer once the lock is let go."""
    results: dict[str, Any] = {}
    worker = threading.Thread(target=lambda: results.update(answer=call()))
    with bill.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        worker.start()
        deadline, waiting = time.monotonic() + 20, 0
        while time.monotonic() < deadline:
            [(waiting,)] = holder.execute(WAITING, (AUDIT_LOCK,)).fetchall()
            if waiting >= 1:
                break
            time.sleep(0.02)
        assert waiting >= 1, "the write waits for the audit lock"
        if booking_id is not None:
            with bill.hub.pool.connection() as probe, probe.transaction():
                free = probe.execute(
                    "SELECT id FROM hub.mac_booking WHERE id = %s FOR UPDATE NOWAIT", (booking_id,)
                ).fetchall()
            assert len(free) == 1  # NOWAIT raises on a row the waiting write locked before the audit lock
    worker.join(30)
    assert not worker.is_alive()
    return results["answer"]


def test_a_member_books_under_the_audit_lock_first(bill: Bill) -> None:
    path, session, _task = member_scene(bill)
    writer = bill.scene.writer.browser
    booked = under_the_audit_lock(bill, lambda: writer.post(path, json={"session_id": session, "hours": 24}), None)
    assert booked.status_code == 200, booked.text
    booking_id = booked.json()["booking"]["booking_id"]
    # the second booking finds the first under the same order and is refused, its row never locked first
    again = under_the_audit_lock(bill, lambda: writer.post(path, json={"session_id": session, "hours": 24}), booking_id)
    assert (again.status_code, again.json()["detail"]) == (409, {"reason": "exists"})


def test_a_member_assigns_under_the_audit_lock_first(bill: Bill) -> None:
    path, first, _task = member_scene(bill)
    _task_b, second = bill.meter.session()
    writer = bill.scene.writer.browser
    booking_id = writer.post(path, json={"session_id": first, "hours": 24}).json()["booking"]["booking_id"]
    body = {"booking_id": booking_id, "session_id": second}
    moved = under_the_audit_lock(bill, lambda: writer.put(f"{path}/holder", json=body), booking_id)
    assert moved.status_code == 200, moved.text
    assert [holder["session_id"] for holder in moved.json()["booking"]["holders"]] == [first, second]


def test_a_member_ends_under_the_audit_lock_first(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    ops.finish(operation)
    booking_id = answer["mac_booking"]["booking_id"]
    passed = bill.hub.clock() - timedelta(seconds=1)
    bill.execute("UPDATE hub.mac_booking SET minimum_until = %s WHERE id = %s", passed, booking_id)
    writer = bill.scene.writer.browser
    path = f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking/end"
    ended = under_the_audit_lock(bill, lambda: writer.post(path, json={"booking_id": booking_id}), booking_id)
    assert ended.status_code == 200, ended.text
    assert ended.json()["booking"]["state"] == "ended"


def test_a_mac_request_and_a_member_take_the_locks_in_the_same_order(bill: Bill, ops: Ops) -> None:
    """The registration of `mac.request` takes the audit lock before the booking's row as well: while the lock is held
    it waits with the row free, and its order lands after the member's write that went first."""
    path, first, _task = member_scene(bill)
    _task_b, second = bill.meter.session()
    writer = bill.scene.writer.browser
    booking_id = writer.post(path, json={"session_id": first, "hours": 24}).json()["booking"]["booking_id"]
    _operation, taken = under_the_audit_lock(bill, lambda: ask(ops, second), booking_id)
    assert (taken["mac_booking"]["booking_id"], taken["mac_booking"]["holder_seq"]) == (booking_id, 2)
