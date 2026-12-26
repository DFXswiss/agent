"""U-HUB-macbooking: the hub ends a hold of a booked Mac that holds nothing (ADR-1106 section 3, migration
`20261225070813_mac_booking_holder_end_reasons`) - when the holding session ends (`session_ended`), when its task
closes (`task_closed`) and when the `mac.request` that took the booking fails on the runner or expires at the hub
(`request_failed`); the row is never deleted, the booking goes on without a holder, and the members' view and the
device state show none (Review 2 of #1106, finding 13)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.macbooking import store
from agent_hub.operations import jobs
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.macbooking.test_booking import ask, holders, scene
from tests.platform.hub.operations.support import Ops


def booked(bill: Bill, ops: Ops) -> tuple[str, str, str]:
    """An active booking held by a session; its task, the session and the booking."""
    scene(bill)
    task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    ops.finish(operation)
    return task, session, answer["mac_booking"]["booking_id"]


def view(bill: Bill) -> dict[str, Any]:
    found = bill.scene.writer.browser.get(f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking")
    assert found.status_code == 200, found.text
    return dict(found.json())


def push_transition(bill: Bill, session: str, state: str, reason: str | None = None) -> None:
    outbox = bill.meter.outbox
    seq = outbox.position() + 1
    assert outbox.statuses(outbox.transition(seq, session, state, reason)) == [(seq, "ok", None)]


def test_the_end_of_the_holding_session_ends_its_hold(bill: Bill, ops: Ops) -> None:
    _task, session, booking_id = booked(bill, ops)
    # a transition that does not end the session keeps the hold
    push_transition(bill, session, "idle")
    assert holders(bill) == [(1, session, True, None)]
    push_transition(bill, session, "failed", "agent_exited")
    assert holders(bill) == [(1, session, False, store.SESSION_ENDED)]
    found = view(bill)["booking"]
    assert (found["booking_id"], found["state"]) == (booking_id, "active")
    assert (found["holders"][0]["reason"], found["holders"][0]["unassigned_at"] is not None) == ("session_ended", True)
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert (listed["holder_session_id"], listed["holder_seq"]) == (None, None)


def test_the_close_of_the_holders_task_ends_its_hold(bill: Bill, ops: Ops) -> None:
    task, session, _booking_id = booked(bill, ops)
    # another task's hold of another booking stays (a booking of another workgroup on the same device)
    other_task, other_session = bill.meter.session()
    closed = bill.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert holders(bill) == [(1, session, False, store.TASK_CLOSED)]
    assert view(bill)["booking"]["state"] == "active"
    # the workgroup's next request takes the booking again with the next number
    again, taken = ask(ops, other_session)
    ops.finish(again)
    assert taken["mac_booking"]["holder_seq"] == 2
    assert holders(bill)[-1] == (2, other_session, True, None)
    assert other_task != task


def test_a_failed_request_that_took_the_booking_ends_its_hold(bill: Bill, ops: Ops) -> None:
    _task, first, booking_id = booked(bill, ops)
    _task_b, second = bill.meter.session()
    taking, taken = ask(ops, second)
    assert taken["mac_booking"]["booking_id"] == booking_id
    assert holders(bill) == [(1, first, False, "moved"), (2, second, True, None)]
    ops.finish(taking, "failed")
    assert holders(bill) == [(1, first, False, "moved"), (2, second, False, store.REQUEST_FAILED)]
    assert view(bill)["booking"]["state"] == "active"


def test_a_failed_request_of_the_holder_itself_keeps_its_hold(bill: Bill, ops: Ops) -> None:
    """The session that holds the Mac asks again: the hub writes a new hold row for it (the old one ends `moved`), and
    when that request fails the runner keeps the session as the holder, so the hub keeps the hold as well (Review 2 of
    #2761)."""
    _task, first, _booking_id = booked(bill, ops)
    again, taken = ask(ops, first)
    assert taken["mac_booking"]["holder_seq"] == 2
    assert holders(bill) == [(1, first, False, "moved"), (2, first, True, None)]
    ops.finish(again, "failed")
    assert holders(bill) == [(1, first, False, "moved"), (2, first, True, None)]
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert listed["holder_session_id"] == first


def test_an_expired_request_of_the_holder_itself_keeps_its_hold(
    bill: Bill, ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, first, _booking_id = booked(bill, ops)
    ask(ops, first)
    assert holders(bill)[-1] == (2, first, True, None)
    bill.hub.clock.advance(30 * 60)
    monkeypatch.setattr(jobs, "BATCH", 1)  # the kept hold is never read again: the sweep ends
    assert jobs.expire(ops.hub.app.state.hub) == 1
    assert holders(bill) == [(1, first, False, "moved"), (2, first, True, None)]
    assert jobs.void_bookings(ops.hub.app.state.hub) == 0


def test_a_succeeded_request_keeps_its_hold(bill: Bill, ops: Ops) -> None:
    _task, first, _booking_id = booked(bill, ops)
    assert holders(bill) == [(1, first, True, None)]


def test_a_request_the_hub_expires_ends_its_hold(bill: Bill, ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, first, _booking_id = booked(bill, ops)
    _task_b, second = bill.meter.session()
    ask(ops, second)
    assert holders(bill)[-1] == (2, second, True, None)
    bill.hub.clock.advance(30 * 60)  # accepted, never executing: the hub expires it
    monkeypatch.setattr(jobs, "BATCH", 1)  # one hold fills the batch: the sweep repeats until none is left
    assert jobs.expire(ops.hub.app.state.hub) == 1
    assert holders(bill) == [(1, first, False, "moved"), (2, second, False, store.REQUEST_FAILED)]
    assert jobs.void_bookings(ops.hub.app.state.hub) == 0
    assert view(bill)["booking"]["state"] == "active"


def test_end_holds_without_sessions_writes_nothing(bill: Bill, ops: Ops) -> None:
    _task, session, _booking_id = booked(bill, ops)
    now = bill.hub.clock()
    with bill.hub.pool.connection() as connection, connection.transaction():
        store.end_holds(connection, sessions=[], reason=store.SESSION_ENDED, at=now)
        store.end_holds(connection, tasks=[], reason=store.TASK_CLOSED, at=now)
        assert store.end_hold_of_request(connection, UUID(int=1), now + timedelta(seconds=1)) is False
    assert holders(bill) == [(1, session, True, None)]
