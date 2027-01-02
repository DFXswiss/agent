"""U-HUB-billing (the ticks of a `runtime` item, ADR-062 section 3): an item that combines the measurements of a runner
costs, reserves and adds up to exactly what an item per measurement does, wherever a price begins or a Mac's minimum
ends; an item without ticks is one measurement, as before; ticks that are not the item are refused."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.consumption import prices as market
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.billing.support import Bill, Measured, combined, one_by_one, package_list
from tests.platform.hub.billing.test_packages import _mac_request
from tests.platform.hub.events.support import Json

SHARED: Measured = [(5000, 1667)] * 24
"""One of three sessions that share a VM."""
UNEVEN: Measured = [(5001, 2501)] * 12 + [(5000, 2500)] * 12
"""One of two, while the meter's ticks are not of one length."""
MIXED: Measured = [(5000, 5000)] * 8 + [(4987, 1663)] * 8 + [(5090, 2545)] * 8
"""A share that changes within the item: no runner of today sends it, the hub takes it all the same."""
MAC: Json = {"vm_kind": "mac", "vm_id": "mac-0000abcd", "size": "mac"}


def _length(measured: Measured) -> timedelta:
    return timedelta(milliseconds=sum(length for length, _share in measured))


def _scene(bill: Bill, document: Json) -> str:
    bill.platform()
    bill.add_prices(document)
    _task, session = bill.meter.session("platform")
    bill.hub.clock.advance(600)  # the items lie within one UTC hour, as a runner ends one there
    return session


def _priced(**runtime: Any) -> Json:
    document = package_list()
    document["runtime"].update(runtime)
    return document


def _market_price(bill: Bill, usd: str, start: datetime) -> None:
    source = {"provider": "Example Cloud", "product": "VM", "region": "Test", "url": "https://cloud.example/pricing"}
    with bill.hub.pool.connection() as connection, connection.transaction():
        market.add(connection, market.checked("vcpu", usd, source, "2026-11-20", start), start)


@pytest.mark.parametrize("price_begins", [None, 0, 1300], ids=["one-price", "on-a-tick", "within-a-tick"])
@pytest.mark.parametrize("measured", [SHARED, UNEVEN, MIXED], ids=["shared", "uneven", "mixed"])
def test_a_combined_item_costs_what_an_item_per_tick_costs(
    bill: Bill, measured: Measured, price_begins: int | None
) -> None:
    session = _scene(bill, package_list())
    begin = bill.hub.clock() - _length(measured)
    _market_price(bill, "0.036", begin - timedelta(hours=1))
    if price_begins is not None:
        change = begin + _length(measured[:12]) + timedelta(milliseconds=price_begins)
        bill.add_prices(_priced(per_package_hour=0.144), change, version=2)
        _market_price(bill, "0.072", change)
    wanted = bill.booked(one_by_one(1, session, begin, measured))
    assert bill.booked([combined(1, session, begin, measured)]) == wanted
    assert [row[1] for row in wanted["charges"]] == ([1] if price_begins is None else [1, 2])
    assert all(wanted.values())


def test_the_amounts_of_the_ticks_are_rounded_one_by_one(bill: Bill) -> None:
    """1,667 ms of a core at 0.072 USD per hour are 33.34 micro-USD: 24 of them are charged as 24 x 33. The same time
    without ticks is one measurement, the item of a runner that does not send them: 800.16, rounded once."""
    session = _scene(bill, package_list())
    begin = bill.hub.clock() - _length(SHARED)
    with_ticks = combined(1, session, begin, SHARED)
    without = combined(2, session, begin, SHARED)
    del without["body"]["ticks"]
    bill.meter.outbox.ok(with_ticks, without)
    assert [(amount, quantity["runtime_ms"]) for _k, amount, _v, quantity in bill.charges()] == [
        (792, 40_008),
        (800, 40_008),
    ]
    assert bill.pending() == 1592


def test_a_price_divides_an_item_by_its_ticks_and_not_by_its_mean(bill: Bill) -> None:
    session = _scene(bill, package_list())
    begin = bill.hub.clock() - _length(UNEVEN)
    bill.add_prices(_priced(per_package_hour=0.144), begin + _length(UNEVEN[:12]), version=2)
    bill.meter.outbox.ok(combined(1, session, begin, UNEVEN))
    found = [(version, quantity["runtime_ms"], amount) for _k, amount, version, quantity in bill.charges()]
    # 2,501 ms at 0.072 are 50.02 micro-USD, 2,500 ms at 0.144 are 100
    assert found == [(1, 30_012, 600), (2, 30_000, 1200)]


