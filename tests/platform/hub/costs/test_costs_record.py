"""U-HUB-costs-record (ADR-1010 section 4): the computed costs per UTC hour (`hub.cost_hour`) are written by the
writers of the counters of ADR-477, in their transaction, with the same delta:

- the `usage` item: its tokens and `cost_micro_usd` delta to the hour of its request (its `at`, never after the receive
  time nor before the session's start - the hour of its real charge; the receive time without `at`), with the item's
  model, else the session's, else `''`; an empty delta adds no row;
- the `runtime` item: every `reservation_counter` row, split over the UTC hours of its interval by their length
  (largest remainder), each price's part over the hours its price was in force;
- the egress fold: the bytes of each final bucket to the hour of its start, at the price of that start;
- a failure after the counters rolls the hour rows back with them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.costs import record
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.monitoring import rollup
from agent_hub.usage import outbox as usage_outbox
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.costs.support import OPUS, SONNET, Costs
from tests.platform.hub.monitoring.support import insert_sample

GIB = 2**30


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


def _hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


def test_a_usage_item_without_a_time_adds_its_tokens_and_value_to_the_hour_of_its_request(costs: Costs) -> None:
    """An item without `at` was requested when the hub received it: the hour of its request is that of its receipt."""
    _task, session = costs.session(model=SONNET)
    costs.usage(session, OPUS, input_tokens=100, output_tokens=20, cache_read_tokens=5, cache_write_tokens=3,
                thinking_tokens=7, cost_micro_usd=1500)  # fmt: skip
    first = _hour(costs.now())
    # the session's model when the item names none; the same hour adds up
    costs.usage(session, input_tokens=10, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                thinking_tokens=0, cost_micro_usd=40)  # fmt: skip
    costs.usage(session, OPUS, input_tokens=1, output_tokens=1, cache_read_tokens=1, cache_write_tokens=1,
                thinking_tokens=100, cost_micro_usd=2)  # fmt: skip
    assert costs.cost_rows(session) == [
        (first, "tokens", OPUS, 0, 128 + 4, 1502, False),  # thinking tokens are no tokens of the sum
        (first, "tokens", SONNET, 0, 10, 40, False),
    ]
    # the next hour is a row of its own
    costs.hub.clock.advance(3600)
    costs.usage(session, OPUS, input_tokens=5, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                thinking_tokens=0, cost_micro_usd=9)  # fmt: skip
    assert costs.cost_rows(session)[-1] == (first + timedelta(hours=1), "tokens", OPUS, 0, 5, 9, False)
    # the hour rows mirror the counters exactly
    counted = costs.rows(
        "SELECT input_tokens + output_tokens + cache_read_tokens + cache_write_tokens, cost_micro_usd"
        " FROM hub.usage_counter WHERE session_id = %s",
        session,
    )
    assert counted == [
        (sum(row[4] for row in costs.cost_rows(session)), sum(row[5] for row in costs.cost_rows(session)))
    ]


def test_a_late_usage_item_books_its_tokens_at_the_hour_of_its_request_like_its_charge(costs: Costs) -> None:
    """A delayed outbox (review 1, defect 1): the computed tokens go to the hour of the request, as the real token
    charge of the same item does (`billing.outbox.book_tokens`), not to the hour the hub received the item."""
    costs.bill.platform()
    costs.bill.add_prices()
    _task, session = costs.session(model=OPUS)
    created = costs.now()  # 12:00:00.x
    costs.hub.clock.advance(3 * 3600)  # the items arrive three hours later
    delta = {"input_tokens": 10, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
             "thinking_tokens": 0, "cost_micro_usd": 5}  # fmt: skip
    requested = created + timedelta(minutes=30)
    for at in (
        requested,  # earlier than its receipt: its own hour
        created - timedelta(hours=1),  # before the session started: the session's start
        costs.now() + timedelta(hours=1),  # after its receipt: the receipt
    ):
        assert costs.bill.usage(session, tokens=delta, at=format_time(at)) == ("ok", None)
    assert costs.bill.usage(session, tokens=delta) == ("ok", None)  # no time: the receipt
    late = _hour(costs.now())
    assert [(row[0], row[4], row[5]) for row in costs.cost_rows(session)] == [
        (_hour(created), 20, 10),
        (late, 20, 10),
    ]
    # the real charges of the same items lie in the same hours
    charged = costs.rows(
        "SELECT date_trunc('hour', at AT TIME ZONE 'UTC') AT TIME ZONE 'UTC', count(*) FROM hub.charge"
        " WHERE session_id = %s GROUP BY 1 ORDER BY 1",
        session,
    )
    assert charged == [(_hour(created), 2), (late, 2)]
    assert record.request_time(late, None, created) == late


def test_a_usage_item_without_any_model_and_an_empty_delta(costs: Costs) -> None:
    _task, session = costs.session(model=None)
    costs.usage(session, input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                thinking_tokens=5, cost_micro_usd=0)  # fmt: skip
    assert costs.cost_rows(session) == []  # nothing that counts: no row
    costs.usage(session, input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                thinking_tokens=0, cost_micro_usd=3)  # fmt: skip
    costs.usage(session, input_tokens=2, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                thinking_tokens=0, cost_micro_usd=0)  # fmt: skip
    assert costs.cost_rows(session) == [(_hour(costs.now()), "tokens", "", 0, 2, 3, False)]


def test_a_runtime_item_is_split_over_its_hours_by_length(costs: Costs) -> None:
    now = costs.now()
    base = _hour(now) - timedelta(hours=2)
    vcpu = costs.price("vcpu", "0.036", base - timedelta(hours=1))
    memory = costs.price("memory", "0.0036", base - timedelta(hours=1))
    # a new vCPU price 20 minutes into the second hour
    later = costs.price("vcpu", "0.072", base + timedelta(minutes=80))
    _task, session = costs.session()
    # 10:40:00.001 to 11:40:00.000 of the scene's clock: 20 min less 1 ms, then 40 min; the session bore a third
    start, end = base + timedelta(minutes=40, milliseconds=1), base + timedelta(minutes=100)
    costs.runtime(session, start, end, ms=1_200_000, cpus=2, memory_mib=1024)
    hour_one, hour_two = base, base + timedelta(hours=1)
    found = costs.cost_rows(session)
    # held: 1 199 999 ms of hour one and 2 400 000 ms of hour two, a third each: 399 999.78 / 800 000.22 -> the
    # largest remainder (hour one) takes the rest
    assert [(row[0], row[4]) for row in found if row[1] == "held"] == [(hour_one, 400_000), (hour_two, 800_000)]
    # vCPU: the first price over [10:40:00.001, 11:20) - 1 199 999 ms and 1 200 000 ms -, the second over [11:20, 11:40)
    vcpu_rows = {(row[0], row[3]): row[4] for row in found if row[1] == "vcpu"}
    counters = dict(
        costs.rows(
            "SELECT price_id, quantity FROM hub.reservation_counter WHERE session_id = %s AND resource = 'vcpu'",
            session,
        )
    )
    assert set(vcpu_rows) == {(hour_one, vcpu), (hour_two, vcpu), (hour_two, later)}
    assert vcpu_rows[(hour_one, vcpu)] + vcpu_rows[(hour_two, vcpu)] == counters[vcpu]
    assert vcpu_rows[(hour_two, later)] == counters[later]
    assert vcpu_rows[(hour_one, vcpu)] == pytest.approx(counters[vcpu] / 2, abs=1)
    # every resource row adds up to its counter, none is lost or counted twice
    totals = dict(
        costs.rows(
            "SELECT resource || ':' || price_id, quantity FROM hub.reservation_counter WHERE session_id = %s", session
        )
    )
    summed: dict[str, int] = {}
    for _hour_start, source, _model, price, quantity, value, spread in found:
        assert (value, spread) == (0, False)
        summed[f"{source}:{price}"] = summed.get(f"{source}:{price}", 0) + quantity
    assert summed == totals
    assert totals[f"memory:{memory}"] == 1024 * 1_200_000


def test_a_runtime_item_is_at_most_one_hour_and_writes_a_bounded_number_of_hour_rows(costs: Costs) -> None:
    """Review 2, defect 2: one item writes at most two hour rows per resource and price. The base handler refuses an
    interval longer than one hour (`billing.outbox.MAX_INTERVAL`, the contract's bound; the runner sends a longer gap
    in pieces), before the extension writes a counter or an hour row; an item at the bound is booked as before."""
    now = costs.now()
    base = _hour(now) - timedelta(hours=3)
    costs.price("vcpu", "0.036", base - timedelta(hours=1))
    _task, session = costs.session()
    capacity = {"cpus": 2, "memory_mib": 1024, "disk_gib": 10}
    # at the bound: exactly one hour across a whole hour, booked in full over its two hours
    start = base + timedelta(minutes=30)
    costs.runtime(session, start, start + timedelta(hours=1), **capacity)
    found = costs.cost_rows(session)
    assert len(found) == 2 * 4  # held, vcpu, memory and disk: two hours each
    assert {row[0] for row in found} == {base, base + timedelta(hours=1)}
    counters = costs.rows("SELECT resource, quantity FROM hub.reservation_counter WHERE session_id = %s", session)
    assert dict(counters) == {"held": 3_600_000, "vcpu": 7_200_000, "memory": 1024 * 3_600_000, "disk": 36_000_000}
    # above the bound by one millisecond, and a year: refused, nothing recorded, the counters unchanged
    for begin, end in ((base - timedelta(milliseconds=1), base + timedelta(hours=1)), (now - timedelta(days=365), now)):
        extra = {"from": format_time(begin), "to": format_time(end)}
        answer = costs.bill.runtime(session, 1000, extra=extra, cpus=2, memory_mib=1024, disk_gib=10)
        assert answer == ("rejected", "request_invalid")
        assert costs.cost_rows(session) == found
        after = costs.rows("SELECT resource, quantity FROM hub.reservation_counter WHERE session_id = %s", session)
        assert after == counters


def test_the_largest_remainder_of_the_split() -> None:
    at = datetime(2026, 11, 21, 10, 59, 59, tzinfo=UTC)
    assert record.hours(at, at) == [(0, at, at)]
    two = record.hours(at, at + timedelta(seconds=2))
    assert two == [(0, at, at + timedelta(seconds=1)), (0, at + timedelta(seconds=1), at + timedelta(seconds=2))]
    whole = datetime(2026, 11, 21, 10, tzinfo=UTC)
    assert record.hours(whole, whole + timedelta(hours=1)) == [(0, whole, whole + timedelta(hours=1))]
    assert len(record.hours(whole, whole + timedelta(hours=3, milliseconds=1))) == 4
    # an empty interval on a whole hour: the loop finds no hour, the interval is still its one hour
    assert record.hours(whole, whole) == [(0, whole, whole)]


def test_a_zero_interval_runtime_goes_to_its_hour(bill: Bill) -> None:
    costs = Costs(bill)
    _task, session = costs.session()
    at = costs.now() - timedelta(minutes=1)
    whole = _hour(at) - timedelta(hours=1)
    assert record.hour_parts(5, at, at) == [(_hour(at), 5)]
    assert record.hour_parts(0, at, at + timedelta(hours=1)) == []
    [scope] = costs.rows("SELECT org_id, wg_id, task_id FROM hub.session WHERE id = %s", session)
    rows = {
        record.Reserved(hour, UUID(session), scope, source, 0): part
        for source, quantity, moment in (("held", 5, at), ("vcpu", 7, whole))
        for hour, part in record.hour_parts(quantity, moment, moment)
    }
    with costs.hub.pool.connection() as connection, connection.transaction():
        record.add_reserved(connection, rows)
        record.add_reserved(connection, {})
    assert costs.cost_rows(session) == [
        (whole, "vcpu", "", 0, 7, 0, False),
        (_hour(at), "held", "", 0, 5, 0, False),
    ]


def _balanced(costs: Costs, session: str) -> dict[str, int]:
    """The hour rows of the session add up to its `reservation_counter` rows, per resource and price: none lost or
    counted twice; the counters as `resource:price_id`."""
    totals = dict(
        costs.rows(
            "SELECT resource || ':' || price_id, quantity FROM hub.reservation_counter WHERE session_id = %s", session
        )
    )
    summed: dict[str, int] = {}
    for _hour_start, source, _model, price, quantity, _value, _spread in costs.cost_rows(session):
        assert quantity > 0
        summed[f"{source}:{price}"] = summed.get(f"{source}:{price}", 0) + quantity
    assert summed == totals
    return totals


def test_a_price_change_inside_a_millisecond_never_stops_the_outbox(costs: Costs) -> None:
    """Review 2 (noted): a market price may start at any microsecond (the operator's `now`), an item's times are whole
    milliseconds. A price starting inside an item of one millisecond left both parts shorter than a millisecond; the
    split returned one share for two periods and `record_reservation` raised, so the device's outbox stuck. Every such
    item is booked now, split by the exact length of its parts, and its hour rows add up to its counters."""
    base = _hour(costs.now()) - timedelta(hours=2)
    old = costs.price("vcpu", "0.036", base - timedelta(hours=1))
    new = costs.price("vcpu", "0.072", base + timedelta(minutes=10, microseconds=250))
    _task, session = costs.session()
    start = base + timedelta(minutes=10)
    costs.runtime(session, start, start + timedelta(milliseconds=1), cpus=2, memory_mib=1024)
    # 250 us of the old price, 750 us of the new: the one millisecond goes to the larger part, the old price gets none
    # the disk the item leaves out follows from its cores on an M6 device (15 GiB per core), unpriced here
    assert _balanced(costs, session) == {"held:0": 1, f"vcpu:{new}": 2, "memory:0": 1024, "disk:0": 30}
    assert old not in {row[3] for row in costs.cost_rows(session)}
    assert {row[0] for row in costs.cost_rows(session)} == {base}


def test_sub_millisecond_parts_across_a_whole_hour_and_two_price_changes(costs: Costs) -> None:
    """Two prices starting less than a millisecond before and after a whole hour: the middle period of the item
    crosses the hour with two parts shorter than a millisecond each (the hour split raised as well); the outer periods
    are shorter than a millisecond. Each is booked by its exact length, and the hours add up to the counters."""
    whole = _hour(costs.now()) - timedelta(hours=1)
    first = costs.price("vcpu", "0.036", whole - timedelta(hours=2))
    second = costs.price("vcpu", "0.048", whole - timedelta(microseconds=700))
    third = costs.price("vcpu", "0.060", whole + timedelta(microseconds=800))
    _task, session = costs.session()
    # [whole - 1 ms, whole + 2 ms): 300 us, 1 500 us (700 + 800 across the hour) and 1 200 us
    costs.runtime(session, whole - timedelta(milliseconds=1), whole + timedelta(milliseconds=2), cpus=1, memory_mib=1)
    totals = _balanced(costs, session)
    assert totals == {"held:0": 3, f"vcpu:{second}": 2, f"vcpu:{third}": 1, "memory:0": 3, "disk:0": 45}
    assert first not in {row[3] for row in costs.cost_rows(session)}
    hours = {(row[0], row[1], row[3]): row[4] for row in costs.cost_rows(session)}
    # the second price's two vCPU-ms: 700 us before the hour and 800 us after it -> one each
    assert hours[(whole - timedelta(hours=1), "vcpu", second)] == 1
    assert hours[(whole, "vcpu", second)] == 1
    # [whole - 1 ms, whole + 1 ms): 300 us, 1 500 us and 200 us - the middle period takes both milliseconds
    _task, other = costs.session()
    costs.runtime(other, whole - timedelta(milliseconds=1), whole + timedelta(milliseconds=1), cpus=4, memory_mib=1)
    assert _balanced(costs, other) == {"held:0": 2, f"vcpu:{second}": 8, "memory:0": 2, "disk:0": 120}
    assert {(row[0], row[4]) for row in costs.cost_rows(other) if row[1] == "vcpu"} == {
        (whole - timedelta(hours=1), 4),
        (whole, 4),
    }


def test_price_changes_at_the_edges_of_an_item_and_at_a_whole_hour(costs: Costs) -> None:
    """A price starting exactly at an item's start is the item's only price; one starting exactly at its end does not
    touch it; one starting at a whole hour splits the item there; an item of exactly one hour with two price changes
    keeps every millisecond. (An item of no length is no valid `runtime` item: its `runtime_ms` is positive.)"""
    base = _hour(costs.now()) - timedelta(hours=4)
    costs.price("vcpu", "0.036", base - timedelta(hours=1))
    at_start = costs.price("vcpu", "0.040", base + timedelta(minutes=30))
    at_end = costs.price("vcpu", "0.044", base + timedelta(minutes=40))
    _task, session = costs.session()
    costs.runtime(session, base + timedelta(minutes=30), base + timedelta(minutes=40), cpus=1, memory_mib=1)
    assert _balanced(costs, session) == {
        "held:0": 600_000,
        f"vcpu:{at_start}": 600_000,
        "memory:0": 600_000,
        "disk:0": 15 * 600_000,
    }
    # a price at the whole hour: the item's part before it and after it, each in its own hour
    hourly = costs.price("vcpu", "0.050", base + timedelta(hours=1))
    _task, crossing = costs.session()
    costs.runtime(crossing, base + timedelta(minutes=50), base + timedelta(minutes=70), cpus=1, memory_mib=1)
    assert _balanced(costs, crossing) == {
        "held:0": 1_200_000,
        f"vcpu:{at_end}": 600_000,
        f"vcpu:{hourly}": 600_000,
        "memory:0": 1_200_000,
        "disk:0": 15 * 1_200_000,
    }
    assert {(row[0], row[3]) for row in costs.cost_rows(crossing) if row[1] == "vcpu"} == {
        (base, at_end),
        (base + timedelta(hours=1), hourly),
    }
    # exactly one hour [09:40, 10:40), across 10:00, with two price changes off the millisecond inside it
    one = costs.price("vcpu", "0.060", base + timedelta(hours=1, minutes=50, microseconds=1))
    two = costs.price("vcpu", "0.070", base + timedelta(hours=2, minutes=10, microseconds=999))
    _task, hour_long = costs.session()
    start = base + timedelta(hours=1, minutes=40)
    costs.runtime(hour_long, start, start + timedelta(hours=1), ms=1_800_001, cpus=3, memory_mib=1)
    totals = _balanced(costs, hour_long)
    assert totals["held:0"] == totals["memory:0"] == 1_800_001
    assert totals["disk:0"] == 45 * 1_800_001
    assert set(totals) == {"held:0", "memory:0", "disk:0", f"vcpu:{hourly}", f"vcpu:{one}", f"vcpu:{two}"}
    assert totals[f"vcpu:{hourly}"] + totals[f"vcpu:{one}"] + totals[f"vcpu:{two}"] == 3 * 1_800_001
    # the middle price lies on both sides of 10:00
    assert {row[0] for row in costs.cost_rows(hour_long) if row[3] == one} == {
        base + timedelta(hours=1),
        base + timedelta(hours=2),
    }


def test_the_egress_fold_adds_each_bucket_to_its_hour(costs: Costs) -> None:
    now = costs.now()
    start = rollup.bucket_start(now - timedelta(hours=3, minutes=10))  # 08:50
    first = costs.price("egress", "0.12", start - timedelta(hours=1))
    second = costs.price("egress", "0.24", start + timedelta(minutes=10))  # from 09:00 on
    _task, session = costs.session()
    for index, sent in enumerate((GIB // 2, GIB, GIB + GIB // 4)):
        ts = start + timedelta(minutes=5 * index, seconds=1)  # 08:50, 08:55, 09:00
        insert_sample(costs.hub, "session", session, ts, costs.scene.device.id, net_tx_bytes=sent)
    with costs.hub.pool.connection() as connection:
        rollup.roll_up(connection, now + timedelta(hours=8))
    hour = _hour(start)
    assert costs.cost_rows(session) == [
        (hour, "egress", "", first, GIB, 0, False),  # 0.5 GiB at 08:50 and 0.5 GiB at 08:55
        (hour + timedelta(hours=1), "egress", "", second, GIB // 4, 0, False),
    ]
    counters = costs.rows(
        "SELECT price_id, quantity FROM hub.reservation_counter WHERE session_id = %s AND resource = 'egress'"
        " ORDER BY price_id",
        session,
    )
    assert counters == [(first, GIB), (second, GIB // 4)]
    # a second pass folds nothing again
    with costs.hub.pool.connection() as connection:
        rollup.roll_up(connection, now + timedelta(hours=9))
    assert len(costs.cost_rows(session)) == 2


def test_a_failed_item_leaves_neither_the_counters_nor_the_hours(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hour rows are written in the transaction of the counters: an item that fails after them leaves neither."""
    _task, session = costs.session(model=OPUS)

    def failing(*_args: Any) -> Any:
        raise HubError("forbidden")  # a step after the counters refuses the item

    monkeypatch.setattr(usage_outbox, "frame_later", failing)  # the handler's last step, after the counters
    assert costs.bill.usage(session) == ("rejected", "forbidden")
    assert costs.rows("SELECT count(*) FROM hub.usage_counter WHERE session_id = %s", session) == [(0,)]
    assert costs.cost_rows(session) == []
    monkeypatch.undo()
    costs.usage(session, input_tokens=1, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                thinking_tokens=0, cost_micro_usd=1)  # fmt: skip
    assert len(costs.cost_rows(session)) == 1
