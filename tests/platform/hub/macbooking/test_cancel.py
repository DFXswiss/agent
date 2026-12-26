"""U-HUB-macbooking: a member cancels the workgroup's booking that still waits for its box (ADR-1106 section 2,
`agent_hub.macbooking.store.cancellable`) - `POST .../mac-booking/end` voids a member's `pending` booking at once with
`ended_by`, nothing charged, `can_end` true for it; a booking pending on the `mac.request` that created it is refused
`booking_pending` while that request runs (Review 2 of #1106, finding 14)."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.macbooking import store
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.macbooking.test_booking import ask, bookings, charges, holders, member_scene, scene
from tests.platform.hub.operations.support import Ops


def test_a_member_cancels_a_booking_without_a_box(bill: Bill) -> None:
    path, session, _task = member_scene(bill)
    writer = bill.scene.writer.browser
    booked = writer.post(path, json={"session_id": session, "hours": 24})
    assert booked.status_code == 200, booked.text
    booking_id = booked.json()["booking"]["booking_id"]
    # the booking waits for its box: a member may cancel it now
    assert (booked.json()["booking"]["state"], booked.json()["can_end"]) == ("pending", True)
    assert writer.get(path).json()["can_end"] is True
    # a member without write access may not
    assert bill.scene.reader.browser.post(f"{path}/end", json={"booking_id": booking_id}).status_code == 403
    cancelled = writer.post(f"{path}/end", json={"booking_id": booking_id})
    assert cancelled.status_code == 200, cancelled.text
    answer = cancelled.json()["booking"]
    assert (answer["state"], answer["ended_by"], answer["ended_at"] is not None) == ("void", bill.scene.writer.id, True)
    assert bookings(bill) == [("void", 24, False, False, UUID(bill.scene.writer.id))]
    assert holders(bill) == [(1, session, False, "ended")]
    assert charges(bill) == []
    [(detail,)] = bill.rows("SELECT detail FROM hub.audit WHERE action = 'mac_booking.end'")
    assert (detail["booking_id"], detail["cancelled"]) == (booking_id, True)
    # the device books no box for it any more (it is named cancelled, without a holder: a box the device booked for
    # it before the cancel reached it is released at once), and the workgroup books anew at once
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert (listed["booking_id"], listed["cancelled"], listed["holder_session_id"], listed["holder_seq"]) == (
        booking_id,
        True,
        None,
        None,
    )
    assert listed["ends_at"] == answer["ended_at"]
    assert writer.get(path).json()["booking"] is None
    again = writer.post(path, json={"session_id": session, "hours": 24})
    assert again.status_code == 200, again.text


def test_the_device_state_names_a_cancelled_booking_for_its_minimum_period_only(bill: Bill) -> None:
    """The cancelled booking is listed after the live ones while the runner could still keep a box of it (its minimum
    period from the cancel), and only a member's cancel is listed: a booking void because its `mac.request` failed
    is not (the runner's request that booked a box for it failed with it)."""
    path, session, _task = member_scene(bill)
    writer = bill.scene.writer.browser
    booking_id = writer.post(path, json={"session_id": session, "hours": 24}).json()["booking"]["booking_id"]
    assert writer.post(f"{path}/end", json={"booking_id": booking_id}).status_code == 200
    # a new live booking of the workgroup comes first, the cancelled one after it
    live = writer.post(path, json={"session_id": session, "hours": 24}).json()["booking"]["booking_id"]
    listed = bill.meter.state(bill.device)["mac_bookings"]
    assert [(entry["booking_id"], entry.get("cancelled")) for entry in listed] == [(live, None), (booking_id, True)]
    with bill.hub.pool.connection() as connection:
        found = store.cancelled_on_device(connection, UUID(bill.device.id), bill.hub.clock())
    assert [booking.id for booking in found] == [UUID(booking_id)]
    # once the minimum period from the cancel passed, no box of it can be left: it is listed no more
    bill.hub.clock.advance(24 * 3600 + 1)
    assert all(not entry.get("cancelled") for entry in bill.meter.state(bill.device)["mac_bookings"])


def test_a_booking_void_by_its_failed_request_is_not_named_cancelled(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session)
    ops.finish(operation, "failed")
    assert bookings(bill)[0][0] == "void"
    assert bill.meter.state(bill.device)["mac_bookings"] == []


def test_a_booking_pending_on_its_request_is_not_cancelled(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    path = f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking"
    writer = bill.scene.writer.browser
    assert writer.get(path).json()["can_end"] is False
    booking_id = answer["mac_booking"]["booking_id"]
    refused = writer.post(f"{path}/end", json={"booking_id": booking_id})
    assert (refused.status_code, refused.json()) == (
        409,
        {"error": "conflict", "detail": {"reason": "booking_pending"}},
    )
    assert bookings(bill)[0][0] == "pending"
    assert bill.rows("SELECT count(*) FROM hub.audit WHERE action = 'mac_booking.end'") == [(0,)]
    # once the request ended the booking is active, and its end waits for the minimum period as before
    ops.finish(operation)
    early = writer.post(f"{path}/end", json={"booking_id": booking_id})
    assert (early.status_code, early.json()["detail"]) == (409, {"reason": "minimum_not_passed"})


def test_the_end_of_an_active_booking_is_no_cancel(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    ops.finish(operation)
    booking_id = answer["mac_booking"]["booking_id"]
    passed = bill.hub.clock() - timedelta(seconds=1)
    bill.execute("UPDATE hub.mac_booking SET minimum_until = %s WHERE id = %s", passed, booking_id)
    path = f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking"
    ended = bill.scene.writer.browser.post(f"{path}/end", json={"booking_id": booking_id})
    assert ended.status_code == 200, ended.text
    assert ended.json()["booking"]["state"] == "ended"
    [(detail,)] = bill.rows("SELECT detail FROM hub.audit WHERE action = 'mac_booking.end'")
    assert detail["cancelled"] is False


def test_the_store_says_which_booking_a_member_may_end(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session)
    now = bill.hub.clock()
    with bill.hub.pool.connection() as connection:
        found = store.by_operation(connection, UUID(operation))
    assert found is not None
    assert store.can_end(None, now) is False
    # pending on its request: neither cancellable nor endable, and the store refuses its end as well
    assert (store.cancellable(found), store.can_end(found, now)) == (False, False)
    with bill.hub.pool.connection() as connection, connection.transaction(), pytest.raises(store.MinimumNotPassed):
        store.end(connection, found, UUID(bill.scene.writer.id), now)
    assert bookings(bill)[0][0] == "pending"
