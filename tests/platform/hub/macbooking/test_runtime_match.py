"""U-HUB-macbooking: a runtime item of a booked Mac names its booking (ADR-1106 sections 2 and 4,
contracts/changes/MAC-BOOKING-RUNTIME.md) - for an item the runner marked (`names_booking`, metered under `billing.api`
4) only the item that names a member's booking starts it, and only the item of a booking's Mac is covered by its minimum
period; another Mac of the workgroup on the device (a task or session Mac) is charged as every Mac; an unmarked item (an
older runner, or one metered before the runner read `billing.api` 4 and pushed after) is matched by workgroup and device
as before (Review 2 of #1106, finding 15; Review 2 of #2761)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from agent_hub.billing import mac
from agent_hub.billing.device_state import API
from agent_hub.macbooking import store
from agent_hub.outbox.bodies import RuntimeBody
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.macbooking.test_booking import (
    HOUR,
    MINIMUM,
    ask,
    bookings,
    charges,
    mac_item,
    member_scene,
    scene,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

OTHER_MAC = "mac-0000ffff"


def marked(bill: Bill, session: str, ms: int, booking_id: str | None = None, **extra: Any) -> tuple[str, str | None]:
    """An item the runner metered under `billing.api` 4: marked, and naming the booking when it has one."""
    named = {} if booking_id is None else {"booking_id": booking_id}
    return mac_item(bill, session, ms, names_booking=True, **named, **extra)


def booked_by_member(bill: Bill) -> tuple[str, str]:
    path, session, _task = member_scene(bill)
    booked = bill.scene.writer.browser.post(path, json={"session_id": session, "hours": 24})
    assert booked.status_code == 200, booked.text
    return session, str(booked.json()["booking"]["booking_id"])


def mac_charges(bill: Bill) -> list[tuple[int, dict[str, Any]]]:
    return [(amount, quantity) for amount, quantity in charges(bill) if quantity.get("vm_kind") == "mac"]


def test_only_the_item_that_names_the_booking_starts_it(bill: Bill) -> None:
    session, booking_id = booked_by_member(bill)
    # another Mac of the workgroup on the device (marked, no booking named): starts nothing, charged at the Mac hour
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, vm_id=OTHER_MAC) == ("ok", None)
    assert bookings(bill)[0][0] == "pending"
    assert [amount for amount, _quantity in mac_charges(bill)] == [HOUR]
    # an item that names another booking starts nothing either
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, new_id()) == ("ok", None)
    assert bookings(bill)[0][0] == "pending"
    # the item of the booked Mac starts it and its minimum period is charged once
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, booking_id) == ("ok", None)
    assert bookings(bill) == [("active", 24, True, True, None)]
    assert mac_charges(bill)[-1][0] == MINIMUM
    # the booked Mac's next item is covered; another Mac's item still costs the Mac hour
    count = len(mac_charges(bill))
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, booking_id) == ("ok", None)
    assert len(mac_charges(bill)) == count
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, vm_id=OTHER_MAC) == ("ok", None)
    assert mac_charges(bill)[-1][0] == HOUR
    assert "booking_id" not in mac_charges(bill)[-1][1]


def test_an_older_runners_item_is_matched_by_workgroup_and_device(bill: Bill) -> None:
    session, _booking_id = booked_by_member(bill)
    # unmarked: the item of any Mac of the workgroup on the device starts the booking, as before
    bill.hub.clock.advance(3600)
    assert mac_item(bill, session, 3_600_000, vm_id=OTHER_MAC) == ("ok", None)
    assert bookings(bill) == [("active", 24, True, True, None)]


def test_an_item_metered_before_the_update_and_pushed_after_it_keeps_the_old_match(bill: Bill) -> None:
    """The runner metered an hour of the booked Mac before it read `billing.api` 4 (unmarked) and pushes it after its
    first marked item: the unmarked item is covered by the booking's minimum period, never charged on top of it as a Mac
    of no booking - the match is decided per item, not by what the device does at push time."""
    session, booking_id = booked_by_member(bill)
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, booking_id) == ("ok", None)
    assert bookings(bill) == [("active", 24, True, True, None)]
    assert [amount for amount, _quantity in mac_charges(bill)] == [MINIMUM]
    # the late item from before the update: covered by the minimum, no Mac hour
    bill.hub.clock.advance(600)
    assert mac_item(bill, session, 600_000) == ("ok", None)
    assert [amount for amount, _quantity in mac_charges(bill)] == [MINIMUM]
    # a marked item of a Mac of no booking is still charged
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, vm_id=OTHER_MAC) == ("ok", None)
    assert [amount for amount, _quantity in mac_charges(bill)] == [MINIMUM, HOUR]


def test_a_request_booking_covers_only_its_own_mac(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    ops.finish(operation)
    booking_id = answer["mac_booking"]["booking_id"]
    assert [amount for amount, _quantity in mac_charges(bill)] == [MINIMUM]
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, booking_id) == ("ok", None)
    assert [amount for amount, _quantity in mac_charges(bill)] == [MINIMUM]
    # a task Mac of the same workgroup on the device is no booking's: charged at the Mac hour
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, vm_id=OTHER_MAC) == ("ok", None)
    assert [amount for amount, _quantity in mac_charges(bill)] == [MINIMUM, HOUR]


def test_a_cancelled_booking_is_not_started_by_a_late_item(bill: Bill) -> None:
    session, booking_id = booked_by_member(bill)
    path = f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking"
    assert bill.scene.writer.browser.post(f"{path}/end", json={"booking_id": booking_id}).status_code == 200
    bill.hub.clock.advance(600)
    assert marked(bill, session, 600_000, booking_id) == ("ok", None)
    assert bookings(bill)[0][0] == "void"
    assert all(not quantity.get("minimum") for _amount, quantity in mac_charges(bill))


def test_the_box_of_a_cancelled_booking_is_charged_nothing(bill: Bill) -> None:
    """The runner booked the box of a member's booking and metered it before the member's cancel reached it; its items
    name the cancelled booking (`void` with `ended_by`). ADR-1106 section 2 promises that nothing is charged: neither
    the minimum period nor the Mac hours of those items, also an hour metered after the cancel until the runner released
    the box. Another Mac of the workgroup is still charged the Mac hour."""
    session, booking_id = booked_by_member(bill)
    bill.hub.clock.advance(300)
    path = f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking"
    assert bill.scene.writer.browser.post(f"{path}/end", json={"booking_id": booking_id}).status_code == 200
    # the items of the box, metered before and after the cancel, pushed after it
    assert marked(bill, session, 300_000, booking_id) == ("ok", None)
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, booking_id) == ("ok", None)
    assert bookings(bill) == [("void", 24, False, False, UUID(bill.scene.writer.id))]
    assert mac_charges(bill) == []
    # a Mac of no booking of the same workgroup is charged as before
    bill.hub.clock.advance(3600)
    assert marked(bill, session, 3_600_000, vm_id=OTHER_MAC) == ("ok", None)
    assert [amount for amount, _quantity in mac_charges(bill)] == [HOUR]


def test_only_a_members_cancel_makes_the_items_free(bill: Bill, ops: Ops) -> None:
    """A booking void because its `mac.request` failed was cancelled by no member: an item that still names it is no
    booking's and is charged the Mac hour, as before (the runner's request that booked a box for it failed with it)."""
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    ops.finish(operation, "failed")
    booking_id = answer["mac_booking"]["booking_id"]
    now = bill.hub.clock()
    wg, device = UUID(bill.meter.desk.wg), UUID(bill.device.id)
    with bill.hub.pool.connection() as connection:
        assert mac.cancelled(connection, UUID(booking_id), wg, device) is False
        found = mac.uncovered_ms(
            connection,
            wg,
            device,
            start=now,
            end=now + mac.MICROSECOND * 3_600_000_000,
            runtime_ms=3_600_000,
            named=(True, UUID(booking_id)),
        )
    assert found == (3_600_000, None)


def test_a_booking_cancelled_between_the_two_reads_is_not_started(bill: Bill, monkeypatch: pytest.MonkeyPatch) -> None:
    """`outbox.mac_runtime` reads the booking without a lock, then takes the audit lock and reads it again with its row
    lock: a member who cancels it in between leaves the item nothing to start (the second read finds no pending
    booking), so no minimum is charged and the booking stays void."""
    session, booking_id = booked_by_member(bill)
    real = store.pending_booked
    reads: list[bool] = []

    def cancelled_meanwhile(connection: Any, wg_id: Any, device_id: Any, *, lock: bool = True) -> Any:
        reads.append(lock)
        if lock:  # the member's cancel commits between the unlocked read and the locked one
            found = store.by_id(connection, UUID(booking_id))
            assert found is not None
            store.void(connection, found, bill.hub.clock())
        return real(connection, wg_id, device_id, lock=lock)

    monkeypatch.setattr(store, "pending_booked", cancelled_meanwhile)
    bill.hub.clock.advance(600)
    assert marked(bill, session, 600_000, booking_id) == ("ok", None)
    assert reads == [False, True]
    assert bookings(bill)[0][0] == "void"
    assert all(not quantity.get("minimum") for _amount, quantity in mac_charges(bill))


def test_the_store_finds_only_the_named_booking(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    ops.finish(operation)
    now = bill.hub.clock()
    wg, device, booking = UUID(bill.meter.desk.wg), UUID(bill.device.id), UUID(answer["mac_booking"]["booking_id"])
    end = now + mac.MICROSECOND * 3_600_000_000
    with bill.hub.pool.connection() as connection:
        named = mac.uncovered_ms(
            connection, wg, device, start=now, end=end, runtime_ms=3_600_000, named=(True, booking)
        )
        other = mac.uncovered_ms(
            connection, wg, device, start=now, end=end, runtime_ms=3_600_000, named=(True, UUID(new_id()))
        )
        none = mac.uncovered_ms(connection, wg, device, start=now, end=end, runtime_ms=3_600_000, named=(True, None))
        unmarked = mac.uncovered_ms(
            connection, wg, device, start=now, end=end, runtime_ms=3_600_000, named=(False, None)
        )
    assert named == unmarked == (0, booking)
    assert other == none == (3_600_000, None)


def test_only_a_marked_mac_item_names_a_booking() -> None:
    session = new_id()
    base: dict[str, Any] = {
        "session_id": session,
        "vm_id": "vm-0000abcd",
        "size": "session",
        "from": "2026-12-25T10:00:00.000Z",
        "to": "2026-12-25T10:00:05.000Z",
        "runtime_ms": 5000,
    }
    mac_base = {**base, "vm_kind": "mac", "size": "mac"}
    with pytest.raises(ValidationError, match="only a dedicated Mac names its booking"):
        RuntimeBody.model_validate({**base, "vm_kind": "session", "names_booking": True, "booking_id": new_id()})
    with pytest.raises(ValidationError, match="only a dedicated Mac names its booking"):
        RuntimeBody.model_validate({**base, "vm_kind": "session", "names_booking": True})
    with pytest.raises(ValidationError, match="says so"):
        RuntimeBody.model_validate({**mac_base, "booking_id": new_id()})
    for invalid in ({"booking_id": None, "names_booking": True}, {"names_booking": False}, {"names_booking": None}):
        with pytest.raises(ValidationError):
            RuntimeBody.model_validate({**mac_base, **invalid})
    found = RuntimeBody.model_validate({**mac_base, "names_booking": True, "booking_id": session})
    assert mac.booking_of(found) == (True, UUID(session))
    assert mac.booking_of(RuntimeBody.model_validate({**mac_base, "names_booking": True})) == (True, None)
    assert mac.booking_of(RuntimeBody.model_validate(mac_base)) == (False, None)
    # the hub tells the runner that it takes the fields
    assert API >= 4
