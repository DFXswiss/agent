"""U-HUB-macbooking: a dedicated Mac booked by a workgroup for at least 24 hours (ADR-1106) - the decisions of the
registration of `mac.request` and `mac.release`, the start of a booking with the charge of its minimum period, the
runtime after it, a move between the workgroup's sessions without a new minimum, never another workgroup, the gating of
the switch, the runner's feature and billing, and the device-state section."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.billing import mac, prices
from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.device.state import OMIT, StateRequest
from agent_hub.features import MAC_BOOKING, Switches
from agent_hub.macbooking import device_state, registration, store
from agent_hub.operations import jobs
from agent_hub.scheduler import load
from tests.platform.hub.billing.support import Bill, combined, one_by_one, price_list
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, new_id

SIZES = {"per_hour": {"default": 1.44, "mac": 0.864}}
"""A price list of the size form: the Mac hour is 0.864 USD, as the package form of ADR-1085 makes it (12 x 0.072)."""
MINIMUM = 20_736_000
"""24 Mac hours at 0.864 USD, in micro-USD (20.736 USD)."""
HOUR = 864_000
"""One Mac hour, in micro-USD."""


@dataclass(frozen=True)
class Packages:
    """A price list of the package form of ADR-1085 as `agent_hub.billing.mac` reads it (by the fields' names)."""

    per_package_hour: Decimal = Decimal("0.072")
    mac_packages: int = 12
    mac_minimum_hours: int = 0

    def hourly(self, size: str) -> Decimal:
        raise AssertionError(size)  # the package form never reads the size form


def announce(bill: Bill, device: Actor | None = None) -> None:
    bill.execute(
        "UPDATE hub.device SET features = array_append(features, 'mac.booking'),"
        " capacity = capacity || '{\"macs_total\": 2}'::jsonb WHERE id = %s",
        (device or bill.device).id,
    )


def scene(bill: Bill, *, prices: bool = True, platform: bool = True) -> None:
    if platform:
        bill.platform()
    if prices:
        bill.add_prices(price_list(runtime=SIZES))
    announce(bill)


def ask(ops: Ops, session: str, minutes: int | None = 60, **options: Any) -> tuple[str, Json]:
    facts: Json = {} if minutes is None else {"duration_minutes": minutes}
    body = ops.request(session, "mac.request", **options)
    body["mac_booking"] = facts
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


def bookings(bill: Bill) -> list[tuple[Any, ...]]:
    return bill.rows(
        "SELECT state, minimum_hours, started_at IS NOT NULL, minimum_charged, ended_by FROM hub.mac_booking"
        " ORDER BY created_at"
    )


def holders(bill: Bill) -> list[tuple[Any, ...]]:
    return bill.rows(
        "SELECT seq, session_id::text, unassigned_at IS NULL, reason FROM hub.mac_booking_holder ORDER BY seq"
    )


def mac_item(bill: Bill, session: str, ms: int, **extra: Any) -> tuple[str, str | None]:
    """A runtime item of the Mac, numbered after the items the operations helper pushed."""
    bill.meter.seqs[bill.device.id] = bill.meter.outbox.position()
    return bill.runtime(session, ms, **{"vm_kind": "mac", "size": "mac", "vm_id": "mac-0000abcd", **extra})


def charges(bill: Bill) -> list[tuple[int, Json]]:
    return [(amount, quantity) for kind, amount, _version, quantity in bill.charges() if kind == "runtime"]


def test_the_first_request_books_the_mac_for_the_workgroup(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    now = bill.hub.clock()
    operation, answer = ask(ops, session, 60)
    order = answer["mac_booking"]
    assert answer["state"] == "accepted"
    assert set(order) == {"booking_id", "ends_at", "minimum_hours", "holder_seq"}
    assert order["holder_seq"] == 1
    # the request asked for one hour; the booking lasts its minimum period of 24 hours
    assert (order["minimum_hours"], order["ends_at"]) == (24, format_time(now + timedelta(hours=24)))
    assert bookings(bill) == [("pending", 24, False, False, None)]
    assert holders(bill) == [(1, session, True, None)]
    assert bill.rows("SELECT operation_id::text, device_id::text FROM hub.mac_booking") == [(operation, bill.device.id)]
    # a longer request (once the booking started) books longer
    ops.finish(operation)
    _other, longer = ask(ops, session, 1800)
    assert longer["mac_booking"]["booking_id"] == order["booking_id"]
    assert longer["mac_booking"]["ends_at"] > order["ends_at"]
    [(ends,)] = bill.rows("SELECT ends_at FROM hub.mac_booking")
    assert longer["mac_booking"]["ends_at"] == format_time(ends)
    assert ends - now >= timedelta(minutes=1800)


def test_the_start_charges_the_minimum_period_once(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session)
    ops.finish(operation)
    assert bookings(bill) == [("active", 24, True, True, None)]
    [(amount, quantity)] = charges(bill)
    assert amount == MINIMUM
    assert quantity["minimum"] is True
    assert (quantity["runtime_ms"], quantity["vm_kind"], quantity["size"]) == (24 * 3_600_000, "mac", "mac")
    # a repeated report of the end changes nothing
    ops.step(operation, "succeeded", result_event_id=new_id())
    assert len(charges(bill)) == 1
    org = bill.rows("SELECT org_id::text FROM hub.charge")
    assert org == [(bill.org,)]


def test_a_booking_ended_after_one_hour_costs_the_minimum_period(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session)
    ops.finish(operation)
    bill.hub.clock.advance(3600)
    assert mac_item(bill, session, 3_600_000) == ("ok", None)
    released, answer = ops.decide(session, "mac.release")
    assert answer["mac_booking"] == {"booking_id": str(bill.rows("SELECT id FROM hub.mac_booking")[0][0])}
    assert [amount for amount, _q in charges(bill)] == [MINIMUM]
    assert holders(bill) == [(1, session, False, "released")]
    assert released
    assert bill.pending() == MINIMUM
    # the workgroup's next request takes the Mac back without a new booking or a new charge
    again, taken = ask(ops, session)
    ops.finish(again)
    assert taken["mac_booking"]["booking_id"] == answer["mac_booking"]["booking_id"]
    assert holders(bill) == [(1, session, False, "released"), (2, session, True, None)]
    assert [amount for amount, _q in charges(bill)] == [MINIMUM]


def test_a_booking_held_thirty_hours_costs_the_minimum_and_six_hours(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session, 1800)
    ops.finish(operation)
    [(started,)] = bill.rows("SELECT started_at FROM hub.mac_booking")
    for hour in range(30):
        # the meter's items follow each other without a gap from the start of the booking
        begin, end = started + timedelta(hours=hour), started + timedelta(hours=hour + 1)
        bill.meter.until(end)
        assert mac_item(bill, session, 3_600_000, to=format_time(end), extra={"from": format_time(begin)}) == (
            "ok",
            None,
        )
    amounts = [amount for amount, _q in charges(bill)]
    assert amounts[0] == MINIMUM
    assert sum(amounts) == MINIMUM + 6 * HOUR
    assert all(quantity["booking_id"] for _amount, quantity in charges(bill))


def test_an_item_across_the_end_of_the_minimum_is_charged_only_after_it(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session, 1800)
    ops.finish(operation)
    bill.hub.clock.advance(24 * 3600 + 1800)
    assert mac_item(bill, session, 3_600_000) == ("ok", None)
    assert [amount for amount, _q in charges(bill)] == [MINIMUM, HOUR // 2]


@pytest.mark.parametrize(
    ("after_minimum", "expected"),
    [
        (90, [(0, 60_000, 1), (2, 30_000, 2)]),  # the minimum ended 90 s before the item's end, the price rose at 30 s
        (10, [(2, 10_000, 2)]),  # it ended after the price rose
        (-60, []),  # it goes on
    ],
)
def test_a_price_that_begins_within_an_item_of_a_booked_mac(
    bill: Bill, ops: Ops, after_minimum: int, expected: list[tuple[int, int, int]]
) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session, 1800)
    ops.finish(operation)
    bill.hub.clock.advance(24 * 3600 + after_minimum)
    doubled = {"per_hour": {size: 2 * price for size, price in SIZES["per_hour"].items()}}
    bill.add_prices(price_list(runtime=doubled), bill.hub.clock() - timedelta(seconds=30), version=2)
    assert mac_item(bill, session, 120_000) == ("ok", None)
    found = bill.rows(
        "SELECT part, (quantity->>'runtime_ms')::int, price_version, amount_micro_usd FROM hub.charge"
        " WHERE NOT quantity ? 'minimum' ORDER BY part"
    )
    assert found == [(part, ms, version, ms * version * HOUR // 3_600_000) for part, ms, version in expected]


@pytest.mark.parametrize("price_begins", [None, 20_300], ids=["one-price", "a-later-price"])
def test_a_combined_item_of_a_booked_mac_costs_what_an_item_per_tick_costs(
    bill: Bill, ops: Ops, price_begins: int | None
) -> None:
    """Two sessions share the Mac, and the minimum period ends after 12 of 24 ticks."""
    measured = [(5001, 2501)] * 12 + [(5000, 2500)] * 12
    scene(bill)
    _task, session = bill.meter.session()
    bill.hub.clock.advance(600)  # the item lies within one UTC hour
    operation, _answer = ask(ops, session, 1800)
    ops.finish(operation)
    [(minimum_until,)] = bill.rows("SELECT minimum_until FROM hub.mac_booking")
    bill.meter.until(minimum_until + timedelta(seconds=60))
    if price_begins is not None:
        doubled = {"per_hour": {size: 2 * price for size, price in SIZES["per_hour"].items()}}
        at = minimum_until + timedelta(milliseconds=price_begins)
        bill.add_prices(price_list(runtime=doubled), at, version=2)
    item: Json = {"vm_kind": "mac", "size": "mac", "vm_id": "mac-0000abcd"}
    seq, begin = bill.meter.outbox.position() + 1, minimum_until - timedelta(milliseconds=60_012)
    found = bill.booked([combined(seq, session, begin, measured, **item)])
    assert found == bill.booked(one_by_one(seq, session, begin, measured, **item))
    held = [(version, amount, ms) for _session, version, minimum, amount, ms in found["charges"] if not minimum]
    if price_begins is None:
        assert held == [(1, 7200, 30_000)]
    else:
        assert [version for version, _amount, _ms in held] == [1, 2]
        assert sum(ms for _version, _amount, ms in held) == 30_000


def test_a_booked_mac_is_never_charged_a_second_minimum_by_the_package_list(bill: Bill, ops: Ops) -> None:
    """ADR-1085 D11 with ADR-1106: under a list of the package form with `mac_minimum_hours` (the list of 2026-12-14:
    24 hours) the booking's minimum is the only minimum - the runtime handler hands every item of a booked Mac to
    `agent_hub.billing.mac.charged_as_booking` before the per-assignment minimum of `mac.request`
    (`agent_hub.billing.outbox.mac_minimum`) is asked, so the Mac's hours are never charged twice."""
    scene(bill, prices=False)
    runtime = {"per_package_hour": {"M6": 0.072}, "mac_packages": 12, "mac_minimum_hours": 24}
    bill.add_prices(price_list(runtime=runtime))
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session, 1800)
    ops.finish(operation)
    [(started,)] = bill.rows("SELECT started_at FROM hub.mac_booking")
    for hour in range(26):
        begin, end = started + timedelta(hours=hour), started + timedelta(hours=hour + 1)
        bill.meter.until(end)
        assert mac_item(bill, session, 3_600_000, to=format_time(end), extra={"from": format_time(begin)}) == (
            "ok",
            None,
        )
    found = charges(bill)
    # the booking's minimum once (24 hours at 12 x 0.072 = 0.864 USD), then the two hours after it - no second minimum
    assert [amount for amount, _q in found] == [MINIMUM, HOUR, HOUR]
    assert found[0][1]["minimum"] is True
    assert all("mac_request" not in quantity for _amount, quantity in found)
    assert sum(amount for amount, _q in found) == MINIMUM + 2 * HOUR


def test_a_move_between_sessions_of_the_workgroup_needs_no_new_minimum(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, first = bill.meter.session()
    _task_b, second = bill.meter.session()
    operation, booked = ask(ops, first, 60)
    ops.finish(operation)
    before = bill.rows("SELECT minimum_until, ends_at FROM hub.mac_booking")
    bill.hub.clock.advance(5 * 3600)
    moved_op, moved = ask(ops, second, 60)
    ops.finish(moved_op)
    assert moved["mac_booking"]["booking_id"] == booked["mac_booking"]["booking_id"]
    assert (booked["mac_booking"]["holder_seq"], moved["mac_booking"]["holder_seq"]) == (1, 2)
    # no new minimum period and no new end: one hour from now lies before the end of the first minimum
    assert bill.rows("SELECT minimum_until, ends_at FROM hub.mac_booking") == before
    assert moved["mac_booking"]["ends_at"] == format_time(before[0][1])
    assert bookings(bill) == [("active", 24, True, True, None)]
    assert holders(bill) == [(1, first, False, "moved"), (2, second, True, None)]
    # the release of a session that no longer holds it names no order
    _released, answer = ops.decide(first, "mac.release")
    assert "mac_booking" not in answer
    # the runtime of the second session after the minimum is charged to the booking's organization
    bill.hub.clock.advance(20 * 3600)
    assert mac_item(bill, second, 3_600_000) == ("ok", None)
    assert [amount for amount, _q in charges(bill)] == [MINIMUM, HOUR]
    rows = bill.rows("SELECT org_id::text, wg_id::text, session_id::text FROM hub.charge ORDER BY at")
    assert [(org, wg) for org, wg, _session in rows] == [(bill.org, bill.meter.desk.wg)] * 2
    assert rows[1][2] == second


def refused(ops: Ops, session: str) -> Json:
    """The registration of a `mac.request` of `session`, which the hub refuses."""
    body = ops.request(session, "mac.request")
    body["mac_booking"] = {}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_a_pending_booking_is_held_only_by_the_request_that_created_it(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, first = bill.meter.session()
    _task_b, second = bill.meter.session()
    # A creates the booking; B asks while it is pending and is refused with the retryable code
    creating, made = ask(ops, first)
    assert refused(ops, second) == {"state": "rejected", "error_code": registration.PENDING}
    assert holders(bill) == [(1, first, True, None)]
    # A fails: the booking is void; B asks again and books anew
    ops.finish(creating, "failed")
    assert bookings(bill) == [("void", 24, False, False, None)]
    _again, anew = ask(ops, second)
    assert anew["mac_booking"]["booking_id"] != made["mac_booking"]["booking_id"]
    assert (anew["mac_booking"]["holder_seq"], holders(bill)[-1][1]) == (1, second)


def test_after_the_creating_request_succeeded_the_next_request_takes_the_booking(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, first = bill.meter.session()
    _task_b, second = bill.meter.session()
    creating, made = ask(ops, first)
    assert refused(ops, second)["error_code"] == registration.PENDING
    # a member cannot give it away while it waits either
    path = f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking/holder"
    early = bill.scene.writer.browser.put(
        path, json={"booking_id": made["mac_booking"]["booking_id"], "session_id": second}
    )
    assert (early.status_code, early.json()["detail"]) == (409, {"reason": "booking_pending"})
    # A succeeds: the booking is active and B takes it without a new booking or minimum
    ops.finish(creating)
    _taken, taken = ask(ops, second)
    assert taken["mac_booking"]["booking_id"] == made["mac_booking"]["booking_id"]
    assert taken["mac_booking"]["holder_seq"] == 2
    assert bookings(bill) == [("active", 24, True, True, None)]
    assert holders(bill) == [(1, first, False, "moved"), (2, second, True, None)]


def test_a_session_on_another_device_is_refused_while_the_box_is_elsewhere(bill: Bill, ops: Ops) -> None:
    scene(bill)
    other = bill.scene.other_device
    announce(bill, other)
    _task, first = bill.meter.session()
    _task_b, elsewhere = bill.meter.session(device=other)
    ask(ops, first)
    body = ops.request(elsewhere, "mac.request", device=other)
    body["mac_booking"] = {}
    response = ops.register(body, other)
    assert response.status_code == 200, response.text
    assert response.json() == {"state": "rejected", "error_code": registration.ELSEWHERE}


def test_a_booked_mac_never_goes_to_another_workgroup(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    _operation, answer = ask(ops, session)
    booking_id = UUID(answer["mac_booking"]["booking_id"])
    now = bill.hub.clock()
    foreign = store.Session(
        id=UUID(new_id()),
        task_id=UUID(new_id()),
        wg_id=UUID(new_id()),
        org_id=UUID(new_id()),
        device_id=UUID(bill.device.id),
    )
    with bill.hub.pool.connection() as connection, connection.transaction():
        booking = store.by_id(connection, booking_id)
        assert booking is not None
        with pytest.raises(store.OtherWorkgroup):
            store.take(connection, booking, foreign, operation=UUID(new_id()), duration=timedelta(hours=1), now=now)
        with pytest.raises(store.OtherWorkgroup):
            store._assign(connection, booking, foreign, now, operation=None, user=UUID(new_id()))
        # the other workgroup sees no booking and gets one of its own, never this one
        assert store.live(connection, foreign.wg_id, now) is None
        own = registration.order(
            connection, registration.REQUEST, foreign, operation=UUID(new_id()), facts=None, now=now
        )
        assert own is not None
        assert own["booking_id"] != str(booking_id)
        # a release of another session of that workgroup touches neither booking
        neighbour = store.Session(
            id=UUID(new_id()),
            task_id=foreign.task_id,
            wg_id=foreign.wg_id,
            org_id=foreign.org_id,
            device_id=foreign.device_id,
        )
        released = registration.order(
            connection, registration.RELEASE, neighbour, operation=UUID(new_id()), facts=None, now=now
        )
        assert released is None
    assert holders(bill)[0][1] == session


def test_nothing_is_charged_while_billing_is_off(bill: Bill, ops: Ops) -> None:
    scene(bill, prices=False)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session, None)
    # without a price list the minimum is the licence minimum, and the request's default of 240 minutes is shorter
    assert answer["mac_booking"]["minimum_hours"] == 24
    ops.finish(operation)
    bill.hub.clock.advance(30 * 3600)
    assert mac_item(bill, session, 3_600_000) == ("ok", None)
    assert bill.charges() == []
    assert bookings(bill) == [("active", 24, True, False, None)]


def test_an_org_device_is_never_charged(bill: Bill, ops: Ops) -> None:
    scene(bill, platform=False)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session)
    ops.finish(operation)
    assert bill.charges() == []
    assert bookings(bill) == [("active", 24, True, False, None)]


def test_without_the_runner_feature_or_the_switch_nothing_is_booked(bill: Bill, ops: Ops) -> None:
    bill.platform()
    _task, session = bill.meter.session()
    _operation, answer = ops.decide(session, "mac.request")
    assert "mac_booking" not in answer
    announce(bill)
    device, on = UUID(bill.device.id), Switches("local", frozenset({MAC_BOOKING}))
    with bill.hub.pool.connection() as connection:
        assert not registration.applies(connection, registration.REQUEST, device, Switches("prd"))
        assert not registration.applies(connection, "workvm.request", device, on)
        assert registration.applies(connection, registration.RELEASE, device, on)
    assert bookings(bill) == []


def test_a_failed_request_voids_the_booking_and_the_next_books_anew(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, first = ask(ops, session)
    ops.finish(operation, "failed")
    assert bookings(bill) == [("void", 24, False, False, None)]
    assert holders(bill) == [(1, session, False, "ended")]
    again, second = ask(ops, session)
    assert second["mac_booking"]["booking_id"] != first["mac_booking"]["booking_id"]
    ops.finish(again, "expired")
    assert [row[0] for row in bookings(bill)] == ["void", "void"]


def test_a_repeated_registration_answers_the_same_order(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    body = ops.request(session, "mac.request")
    body["mac_booking"] = {"duration_minutes": 60}
    first = ops.register(body).json()
    again = ops.register(body).json()
    assert again["replayed"] is True
    assert again["mac_booking"] == first["mac_booking"]
    release = ops.request(session, "mac.release")
    answered = ops.register(release).json()
    assert ops.register(release).json()["mac_booking"] == answered["mac_booking"]
    # a release that released nothing has no order to repeat either
    empty = ops.request(session, "mac.release")
    assert "mac_booking" not in ops.register(empty).json()
    assert "mac_booking" not in ops.register(empty).json()


def test_mac_booking_facts_only_with_a_passed_mac_request(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    for op_type, check in (("mac.release", "passed"), ("mac.request", "rejected")):
        code = None if check == "passed" else "params_invalid"
        body = ops.request(session, op_type, local_check=check, error_code=code)
        body["mac_booking"] = {}
        response = ops.register(body, extensions={"contract": False})
        assert response.status_code == 400
        assert response.json()["detail"]["pointers"] == ["/mac_booking"]


def test_a_booking_ends_at_its_end_and_a_member_ends_it_only_after_the_minimum(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session, 1800)
    ops.finish(operation)
    wg = UUID(bill.meter.desk.wg)
    user = UUID(new_id())
    with bill.hub.pool.connection() as connection, connection.transaction():
        booking = store.live(connection, wg, bill.hub.clock())
        assert booking is not None
        with pytest.raises(store.MinimumNotPassed):
            store.end(connection, booking, user, bill.hub.clock())
    bill.hub.clock.advance(25 * 3600)
    with bill.hub.pool.connection() as connection, connection.transaction():
        booking = store.live(connection, wg, bill.hub.clock())
        assert booking is not None
        ended = store.end(connection, booking, user, bill.hub.clock())
        assert (ended.state, ended.ended_by) == ("ended", user)
        assert store.live(connection, wg, bill.hub.clock()) is None
    assert holders(bill)[-1][3] == "ended"
    # a new request books anew; the one after its end closes it by itself
    second, _again = ask(ops, session, 60)
    ops.finish(second)
    bill.hub.clock.advance(25 * 3600)
    with bill.hub.pool.connection() as connection, connection.transaction():
        assert store.live(connection, wg, bill.hub.clock()) is None
    assert [row[0] for row in bookings(bill)] == ["ended", "ended"]
    assert answer["mac_booking"]["minimum_hours"] == 24


def test_the_device_state_lists_the_live_bookings_of_its_stock(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    assert bill.meter.state(bill.device)["mac_bookings"] == []
    operation, answer = ask(ops, session)
    ops.finish(operation)
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert listed["booking_id"] == answer["mac_booking"]["booking_id"]
    assert (listed["wg_id"], listed["holder_session_id"]) == (bill.meter.desk.wg, session)
    assert (listed["minimum_hours"], listed["holder_seq"]) == (24, 1)
    ops.decide(session, "mac.release")
    released = bill.meter.state(bill.device)["mac_bookings"][0]
    assert (released["holder_session_id"], released["holder_seq"]) == (None, None)
    assert bill.meter.state(bill.scene.other_device)["mac_bookings"] == []
    bill.hub.clock.advance(25 * 3600)
    assert bill.meter.state(bill.device)["mac_bookings"] == []
    # while the switch is off the field is left out
    off = replace(bill.hub.config, features=Switches("prd"))
    with bill.hub.pool.connection() as connection:
        view = cast(DeviceView, None)  # the section reads no view
        request = StateRequest(
            connection=connection, device_id=UUID(bill.device.id), view=view, now=bill.hub.clock(), config=off
        )
        assert device_state.provide(request) == {"mac_bookings": OMIT}


def test_the_device_state_leaves_out_a_booking_pending_on_its_request(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    # its own request books the box in the runner's queue; the device books none for it beside the queue
    assert bill.meter.state(bill.device)["mac_bookings"] == []
    ops.finish(operation)
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert listed["booking_id"] == answer["mac_booking"]["booking_id"]


def test_the_requested_duration_counts_from_the_start(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session, 1800)
    bill.hub.clock.advance(2 * 3600)  # the request waited two hours for a box
    ops.finish(operation)
    [(started, minimum_until, ends)] = bill.rows("SELECT started_at, minimum_until, ends_at FROM hub.mac_booking")
    assert (minimum_until - started, ends - started) == (timedelta(hours=24), timedelta(minutes=1800))
    assert format_time(ends) > answer["mac_booking"]["ends_at"]
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert listed["ends_at"] == format_time(ends)


def test_the_hubs_expiry_of_the_creating_request_voids_the_booking(
    bill: Bill, ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene(bill)
    _task, first = bill.meter.session()
    _task_b, second = bill.meter.session()
    operation, _answer = ask(ops, first)
    assert refused(ops, second)["error_code"] == registration.PENDING
    bill.hub.clock.advance(30 * 60)  # accepted, never executing: the hub expires it
    real_void = store.void

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the void fails once")

    # the void fails in this pass: the expiry is committed, the booking stays pending
    monkeypatch.setattr(store, "void", broken)
    with pytest.raises(RuntimeError):
        jobs.expire(ops.hub.app.state.hub)
    assert ops.operation(operation)[0] == "expired"
    assert bookings(bill) == [("pending", 24, False, False, None)]
    # the next pass finds it by the operation's state and voids it, once
    monkeypatch.setattr(store, "void", real_void)
    assert jobs.expire(ops.hub.app.state.hub) == 0
    assert jobs.void_bookings(ops.hub.app.state.hub) == 0
    assert bookings(bill) == [("void", 24, False, False, None)]
    assert holders(bill) == [(1, first, False, "ended")]
    # the workgroup books anew at once instead of waiting for the end of the void booking
    _again, anew = ask(ops, second)
    assert anew["state"] == "accepted"
    assert [row[0] for row in bookings(bill)] == ["void", "pending"]


def test_the_expiry_voids_every_pending_booking_also_past_a_full_batch(
    bill: Bill, ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene(bill)
    _task, first = bill.meter.session()
    ask(ops, first)  # the booking of this workgroup, pending on its mac.request
    # a pending booking of another workgroup, created by another operation that expires with it
    other, _answer = ops.decide(first)
    foreign = store.Session(
        id=UUID(new_id()),
        task_id=UUID(new_id()),
        wg_id=UUID(new_id()),
        org_id=UUID(new_id()),
        device_id=UUID(bill.device.id),
    )
    with bill.hub.pool.connection() as connection, connection.transaction():
        store.book(connection, foreign, duration=timedelta(hours=1), now=bill.hub.clock(), operation=UUID(other))
    assert [row[0] for row in bookings(bill)] == ["pending", "pending"]
    bill.hub.clock.advance(30 * 60)
    monkeypatch.setattr(jobs, "BATCH", 1)
    assert jobs.expire(ops.hub.app.state.hub) >= 2
    # one booking per pass of the sweep: the full batch repeats it until both are void
    assert [row[0] for row in bookings(bill)] == ["void", "void"]
    assert jobs.void_bookings(ops.hub.app.state.hub) == 0


def test_a_request_that_takes_a_members_pending_booking_counts_its_duration_from_the_start(
    bill: Bill, ops: Ops
) -> None:
    path, session, _task = member_scene(bill)
    _task_b, second = bill.meter.session()
    assert bill.scene.writer.browser.post(path, json={"session_id": session, "hours": 24}).status_code == 200
    # ten hours later, still pending, an agent takes it for 30 hours
    bill.hub.clock.advance(10 * 3600)
    _taken, answer = ask(ops, second, 1800)
    assert answer["state"] == "accepted"
    [(duration,)] = bill.rows("SELECT duration_minutes FROM hub.mac_booking")
    assert duration == 1800
    # the box starts an hour later: 30 hours from the start, not the whole wait added to the end
    bill.hub.clock.advance(3600)
    assert mac_item(bill, second, 60_000) == ("ok", None)
    [(state, started, minimum_until, ends)] = bill.rows(
        "SELECT state, started_at, minimum_until, ends_at FROM hub.mac_booking"
    )
    assert state == "active"
    assert (minimum_until - started, ends - started) == (timedelta(hours=24), timedelta(minutes=1800))


def test_a_shorter_request_never_lowers_a_members_duration(bill: Bill, ops: Ops) -> None:
    path, session, _task = member_scene(bill)
    _task_b, second = bill.meter.session()
    assert bill.scene.writer.browser.post(path, json={"session_id": session, "hours": 168}).status_code == 200
    # ten hours later, still pending, an agent takes it for its default of 240 minutes
    bill.hub.clock.advance(10 * 3600)
    _taken, answer = ask(ops, second, 240)
    assert answer["state"] == "accepted"
    [(duration,)] = bill.rows("SELECT duration_minutes FROM hub.mac_booking")
    assert duration == 10080
    # the start counts the member's week from the start
    bill.hub.clock.advance(3600)
    assert mac_item(bill, second, 60_000) == ("ok", None)
    [(state, started, ends)] = bill.rows("SELECT state, started_at, ends_at FROM hub.mac_booking")
    assert (state, ends - started) == ("active", timedelta(hours=168))


def test_the_view_of_a_booking(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    operation, _answer = ask(ops, session)
    ops.finish(operation)
    with bill.hub.pool.connection() as connection:
        booking = store.live(connection, UUID(bill.meter.desk.wg), bill.hub.clock())
        assert booking is not None
        found = store.view(connection, booking)
    assert (found["state"], found["minimum_charged"], found["ended_at"], found["ended_by"]) == (
        "active",
        True,
        None,
        None,
    )
    assert [holder["session_id"] for holder in found["holders"]] == [session]
    assert found["holders"][0]["unassigned_at"] is None
    assert found["holders_truncated"] is False


def test_the_view_lists_the_newest_holders_up_to_the_cap(bill: Bill, ops: Ops) -> None:
    """ADR-086 section 2: the view lists the newest `HOLDERS_MAX` holders, oldest first, with the current one among
    them; `holders_truncated` says that older ones exist."""
    scene(bill)
    task, session = bill.meter.session()
    operation, _answer = ask(ops, session)
    ops.finish(operation)
    wg = UUID(bill.meter.desk.wg)
    (booking_id,) = bill.rows("SELECT id FROM hub.mac_booking")[0]
    # an earlier, ended booking of the workgroup with holders of its own: the view lists only its booking's holders
    earlier = new_id()
    bill.execute(
        "INSERT INTO hub.mac_booking (id, org_id, wg_id, device_id, booked_by, state, minimum_hours, created_at,"
        " started_at, minimum_until, ends_at, ended_at) SELECT %s, org_id, wg_id, device_id, %s, 'ended',"
        " minimum_hours, created_at, created_at, minimum_until, ends_at, ends_at FROM hub.mac_booking WHERE id = %s",
        earlier,
        bill.scene.writer.id,
        booking_id,
    )
    for seq in (1, 2, 3):
        bill.execute(
            "INSERT INTO hub.mac_booking_holder (id, booking_id, seq, session_id, task_id, assigned_by, assigned_at,"
            " unassigned_at, reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'ended')",
            new_id(),
            earlier,
            seq,
            session,
            task,
            bill.scene.writer.id,
            bill.hub.clock() - timedelta(days=2, seconds=-seq),
            bill.hub.clock() - timedelta(days=1),
        )

    def add_holders(up_to: int) -> None:
        """Moves of the Mac by a member up to `up_to` holders: every row ends `moved`, the newest stays open."""
        (last,) = bill.rows("SELECT max(seq) FROM hub.mac_booking_holder WHERE booking_id = %s", booking_id)[0]
        now = bill.hub.clock()
        bill.execute(
            "UPDATE hub.mac_booking_holder SET unassigned_at = %s, reason = 'moved' WHERE booking_id = %s"
            " AND unassigned_at IS NULL",
            now,
            booking_id,
        )
        for seq in range(last + 1, up_to + 1):
            bill.execute(
                "INSERT INTO hub.mac_booking_holder (id, booking_id, seq, session_id, task_id, assigned_by,"
                " assigned_at, unassigned_at, reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                new_id(),
                booking_id,
                seq,
                session,
                task,
                bill.scene.writer.id,
                now + timedelta(seconds=seq),
                None if seq == up_to else now + timedelta(seconds=seq + 1),
                None if seq == up_to else "moved",
            )

    def shown() -> tuple[list[str], bool]:
        with bill.hub.pool.connection() as connection:
            live = store.live(connection, wg, bill.hub.clock())
            assert live is not None
            found = store.view(connection, live)
        return [holder["assigned_at"] for holder in found["holders"]], found["holders_truncated"]

    def assigned(first: int, last: int) -> list[str]:
        rows = bill.rows(
            "SELECT assigned_at FROM hub.mac_booking_holder WHERE booking_id = %s AND seq BETWEEN %s AND %s"
            " ORDER BY seq",
            booking_id,
            first,
            last,
        )
        return [format_time(row[0]) for row in rows]

    assert shown() == (assigned(1, 1), False)
    add_holders(store.HOLDERS_MAX)
    assert shown() == (assigned(1, store.HOLDERS_MAX), False)
    add_holders(store.HOLDERS_MAX + 5)
    listed, truncated = shown()
    assert (listed, truncated) == (assigned(6, store.HOLDERS_MAX + 5), True)
    # the current holder is the newest and listed last
    open_rows = bill.rows("SELECT assigned_at FROM hub.mac_booking_holder WHERE unassigned_at IS NULL")
    assert listed[-1] == format_time(open_rows[0][0])
    # the members' read carries the same cap and flag
    answer = bill.scene.writer.browser.get(f"/v1/workgroups/{wg}/mac-booking").json()["booking"]
    assert (len(answer["holders"]), answer["holders_truncated"]) == (store.HOLDERS_MAX, True)
    # the database hands over one row more than the cap, never every holder
    with bill.hub.pool.connection() as connection:
        fetched = Fetched(connection)
        store.holders(cast(store.Connection, fetched), booking_id)
    assert fetched.rows == store.HOLDERS_MAX + 1


class Fetched:
    """A connection that counts the rows its statement handed over."""

    def __init__(self, connection: Any) -> None:
        self.connection, self.rows, self.found = connection, 0, list[Any]()

    def execute(self, query: str, params: Any) -> Fetched:
        self.found = self.connection.execute(query, params).fetchall()
        self.rows = len(self.found)
        return self

    def fetchall(self) -> list[Any]:
        return list(self.found)


def test_members_read_the_booking_and_end_it_only_after_the_minimum(bill: Bill, ops: Ops) -> None:
    scene(bill)
    wg = bill.meter.desk.wg
    path = f"/v1/workgroups/{wg}/mac-booking"
    writer, reader = bill.scene.writer.browser, bill.scene.reader.browser
    empty = writer.get(path).json()
    assert (empty["booking"], empty["can_end"]) == (None, False)
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    # a pending booking cannot be ended
    pending = reader.get(path).json()
    assert (pending["booking"]["state"], pending["can_end"]) == ("pending", False)
    ops.finish(operation)
    booking_id = answer["mac_booking"]["booking_id"]
    found = reader.get(path)
    assert found.status_code == 200, found.text
    assert (found.json()["booking"]["booking_id"], found.json()["booking"]["state"]) == (booking_id, "active")
    # the hub says the booking cannot be ended before the minimum period passed
    assert found.json()["can_end"] is False
    early = writer.post(f"{path}/end", json={"booking_id": booking_id})
    assert (early.status_code, early.json()) == (409, {"error": "conflict", "detail": {"reason": "minimum_not_passed"}})
    assert writer.post(f"{path}/end", json={"booking_id": new_id()}).status_code == 404
    # a member without write access may read the booking but never end it
    assert reader.post(f"{path}/end", json={"booking_id": booking_id}).status_code == 403
    # the minimum period passed (moved in the store: the browser's sign-in would expire with the clock)
    passed = bill.hub.clock() - timedelta(seconds=1)
    bill.execute("UPDATE hub.mac_booking SET minimum_until = %s WHERE id = %s", passed, booking_id)
    assert reader.get(path).json()["can_end"] is True
    ended = writer.post(f"{path}/end", json={"booking_id": booking_id})
    assert ended.status_code == 200, ended.text
    assert (ended.json()["booking"]["state"], ended.json()["booking"]["ended_by"]) == ("ended", bill.scene.writer.id)
    assert writer.get(path).json()["booking"] is None
    assert writer.post(f"{path}/end", json={"booking_id": booking_id}).status_code == 404
    [(detail,)] = bill.rows("SELECT detail FROM hub.audit WHERE action = 'mac_booking.end'")
    assert detail["booking_id"] == booking_id
    assert bill.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.workgroup.mac_booking'")[0][0] >= 2
    # the device ends the Mac at its next desired state: the section no longer lists the booking
    assert bill.meter.state(bill.device)["mac_bookings"] == []


def test_the_end_route_refuses_an_archived_or_unknown_workgroup(bill: Bill) -> None:
    writer = bill.scene.writer.browser
    unknown = writer.post(f"/v1/workgroups/{new_id()}/mac-booking/end", json={"booking_id": new_id()})
    assert unknown.status_code == 404
    wg = bill.meter.desk.wg
    bill.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", wg)
    archived = writer.post(f"/v1/workgroups/{wg}/mac-booking/end", json={"booking_id": new_id()})
    assert archived.status_code == 403


def test_licence_minimum_without_a_price_list(bill: Bill) -> None:
    with bill.hub.pool.connection() as connection:
        assert store.minimum_hours(connection, datetime(2026, 12, 14, tzinfo=UTC)) == 24


def test_the_mac_hour_comes_from_the_price_list() -> None:
    # the package form of ADR-1085: the hour is the product of the package price and the Mac's packages
    assert (mac.mac_hourly(Packages()), mac.minimum_hours(Packages())) == (Decimal("0.864"), 24)
    assert mac.mac_charge(Packages(), 24 * mac.HOUR) == MINIMUM
    assert mac.mac_charge(Packages(), mac.HOUR) == HOUR
    # a longer minimum of the list counts, a shorter one never undercuts the licence minimum
    assert mac.minimum_hours(Packages(mac_minimum_hours=48)) == 48
    assert mac.minimum_hours(Packages(mac_minimum_hours=1)) == 24
    # the size form, also every list stored before: the Mac's size price
    sized = prices.parse(price_list(runtime=SIZES))
    assert (mac.mac_hourly(sized), mac.minimum_hours(sized), mac.mac_charge(sized, mac.HOUR)) == (
        Decimal("0.864"),
        24,
        HOUR,
    )
    assert mac.mac_hourly(prices.parse(price_list(runtime={"per_hour": {"default": 1.44}}))) == Decimal("1.44")


def member_scene(bill: Bill) -> tuple[str, str, str]:
    """A workgroup on a platform device that carries bookings, with a price list; its path, a session and its task."""
    scene(bill)
    task, session = bill.meter.session()
    return f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking", session, task


def test_a_member_books_the_mac_for_an_agent(bill: Bill) -> None:
    path, session, _task = member_scene(bill)
    writer, reader = bill.scene.writer.browser, bill.scene.reader.browser
    found = reader.get(path).json()
    assert (found["booking"], found["hours"]) == (None, {"minimum": 24, "maximum": 168})
    assert (found["mac_hour_micro_usd"], found["minimum_charge_micro_usd"]) == (HOUR, MINIMUM)
    [agent] = found["agents"]
    assert (agent["session_id"], agent["takes_mac"], agent["subagent"]) == (session, True, False)
    # the hours are at least the minimum period and at most a week
    for hours in (23, 169):
        wrong = writer.post(path, json={"session_id": session, "hours": hours}, extensions={"contract": False})
        assert wrong.status_code == 400
    assert reader.post(path, json={"session_id": session, "hours": 24}).status_code == 403
    assert writer.post(path, json={"session_id": new_id(), "hours": 24}).status_code == 400
    now = bill.hub.clock()
    booked = writer.post(path, json={"session_id": session, "hours": 48})
    assert booked.status_code == 200, booked.text
    booking = booked.json()["booking"]
    assert (booking["state"], booking["booked_by"], booking["minimum_hours"]) == ("pending", bill.scene.writer.id, 24)
    assert booking["ends_at"] == format_time(now + timedelta(hours=48))
    assert [(holder["session_id"], holder["assigned_by"]) for holder in booking["holders"]] == [
        (session, bill.scene.writer.id)
    ]
    again = writer.post(path, json={"session_id": session, "hours": 24})
    assert (again.status_code, again.json()["detail"]) == (409, {"reason": "exists"})
    [(detail,)] = bill.rows("SELECT detail FROM hub.audit WHERE action = 'mac_booking.book'")
    assert (detail["session_id"], detail["hours"]) == (session, 48)
    # the device books a box at its next desired state, for that agent
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert (listed["booking_id"], listed["holder_session_id"], listed["holder_seq"]) == (
        booking["booking_id"],
        session,
        1,
    )


def test_a_member_booking_starts_and_is_charged_with_the_first_runtime_of_its_mac(bill: Bill) -> None:
    path, session, _task = member_scene(bill)
    writer = bill.scene.writer.browser
    assert writer.post(path, json={"session_id": session, "hours": 24}).status_code == 200
    assert bookings(bill) == [("pending", 24, False, False, None)]
    # a runtime item of another kind starts nothing
    bill.hub.clock.advance(600)
    assert bill.runtime(session, 600_000) == ("ok", None)
    assert bookings(bill)[0][0] == "pending"
    bill.hub.clock.advance(3600)
    assert mac_item(bill, session, 3_600_000) == ("ok", None)
    assert bookings(bill) == [("active", 24, True, True, None)]
    [(amount, quantity)] = charges(bill)[-1:]
    assert (amount, quantity["minimum"]) == (MINIMUM, True)
    # charged to the agent the member booked it for (a person only where ADR-082 attributes one)
    [(charged_session,)] = bill.rows("SELECT session_id::text FROM hub.charge WHERE quantity ? 'minimum'")
    assert charged_session == session
    # the minimum period runs from the start, not from the booking
    [(started, minimum_until)] = bill.rows("SELECT started_at, minimum_until FROM hub.mac_booking")
    assert minimum_until - started == timedelta(hours=24)
    # the next item inside the minimum period costs nothing more
    bill.hub.clock.advance(3600)
    assert mac_item(bill, session, 3_600_000) == ("ok", None)
    assert [amount for amount, quantity in charges(bill) if quantity.get("vm_kind") == "mac"] == [MINIMUM]


def test_a_member_gives_the_mac_to_another_agent_of_the_device(bill: Bill, ops: Ops) -> None:
    path, first, _task = member_scene(bill)
    _task_b, second = bill.meter.session()
    other = bill.scene.other_device
    announce(bill, other)
    _task_c, elsewhere = bill.meter.session(device=other)
    writer, reader = bill.scene.writer.browser, bill.scene.reader.browser
    booking_id = writer.post(path, json={"session_id": first, "hours": 24}).json()["booking"]["booking_id"]
    found = reader.get(path).json()
    takes = {agent["session_id"]: agent["takes_mac"] for agent in found["agents"]}
    assert takes == {first: True, second: True, elsewhere: False}
    holder = f"{path}/holder"
    assert reader.put(holder, json={"booking_id": booking_id, "session_id": second}).status_code == 403
    assert writer.put(holder, json={"booking_id": new_id(), "session_id": second}).status_code == 404
    refused = writer.put(holder, json={"booking_id": booking_id, "session_id": elsewhere})
    assert (refused.status_code, refused.json()["detail"]) == (409, {"reason": "other_device"})
    moved = writer.put(holder, json={"booking_id": booking_id, "session_id": second})
    assert moved.status_code == 200, moved.text
    assert [(h["session_id"], h["reason"]) for h in moved.json()["booking"]["holders"]] == [
        (first, "moved"),
        (second, None),
    ]
    # the same agent again changes nothing but is audited like every write
    same = writer.put(holder, json={"booking_id": booking_id, "session_id": second})
    assert len(same.json()["booking"]["holders"]) == 2
    assert len(bill.rows("SELECT 1 FROM hub.audit WHERE action = 'mac_booking.assign'")) == 2
    [listed] = bill.meter.state(bill.device)["mac_bookings"]
    assert (listed["holder_session_id"], listed["holder_seq"]) == (second, 2)
    # an agent's own mac.request takes it back with the next number
    _operation, taken = ask(ops, first)
    assert (taken["mac_booking"]["booking_id"], taken["mac_booking"]["holder_seq"]) == (booking_id, 3)


def test_a_member_books_only_on_a_device_that_carries_bookings(bill: Bill) -> None:
    bill.platform()
    bill.add_prices(price_list(runtime=SIZES))
    _task, session = bill.meter.session()
    path = f"/v1/workgroups/{bill.meter.desk.wg}/mac-booking"
    writer = bill.scene.writer.browser
    assert writer.get(path).json()["agents"][0]["takes_mac"] is False
    refused = writer.post(path, json={"session_id": session, "hours": 24})
    assert (refused.status_code, refused.json()["detail"]) == (409, {"reason": "no_mac"})
    assert bookings(bill) == []


def test_the_scheduler_prefers_the_device_of_the_workgroups_booking(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    wg = bill.meter.desk.wg
    now = bill.hub.clock()
    with bill.hub.pool.connection() as connection:
        assert store.device_of_live(connection, wg, now) is None
        before = load.inputs(connection, wg, now, 3600)
    ask(ops, session)
    with bill.hub.pool.connection() as connection:
        assert store.device_of_live(connection, wg, now) == bill.device.id
        assert store.device_of_live(connection, new_id(), now) is None
        assert store.device_of_live(connection, wg, now + timedelta(days=2)) is None
        after = load.inputs(connection, wg, now, 3600)
        # an operator's chosen device stays the preference
        chosen = load.inputs(connection, wg, now, 3600, pin=load.Pin(bill.scene.other_device.id, None))
        # the switch covers the preference: off (passed, or bound by the app), the booking's device is none
        passed_off = load.inputs(connection, wg, now, 3600, switches=Switches("prd"))
        passed_on = load.inputs(connection, wg, now, 3600, switches=Switches("local", frozenset({MAC_BOOKING})))
        load.bind(Switches("prd"))
        try:
            bound_off = load.inputs(connection, wg, now, 3600)
        finally:
            load.bind(bill.hub.config.features)
    assert bill.device.id in {candidate.device_id for candidate in after.candidates}
    assert before.preferred is None
    assert after.preferred == bill.device.id
    assert chosen.preferred != bill.device.id
    assert (passed_off.preferred, bound_off.preferred, passed_on.preferred) == (None, None, bill.device.id)


def test_an_empty_interval_carries_no_mac_runtime(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    ask(ops, session)
    now = bill.hub.clock()
    with bill.hub.pool.connection() as connection:
        wg, device = UUID(bill.meter.desk.wg), UUID(bill.device.id)
        moment = now + timedelta(minutes=1)
        assert mac.uncovered_ms(connection, wg, device, start=moment, end=moment, runtime_ms=0)[0] == 0
        later = now + timedelta(days=30)
        found = mac.uncovered_ms(connection, wg, device, start=later, end=later + timedelta(hours=1), runtime_ms=5)
        assert found == (5, None)
