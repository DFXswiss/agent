"""U-HUB-macbooking: a dedicated Mac booked by a workgroup for at least 24 hours (ADR-1106) - the decisions of the
registration of `mac.request` and `mac.release`, the start of a booking with the charge of its minimum period, the
runtime after it, a move between the workgroup's sessions without a new minimum, never another workgroup, the gating of
the switch, the runner's feature and billing, and the device-state section."""

from __future__ import annotations

from dataclasses import replace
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
from tests.platform.hub.billing.support import Bill, price_list
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, new_id

PACKAGES = {"per_hour": {"default": 1.44}, "per_package_hour": 0.072, "mac_packages": 12, "mac_minimum_hours": 24}
"""The price list of ADR-1085 with the minimum of ADR-1106: the Mac hour is 12 x 0.072 = 0.864 USD."""
MINIMUM = 20_736_000
"""24 Mac hours at 0.864 USD, in micro-USD (20.736 USD)."""
HOUR = 864_000
"""One Mac hour, in micro-USD."""


def announce(bill: Bill, device: Actor | None = None) -> None:
    bill.execute(
        "UPDATE hub.device SET features = array_append(features, 'mac.booking') WHERE id = %s",
        (device or bill.device).id,
    )


def scene(bill: Bill, *, prices: bool = True, platform: bool = True) -> None:
    if platform:
        bill.platform()
    if prices:
        bill.add_prices(price_list(runtime=PACKAGES))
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
    return bill.runtime(session, ms, vm_kind="mac", size="mac", vm_id="mac-0000abcd", **extra)


def charges(bill: Bill) -> list[tuple[int, Json]]:
    return [(amount, quantity) for kind, amount, _version, quantity in bill.charges() if kind == "runtime"]


def test_the_switch_is_on_in_development_and_off_in_staging_and_production(hub_config: Any) -> None:
    from agent_hub.features import load  # noqa: PLC0415

    found = load()
    assert [found.of(name).enabled(MAC_BOOKING) for name in ("dev", "stg", "prd", "local")] == [
        True,
        False,
        False,
        True,
    ]
    assert hub_config.features.enabled(MAC_BOOKING)


def test_the_first_request_books_the_mac_for_the_workgroup(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, session = bill.meter.session()
    now = bill.hub.clock()
    operation, answer = ask(ops, session, 60)
    order = answer["mac_booking"]
    assert answer["state"] == "accepted"
    assert set(order) == {"booking_id", "ends_at", "minimum_hours"}
    # the request asked for one hour; the booking lasts its minimum period of 24 hours
    assert (order["minimum_hours"], order["ends_at"]) == (24, format_time(now + timedelta(hours=24)))
    assert bookings(bill) == [("pending", 24, False, False, None)]
    assert holders(bill) == [(1, session, True, None)]
    assert bill.rows("SELECT operation_id::text, device_id::text FROM hub.mac_booking") == [(operation, bill.device.id)]
    # a longer request books longer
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
            store._assign(connection, booking, foreign, UUID(new_id()), now)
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
    ops.decide(session, "mac.release")
    assert bill.meter.state(bill.device)["mac_bookings"][0]["holder_session_id"] is None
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


def test_members_read_the_booking_and_end_it_only_after_the_minimum(bill: Bill, ops: Ops) -> None:
    scene(bill)
    wg = bill.meter.desk.wg
    path = f"/v1/workgroups/{wg}/mac-booking"
    writer, reader = bill.scene.writer.browser, bill.scene.reader.browser
    assert writer.get(path).json() == {"booking": None}
    _task, session = bill.meter.session()
    operation, answer = ask(ops, session)
    ops.finish(operation)
    booking_id = answer["mac_booking"]["booking_id"]
    found = reader.get(path)
    assert found.status_code == 200, found.text
    assert (found.json()["booking"]["booking_id"], found.json()["booking"]["state"]) == (booking_id, "active")
    early = writer.post(f"{path}/end", json={"booking_id": booking_id})
    assert (early.status_code, early.json()) == (409, {"error": "conflict", "detail": {"reason": "minimum_not_passed"}})
    assert writer.post(f"{path}/end", json={"booking_id": new_id()}).status_code == 404
    # a member without write access may read the booking but never end it
    assert reader.post(f"{path}/end", json={"booking_id": booking_id}).status_code == 403
    # the minimum period passed (moved in the store: the browser's sign-in would expire with the clock)
    passed = bill.hub.clock() - timedelta(seconds=1)
    bill.execute("UPDATE hub.mac_booking SET minimum_until = %s WHERE id = %s", passed, booking_id)
    ended = writer.post(f"{path}/end", json={"booking_id": booking_id})
    assert ended.status_code == 200, ended.text
    assert (ended.json()["booking"]["state"], ended.json()["booking"]["ended_by"]) == ("ended", bill.scene.writer.id)
    assert writer.get(path).json() == {"booking": None}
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


def test_the_mac_hour_is_derived_from_the_package_price() -> None:
    packages = prices.parse(price_list(runtime=PACKAGES))
    assert (packages.mac_hourly(), packages.minimum_hours()) == (Decimal("0.864"), 24)
    assert prices.mac_minimum_charge(packages) == MINIMUM
    assert prices.mac_charge(packages, 3_600_000) == HOUR
    # a list stored before prices the Mac by its size, and its minimum is the licence minimum
    older = prices.parse(price_list(runtime={"per_hour": {"mac": 1.44, "default": 1.44}}))
    assert (older.mac_hourly(), older.minimum_hours()) == (Decimal("1.44"), 24)
    assert prices.parse(price_list(runtime={**PACKAGES, "mac_minimum_hours": 48})).minimum_hours() == 48


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"mac_minimum_hours": 23}, "runtime.mac_minimum_hours must be a whole number from 24 to 10080"),
        ({"mac_minimum_hours": 24.5}, "runtime.mac_minimum_hours must be a whole number from 24 to 10080"),
        ({"mac_minimum_hours": True}, "runtime.mac_minimum_hours must be a whole number from 24 to 10080"),
        ({"mac_packages": 0}, "runtime.mac_packages must be a whole number from 1 to 64"),
        ({"per_package_hour": -1}, "runtime.per_package_hour must be a number from 0 to 1000"),
        ({"per_day": 1}, "runtime has the unknown key per_day"),
    ],
)
def test_the_price_list_refuses_a_wrong_mac_key(change: Json, message: str) -> None:
    with pytest.raises(prices.PriceListInvalid) as caught:
        prices.parse(price_list(runtime={**PACKAGES, **change}))
    assert str(caught.value) == message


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