@pytest.mark.parametrize("ends", [0, 1300], ids=["on-a-tick", "within-a-tick"])
@pytest.mark.parametrize("measured", [SHARED, UNEVEN, MIXED], ids=["shared", "uneven", "mixed"])
def test_the_minimum_of_a_mac_divides_an_item_as_it_divides_an_item_per_tick(
    bill: Bill, measured: Measured, ends: int
) -> None:
    session = _scene(bill, _priced(mac_minimum_hours=24))
    begin = bill.hub.clock() - _length(measured)
    minimum_ends = begin + _length(measured[:12]) + timedelta(milliseconds=ends)
    _mac_request(bill, session, minimum_ends - timedelta(hours=24))
    wanted = bill.booked(one_by_one(1, session, begin, measured, **MAC))
    found = bill.booked([combined(1, session, begin, measured, **MAC)])
    assert found == wanted
    assert [row[2] for row in found["charges"]] == [False, True]
    if (measured, ends) == (UNEVEN, 0):
        assert found["charges"][0][3:] == (7200, 30_000)  # 12 x 2,500 ms at 0.864 USD per hour


@pytest.mark.parametrize("later_minimum", [0, 48])
def test_a_list_that_begins_within_an_item_leaves_the_minimum_its_first_ticks_booked(
    bill: Bill, later_minimum: int
) -> None:
    session = _scene(bill, _priced(mac_minimum_hours=24))
    begin = bill.hub.clock() - _length(UNEVEN)
    _mac_request(bill, session, begin)
    bill.add_prices(_priced(mac_minimum_hours=later_minimum), begin + _length(UNEVEN[:12]), version=2)
    wanted = bill.booked(one_by_one(1, session, begin, UNEVEN, **MAC))
    assert bill.booked([combined(1, session, begin, UNEVEN, **MAC)]) == wanted
    assert [row[1:] for row in wanted["charges"]] == [(1, True, 20_736_000, 24 * 3_600_000)]


def test_a_push_that_needs_what_the_hub_does_not_take_is_refused_without_a_receipt(bill: Bill) -> None:
    """The runner relies on it when a hub goes back to an older version: a push that names a need is taken or refused as
    a whole, so the same item pushed again is answered `replayed` only when it was charged. An older hub does not know
    the field itself, which is refused like any other unknown one."""
    session = _scene(bill, package_list())
    outbox, sent = bill.meter.outbox, combined(1, session, bill.hub.clock() - _length(UNEVEN), UNEVEN)
    client = outbox.fleet.client(outbox.device)

    def push(*, valid: bool = True, **named: Any) -> tuple[int, Any]:
        bill.hub.clock.advance(0.3)
        options = {} if valid else {"extensions": {"contract": False}}
        answer = client.post("/v1/device/outbox", json={"items": [sent], **named}, **options)
        return answer.status_code, answer.json()

    unknown: list[Json] = [{"needs": ["tocks"]}, {"needs": ["ticks", "tocks"]}, {"needs": []}, {"needs": None}]
    twice: list[Json] = [{"needs": ["ticks", "ticks"]}, {"needs": ["cache", "ticks", "cache"]}]
    for named in [*unknown, *twice, {"wants": ["ticks"]}]:
        status, answer = push(valid=False, **named)
        assert (status, answer["error"]) == (400, "request_invalid")
        assert (outbox.receipts(), outbox.position(), bill.charges()) == ([], 0, [])
    assert push(needs=["ticks"]) == (200, {"acked_through": 1, "results": [{"origin_seq": 1, "status": "ok"}]})
    charges = bill.charges()
    assert len(charges) == 1
    # the field is no part of the item: pushed again without it, the item is the same
    assert push() == (200, {"acked_through": 1, "results": [{"origin_seq": 1, "status": "replayed"}]})
    assert bill.charges() == charges


@pytest.mark.parametrize(
    ("runtime_ms", "ticks"),
    [
        (9_000, [[5000, 5000], [4000, 4000]]),  # shorter than the interval
        (10_000, [[5000, 5000], [6000, 5000]]),  # longer than it
        (9_000, [[5000, 5000], [5000, 5000]]),  # more than the runtime
        (10_000, [[5000, 4000], [5000, 5000]]),  # less than it
        (10_000, [[4000, 5000], [6000, 5000]]),  # a share longer than its tick
        (10_000, [[10_000, 10_000]]),
        (10_000, [[5000, 5000], [5000, 5000, 0]]),
        (10_000, []),
        (10_000, None),
    ],
)
def test_ticks_that_are_not_the_item_are_refused(bill: Bill, runtime_ms: int, ticks: Any) -> None:
    session = _scene(bill, package_list())
    now = bill.hub.clock()
    interval = {"from": format_time(now - timedelta(seconds=10)), "to": format_time(now)}
    answer = bill.runtime(session, runtime_ms=runtime_ms, extra={**interval, "ticks": ticks}, valid=False)
    assert answer == ("rejected", "request_invalid")
    assert bill.charges() == []
    assert bill.rows("SELECT 1 FROM hub.reservation_counter") == []
