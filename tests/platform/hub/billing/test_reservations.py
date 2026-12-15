"""U-HUB-equivalent (ADR-477 section 7): the USD equivalent of a task at market prices - the capacity a VM reserved
for a session, recorded from the `runtime` items of every device and priced at the market price of its time.

- a VM shared by two sessions: the parts add up to the VM's capacity over its time, and to the task's total;
- a price change whose valid-from lies inside an item's interval: the interval is split by length, each part keeps
  its price;
- a resource without a price (disk, a dedicated Mac): its quantity is shown and left out of the total;
- rounding: the micro-USD of a counter row is rounded once over its summed quantity (half away from zero);
- an item of an older runner without capacity: a work VM's size, a workgroup VM only its held time;
- an org device's items count too (nothing is charged);
- the list order `equivalent`, the admin route of the price list, and the operator CLI with its audit row.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from agent_hub import cli as hub_cli
from agent_hub import vm_size
from agent_hub.consumption import cli, prices, read, unheld
from agent_hub.consumption.outbox import capacity
from agent_hub.consumption.routes import market_prices
from agent_hub.crypto.encoding import format_time
from agent_hub.outbox.bodies import RuntimeBody
from tests.platform.hub.billing.support import Bill, package_list
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.orgs.support import new_id

SOURCE = {
    "provider": "Example Cloud",
    "product": "General-purpose VM, on-demand",
    "region": "Test region",
    "url": "https://cloud.example/pricing",
}


def _price(bill: Bill, resource: str, usd: str, valid_from: datetime) -> int:
    entry = prices.checked(resource, usd, SOURCE, "2026-11-20", valid_from)
    with bill.hub.pool.connection() as connection, connection.transaction():
        return prices.add(connection, entry, valid_from)


def _second_session(bill: Bill, session: str) -> str:
    other = new_id()
    bill.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, state, created_at FROM hub.session"
        " WHERE id = %s",
        other,
        session,
    )
    return other


def _consumption(bill: Bill, task: str) -> dict[str, Any]:
    with bill.hub.pool.connection() as connection:
        return read.task_consumption(connection, UUID(task), bill.hub.clock())


def _equivalent_figure(bill: Bill, task: str) -> int:
    figures = read.order_figures(bill.hub.clock())
    query = f"WITH {read.LIVE} SELECT {figures['equivalent']} FROM {read.ORDER_FROM} WHERE t.id = %s"
    return int(bill.rows(query, task)[0][0])


def test_a_shared_vm_priced_at_the_price_of_its_time(bill: Bill) -> None:
    now = bill.hub.clock()
    first_vcpu = _price(bill, "vcpu", "0.036", now - timedelta(hours=2))
    second_vcpu = _price(bill, "vcpu", "0.072", now - timedelta(seconds=15))  # inside the interval
    memory = _price(bill, "memory", "0.0036", now - timedelta(hours=2))
    task, first = bill.meter.session("platform")
    second = _second_session(bill, first)
    capacity_fields: dict[str, Any] = {"cpus": 4, "memory_mib": 8192, "disk_gib": 100}
    # the workgroup VM held by both sessions for 30 s ending now: the meter gives each half of it
    interval = {"from": format_time(now - timedelta(seconds=30)), "to": format_time(now)}
    for session in (first, second):
        assert bill.runtime(session, 30_000, runtime_ms=15_000, extra=interval, **capacity_fields) == ("ok", None)
    rows = bill.rows(
        "SELECT session_id::text, resource, price_id, quantity FROM hub.reservation_counter ORDER BY 1, 2, 3"
    )
    for session in (first, second):
        mine = {(resource, price): quantity for sid, resource, price, quantity in rows if sid == session}
        assert mine == {
            ("disk", 0): 100 * 15_000,  # no disk price: kept without one
            ("held", 0): 15_000,
            ("memory", memory): 8192 * 15_000,
            ("vcpu", first_vcpu): 4 * 7_500,  # 15 s before the new price ...
            ("vcpu", second_vcpu): 4 * 7_500,  # ... and 15 s after it
        }
    # the parts add up to the VM: 4 vCPUs for 30 s
    assert sum(quantity for _s, resource, _p, quantity in rows if resource == "vcpu") == 4 * 30_000
    body = _consumption(bill, task)
    per_session = [session["equivalent"] for session in body["sessions"]]
    for equivalent in per_session:
        # vCPU: 30 000 vCPU-ms at 0.036 = 300 micro-USD, 30 000 at 0.072 = 600; memory: 8 GiB x 15 s at 0.0036 = 120
        assert equivalent["total_micro_usd"] == 1020
        assert equivalent["unpriced"] == ["disk"]
        assert equivalent["held_ms"] == 15_000
        disk = next(item for item in equivalent["resources"] if item["resource"] == "disk")
        assert disk["amount_micro_usd"] == 0
        assert disk["unpriced_quantity"] == disk["quantity"] == pytest.approx(100 * 15_000 / (730 * 3_600_000))
    total = body["total"]["equivalent"]
    assert total["total_micro_usd"] == sum(item["total_micro_usd"] for item in per_session) == 2040
    vcpu = next(item for item in total["resources"] if item["resource"] == "vcpu")
    assert (vcpu["unit"], vcpu["quantity"], vcpu["amount_micro_usd"]) == ("vcpu_hour", 120_000 / 3_600_000, 1800)
    assert _equivalent_figure(bill, task) == 2040
    # the tokens' comparison value is part of it
    bill.execute(
        "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, cost_micro_usd, cost_basis, updated_at)"
        " VALUES (%s, 1, 10, 5000, 'list_price', now())",
        first,
    )
    assert _consumption(bill, task)["total"]["equivalent"]["total_micro_usd"] == 7040
    assert _equivalent_figure(bill, task) == 7040
    # a price added later does not change what was priced
    _price(bill, "disk", "0.1", now + timedelta(days=1))
    assert _consumption(bill, task)["total"]["equivalent"]["total_micro_usd"] == 7040


def test_rounding_once_over_the_summed_quantity(bill: Bill) -> None:
    now = bill.hub.clock()
    _price(bill, "vcpu", "0.036", now - timedelta(hours=1))
    task, session = bill.meter.session("platform")
    # 50 vCPU-ms at 0.036 USD per vCPU-hour = 0.5 micro-USD: rounded once, half away from zero
    for _ in range(50):
        assert bill.runtime(session, 1, cpus=1, memory_mib=512) == ("ok", None)
    equivalent = _consumption(bill, task)["total"]["equivalent"]
    vcpu = next(item for item in equivalent["resources"] if item["resource"] == "vcpu")
    # the disk follows from the cores (15 GiB per core of class M6) and has no price here either
    assert (vcpu["amount_micro_usd"], equivalent["unpriced"]) == (1, ["disk", "memory"])


def test_a_part_of_no_time_is_not_recorded(bill: Bill) -> None:
    """1 ms split over two prices: one part gets the millisecond, the other none and no row."""
    now = bill.hub.clock()
    _price(bill, "vcpu", "0.036", now - timedelta(hours=1))
    later = _price(bill, "vcpu", "0.072", now - timedelta(milliseconds=600))
    _task, session = bill.meter.session("platform")
    interval = {"from": format_time(now - timedelta(seconds=1)), "to": format_time(now)}
    assert bill.runtime(session, 1000, runtime_ms=1, cpus=1, memory_mib=512, extra=interval) == ("ok", None)
    rows = bill.rows("SELECT resource, price_id, quantity FROM hub.reservation_counter WHERE resource = 'vcpu'")
    assert rows == [("vcpu", later, 1)]  # the larger part (600 ms of 1000) gets the millisecond


def test_a_counter_row_written_before_is_only_added_to(bill: Bill) -> None:
    """A row an earlier split wrote keeps its stored quantity: nothing is recomputed, a later item only adds its share
    to it (ADR-1010 section 4)."""
    now = bill.hub.clock()
    first = _price(bill, "vcpu", "0.036", now - timedelta(hours=1))
    later = _price(bill, "vcpu", "0.072", now - timedelta(milliseconds=600))
    _task, session = bill.meter.session("platform")
    # the stored values of an earlier item, as an earlier split wrote them (one millisecond off its exact share)
    for resource, price_id, quantity in (("held", 0, 4_095), ("vcpu", first, 2 * 4_094)):
        bill.execute(
            "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
            " VALUES (%s, 'vm-0000abcd', 'session', %s, %s, %s)",
            session,
            resource,
            price_id,
            quantity,
        )
    interval = {"from": format_time(now - timedelta(seconds=1)), "to": format_time(now)}
    assert bill.runtime(session, 1000, cpus=2, memory_mib=512, extra=interval) == ("ok", None)
    rows = bill.rows(
        "SELECT resource, price_id, quantity FROM hub.reservation_counter"
        " WHERE session_id = %s AND resource IN ('held', 'vcpu') ORDER BY 1, 2",
        session,
    )
    assert rows == [
        ("held", 0, 4_095 + 1_000),
        ("vcpu", first, 2 * 4_094 + 2 * 400),  # the old value plus the new share (400 ms of 1000 before the change)
        ("vcpu", later, 2 * 600),
    ]


def test_macs_old_runners_and_org_devices(bill: Bill) -> None:
    task, session = bill.meter.session("platform")  # an org device: nothing is charged, the equivalent counts
    assert bill.runtime(session, 60_000, vm_id="mac-0a1b2c3d", vm_kind="mac", size="mac") == ("ok", None)
    assert bill.runtime(session, 60_000, vm_id="wvm-0a1b2c3d", vm_kind="work", size="large") == ("ok", None)
    # a workgroup VM of an older runner without its capacity: the former device default of 4 cores, 8 GiB, 20 GiB
    assert bill.runtime(session, 60_000) == ("ok", None)
    assert bill.charges() == []
    equivalent = _consumption(bill, task)["total"]["equivalent"]
    found = {item["resource"]: item for item in equivalent["resources"]}
    assert found["mac"]["unpriced_quantity"] == pytest.approx(60_000 / 3_600_000)
    assert found["vcpu"]["quantity"] == pytest.approx((8 + 4) * 60_000 / 3_600_000)  # the size `large`, the default
    assert found["disk"]["quantity"] == pytest.approx((100 + 20) * 60_000 / (730 * 3_600_000))
    assert (equivalent["held_ms"], equivalent["total_micro_usd"]) == (180_000, 0)
    assert equivalent["unpriced"] == ["disk", "mac", "memory", "vcpu"]  # the test clock lies before every price


PATHS: list[tuple[str, dict[str, Any]]] = [
    # a workgroup VM, also of a subagent (a child session holds a share of it), a work VM (a session's, a task's, a
    # test run's and a platform browser's are `work`), a CI VM and a whole Mac mini
    ("session", {"vm_id": "vm-0000abcd"}),
    ("work", {"vm_id": "wvm-0a1b2c3d"}),
    ("ci", {"vm_id": "wvm-0a1b2c3e"}),
    ("mac", {"vm_id": "mac-0a1b2c3d", "size": "mac"}),
]


@pytest.mark.parametrize(("device_kind", "vm_class"), [("platform", "M6"), ("platform", "M5"), ("org", "M6")])
def test_every_path_records_its_consumption_with_its_usd_equivalent(
    bill: Bill, device_kind: str, vm_class: str
) -> None:
    """Owner decision of 2026-12-14: whenever capacity is consumed, its consumption is recorded with its USD equivalent
    at the market prices - on a platform device and on a device of an organization, of class M6 and M5, charged or not;
    the real cost (a charge against the credit) is kept apart: only a platform device of class M6 is charged for a Lima
    VM, a dedicated Mac on every platform device."""
    now = bill.hub.clock()
    for resource, usd in (("vcpu", "0.02290217"), ("memory", "0.003069707"), ("disk", "0.10"), ("mac", "0.65")):
        _price(bill, resource, usd, now - timedelta(hours=2))
    if device_kind == "platform":
        bill.platform()
    bill.execute("UPDATE hub.device SET vm_class = %s WHERE id = %s", vm_class, bill.device.id)
    bill.add_prices(package_list(), valid_from=now - timedelta(hours=2))
    task, session = bill.meter.session("platform")
    hour = {"from": format_time(now - timedelta(hours=1)), "to": format_time(now)}
    for kind, fields in PATHS:
        capacity_fields = {} if kind == "mac" else {"cpus": 4, "memory_mib": vm_size.memory_mib(4, vm_class)}
        body = {**hour, "vm_kind": kind, **fields, **capacity_fields}
        assert bill.runtime(session, 3_600_000, size=fields.get("size"), extra=body, valid=False) == ("ok", None)
    # 20261215132200_runner_usage_hour: the CI VM is remembered at its first item, whoever bore it and whatever charged
    with bill.hub.pool.connection() as connection:
        found_ci = connection.execute("SELECT vm_id, session_id::text, seen_at FROM hub.ci_vm").fetchall()
    assert found_ci == [("wvm-0a1b2c3e", session, now - timedelta(hours=1))]
    equivalent = _consumption(bill, task)["total"]["equivalent"]
    assert equivalent["unpriced"] == []
    found = {item["resource"]: item["amount_micro_usd"] for item in equivalent["resources"]}
    # three Lima VMs of 4 cores for an hour, each with the RAM and disk per core of the class, and one Mac hour
    memory_gib = vm_size.memory_mib(4, vm_class) // 1024
    # micro-USD, rounded once per VM's counter row
    assert found["vcpu"] == 3 * round(4 * 22_902.17)
    assert found["memory"] == 3 * round(memory_gib * 3_069.707)
    assert found["disk"] == 3 * round(vm_size.disk_gib(4, vm_class) * 100_000 / 730)
    assert found["mac"] == 650_000
    charged = [quantity.get("vm_kind") for _k, _amount, _v, quantity in bill.charges()]
    if device_kind == "org":
        assert charged == []
    elif vm_class == "M5":
        assert charged == ["mac"]
    else:
        assert charged == ["session", "work", "ci", "mac"]


MAC = "mac-0a1b2c3d"


def _push(bill: Bill, body: dict[str, Any], *, valid: bool = True) -> tuple[str, str | None]:
    if valid:
        return bill.meter.status("runtime", body)
    response = bill.meter.push("runtime", body, extensions={"contract": False})
    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    return result["status"], result.get("error")


@pytest.mark.parametrize("vm_class", ["M6", "M5"])
def test_vms_no_session_held_are_computed_by_their_bearer(bill: Bill, vm_class: str) -> None:
    """Owner decision of 2026-12-14: a VM no session held consumes all the same - a workgroup VM idle before its stop,
    a VM of the warm pool, a dedicated Mac between tasks. Each item names its bearer; the hub records its consumption
    with its USD equivalent by that bearer and charges nothing (no session bears it), on a platform device of either
    class."""
    now = bill.hub.clock()
    for resource, price in (("vcpu", "0.02290217"), ("memory", "0.003069707"), ("disk", "0.10"), ("mac", "0.65")):
        _price(bill, resource, price, now - timedelta(hours=2))
    bill.platform()
    bill.execute("UPDATE hub.device SET vm_class = %s WHERE id = %s", vm_class, bill.device.id)
    bill.add_prices(package_list(), valid_from=now - timedelta(hours=2))
    _task, session = bill.meter.session("platform")
    wg = str(bill.rows("SELECT wg_id FROM hub.session WHERE id = %s", session)[0][0])
    hour = {"from": format_time(now - timedelta(hours=1)), "to": format_time(now), "runtime_ms": 3_600_000}
    lima = {"cpus": 4, "memory_mib": vm_size.memory_mib(4, vm_class), "vm_class": vm_class}
    items: dict[str, dict[str, Any]] = {
        "workgroup": {"bearer_kind": "workgroup", "wg_id": wg, "vm_id": "vm-0000abcd", "vm_kind": "session", **lima},
        "device": {"bearer_kind": "device", "device_id": bill.device.id, "vm_id": "wvm-0a1b2c3d", "vm_kind": "work"},
        "mac": {"bearer_kind": "mac", "mac_id": MAC, "vm_id": MAC, "vm_kind": "mac", "size": "mac"},
    }
    items["device"].update(lima)
    for body in items.values():
        assert _push(bill, {**hour, **body}) == ("ok", None)
    # no session bore them: nothing charged, no session's counter
    assert bill.charges() == []
    assert bill.rows("SELECT count(*) FROM hub.reservation_counter")[0][0] == 0
    with bill.hub.pool.connection() as connection:
        found = unheld.totals(connection, now - timedelta(hours=3), now + timedelta(hours=1))
    usd: dict[tuple[str, str], int] = {}
    for row in found:
        assert row["vm_class"] == vm_class  # the hub's record of the device
        usd[(row["bearer_kind"], row["resource"])] = row["micro_usd"]
    memory_gib = vm_size.memory_mib(4, vm_class) // 1024
    for kind in ("workgroup", "device"):
        # rounded once per hour row: an hour that crosses a whole hour is two rows
        assert usd[(kind, "vcpu")] == pytest.approx(4 * 22_902.17, abs=1)
        assert usd[(kind, "memory")] == pytest.approx(memory_gib * 3_069.707, abs=1)
        assert usd[(kind, "disk")] == pytest.approx(vm_size.disk_gib(4, vm_class) * 100_000 / 730, abs=1)
        assert usd[(kind, "held")] == 0
    assert usd[("mac", "mac")] == pytest.approx(650_000, abs=1)
    assert {row["quantity"] for row in found if row["resource"] == "held"} == {3_600_000}


def test_the_bearer_of_an_item_is_checked(bill: Bill) -> None:
    _task, session = bill.meter.session("platform")
    wg = str(bill.rows("SELECT wg_id FROM hub.session WHERE id = %s", session)[0][0])
    now = bill.hub.clock()
    base = {"from": format_time(now - timedelta(seconds=30)), "to": format_time(now), "runtime_ms": 30_000, "cpus": 2}
    workgroup = {**base, "bearer_kind": "workgroup", "vm_id": "vm-0000abcd", "vm_kind": "session"}
    # a workgroup of no org the device serves, another device: refused
    assert _push(bill, {**workgroup, "wg_id": new_id()}) == ("rejected", "forbidden")
    device = {**base, "bearer_kind": "device", "vm_id": "wvm-0a1b2c3d", "vm_kind": "work", "device_id": new_id()}
    assert _push(bill, device) == ("rejected", "forbidden")
    # exactly the id of the bearer: none, two, or one of another kind is invalid
    for body in (
        workgroup,
        {**workgroup, "wg_id": wg, "session_id": session},
        {**base, "session_id": session, "wg_id": wg, "vm_id": "vm-0000abcd", "vm_kind": "session"},
        {**workgroup, "wg_id": wg, "vm_kind": "work"},  # a workgroup bears only its workgroup VM
        {**base, "bearer_kind": "mac", "mac_id": "mac-0a1b2c3e", "vm_id": MAC, "vm_kind": "mac", "size": "mac"},
        {**base, "bearer_kind": "device", "device_id": bill.device.id, "vm_id": MAC, "vm_kind": "mac"},
        {**workgroup, "wg_id": wg, "triggered_by": session},
    ):
        assert _push(bill, body, valid=False) == ("rejected", "request_invalid"), body
    # an older runner names no bearer: a session's item, as before
    assert _push(bill, {**base, "session_id": session, "vm_id": "vm-0000abcd", "vm_kind": "session"}) == ("ok", None)
    assert _push(bill, {**workgroup, "wg_id": wg}) == ("ok", None)


def test_capacity_of_an_item() -> None:
    def body(**fields: Any) -> RuntimeBody:
        base = {
            "session_id": "01930028-0000-7000-8000-000000000028",
            "vm_id": "vm-0000abcd",
            "vm_kind": "session",
            "size": "session",
            "from": "2026-11-21T11:59:00.000Z",
            "to": "2026-11-21T12:00:00.000Z",
            "runtime_ms": 1000,
        }
        return RuntimeBody.model_validate(base | fields)

    # every VM has a capacity, so every consumption has its USD equivalent (owner decision of 2026-12-14): a workgroup
    # VM of an older runner the former device default, an unknown former size the largest one
    assert capacity(body()) == {"vcpu": 4, "memory": 8192, "disk": 20}
    assert capacity(body(cpus=2, memory_mib=4096)) == {"vcpu": 2, "memory": 4096, "disk": 30}
    assert capacity(body(cpus=2, memory_mib=4096, disk_gib=20)) == {"vcpu": 2, "memory": 4096, "disk": 20}
    assert capacity(body(vm_kind="work", size="xlarge")) == {"vcpu": 16, "memory": 32768, "disk": 200}
    assert capacity(body(vm_kind="work", size="tiny")) == {"vcpu": 16, "memory": 32768, "disk": 200}
    # a part the item leaves out follows from the cores and the class of the device
    assert capacity(body(cpus=4)) == {"vcpu": 4, "memory": 8192, "disk": 60}
    assert capacity(body(cpus=4), "M5") == {"vcpu": 4, "memory": 8192, "disk": 50}  # the table of M5
    assert capacity(body(cpus=16), "M5") == {"vcpu": 16, "memory": 49152, "disk": 200}
    # a device without a class: 2 GiB and 15 GiB per core, never the table of a fallback class (ADR-1085 D16)
    assert capacity(body(cpus=16), None) == {"vcpu": 16, "memory": 32768, "disk": 240}
    assert capacity(body(cpus=4), "M9") == {"vcpu": 4, "memory": 8192, "disk": 60}  # a name the catalogue lacks
    assert capacity(body(vm_kind="mac", size="mac", cpus=8, memory_mib=8192)) == {"mac": 1}
    # the capacity is left out or a number, never null (the contract has no null for it)
    for name in ("cpus", "memory_mib", "disk_gib"):
        with pytest.raises(ValueError, match="an optional field is null"):
            body(**{name: None})


def test_periods_and_shares() -> None:
    start = datetime.fromisoformat("2026-11-21T12:00:00+00:00")
    end = start + timedelta(seconds=3)
    third = start + timedelta(seconds=1)
    periods = [(1, start, third), (2, third, end)]
    assert prices.shares(10, periods) == [(1, 3), (2, 7)]
    assert prices.shares(2, [(0, start, start)]) == [(0, 2)]
    assert sum(share for _id, share in prices.shares(1001, [(1, start, third), (2, third, end)])) == 1001
    # one share per period, also for parts shorter than a millisecond (a price may start at any microsecond): split by
    # their exact length, never one share for several periods
    quarter = start + timedelta(microseconds=250)
    assert prices.shares(1, [(1, start, quarter), (2, quarter, start + timedelta(milliseconds=1))]) == [(1, 0), (2, 1)]
    assert prices.shares(4, [(1, start, quarter), (2, quarter, start + timedelta(milliseconds=1))]) == [(1, 1), (2, 3)]
    # parts of whole milliseconds are measured exactly: the float measure of the split before cut 4 095 ms to 4 094
    first = start + timedelta(milliseconds=4095)
    last = start + timedelta(milliseconds=8691)
    assert prices.shares(8691, [(1, start, first), (2, first, last)]) == [(1, 4095), (2, 4596)]
    # two price changes inside one item: the float measure lost a millisecond on two parts and the largest remainder
    # gave both to the first one (233 200 / 61 308 / 26 499); one part moves by one millisecond per price change, the
    # item's total stays the same
    one = start + timedelta(microseconds=233_198_537)
    two = one + timedelta(microseconds=61_308_873)
    three = two + timedelta(microseconds=26_499_590)
    split = prices.shares(321_007, [(1, start, one), (2, one, two), (3, two, three)])
    assert split == [(1, 233_198), (2, 61_309), (3, 26_500)]
    # periods of no length at all: the whole total to the last one, a share of nothing to every other one
    assert prices.shares(3, [(1, start, start), (2, start, start)]) == [(1, 0), (2, 3)]
    # a period that ends before it starts counts as no length
    assert prices.shares(5, [(1, third, start), (2, start, end)]) == [(1, 0), (2, 5)]


def test_price_entries_are_checked_and_never_back_dated(bill: Bill) -> None:
    now = bill.hub.clock()
    cases = [
        (("gpu", "1"), "resource must be one of"),
        (("vcpu", "x"), "price must be a number"),
        (("vcpu", "-1"), "price must be a number from 0"),
        (("vcpu", "0.0000000000001"), "at most 12 decimals"),
        (("vcpu", "NaN"), "price must be a number from 0"),
    ]
    for (resource, usd), message in cases:
        with pytest.raises(prices.PriceInvalid, match=message):
            prices.checked(resource, usd, SOURCE, "2026-11-20", now)
    with pytest.raises(prices.PriceInvalid, match="provider must name the source"):
        prices.checked("vcpu", "1", {**SOURCE, "provider": " "}, "2026-11-20", now)
    with pytest.raises(prices.PriceInvalid, match="url must be the https address"):
        prices.checked("vcpu", "1", {**SOURCE, "url": "http://cloud.example"}, "2026-11-20", now)
    with pytest.raises(prices.PriceInvalid, match="read-on must be the day"):
        prices.checked("vcpu", "1", SOURCE, "yesterday", now)
    entry = prices.checked("vcpu", "1", SOURCE, "2026-11-20", now - timedelta(seconds=1))
    with bill.hub.pool.connection() as connection, pytest.raises(prices.PriceInvalid, match="must not lie in the past"):
        prices.add(connection, entry, now)
    future = prices.checked("vcpu", "1", SOURCE, "2026-11-22", now)
    with bill.hub.pool.connection() as connection, pytest.raises(prices.PriceInvalid, match="read-on must not"):
        prices.add(connection, future, now)
    _price(bill, "vcpu", "1", now)
    with bill.hub.pool.connection() as connection, pytest.raises(prices.PriceInvalid, match="already valid"):
        prices.add(connection, prices.checked("vcpu", "2", SOURCE, "2026-11-20", now), now)


def test_the_price_list_for_admins(bill: Bill) -> None:
    now = bill.hub.clock()
    price_id = _price(bill, "mac", "0.65", now)
    with bill.hub.pool.connection() as connection:
        listed = market_prices(connection, now)
    assert listed["currency"] == "USD"
    mine = next(entry for entry in listed["prices"] if entry["price_id"] == price_id)
    assert mine == {
        "price_id": price_id,
        "resource": "mac",
        "unit": "hour",
        "price_usd": "0.65",
        "source": SOURCE,
        "read_on": "2026-11-20",
        "valid_from": format_time(now),
        "created_at": format_time(now),
    }
    # the seeded entries (2026-12-02) are not in force yet at the test clock
    assert listed["in_force"] == {"vcpu": None, "memory": None, "disk": None, "egress": None, "mac": price_id}
    assert {entry["resource"] for entry in listed["prices"]} >= {"vcpu", "memory"}
    assert Decimal(next(e for e in listed["prices"] if e["resource"] == "vcpu")["price_usd"]) == Decimal("0.02290217")
    # the route: an admin of the org reads it, read-logged; a member who is no admin and an unknown org get 404
    response = bill.scene.admin.browser.get(f"/v1/orgs/{bill.org}/market-prices")
    assert response.status_code == 200, response.text
    assert response.json()["in_force"]["mac"] == price_id
    assert bill.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.org.market_prices'")[0][0] >= 1
    assert bill.scene.reader.browser.get(f"/v1/orgs/{bill.org}/market-prices").status_code == 404
    assert bill.scene.admin.browser.get(f"/v1/orgs/{new_id()}/market-prices").status_code == 404


@pytest.fixture
def run(
    bill: Bill, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Any:
    for name in [name for name in os.environ if name.startswith("AGENT_HUB_") and "TEST" not in name]:
        monkeypatch.delenv(name)
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cli, "CLOCK", [bill.hub.clock])

    def invoke(*args: str) -> tuple[int, list[Any], str]:
        code = hub_cli.main(["consumption", "price", *args])
        captured = capsys.readouterr()
        return code, [json.loads(line) for line in captured.out.splitlines()], captured.err

    return invoke


def test_the_operator_adds_and_shows_prices(run: Any, bill: Bill) -> None:
    now = bill.hub.clock()
    source = ["--provider", "Example Cloud", "--product", "Disk", "--region", "Test", "--url", "https://x.example/p"]
    code, out, err = run("add", "--resource", "disk", "--usd", "0.1", *source, "--read-on", "2026-11-21")
    assert (code, err) == (0, ""), err
    assert (out[0]["resource"], out[0]["valid_from"]) == ("disk", format_time(now))
    detail = bill.rows("SELECT detail FROM hub.audit WHERE action = 'consumption.price_added'")[0][0]
    assert detail == {
        "price_id": out[0]["price_id"],
        "resource": "disk",
        "unit": "gib_month",
        "price_usd": "0.1",
        "read_on": "2026-11-21",
        "valid_from": format_time(now),
    }
    disk = [*source, "--read-on", "2026-11-21"]
    later = format_time(now + timedelta(days=1))
    code, out, _err = run("add", "--resource", "disk", "--usd", "0.2", *disk, "--valid-from", later)
    assert (code, out[0]["valid_from"]) == (0, later)
    code, out, _err = run("show")
    assert code == 0
    mine = [entry for entry in out if entry["source"]["provider"] == "Example Cloud"]
    assert [entry["price_usd"] for entry in mine] == ["0.2", "0.1"]  # newest valid-from first
    assert {entry["resource"] for entry in out if entry["source"]["provider"] != "Example Cloud"} == {
        "vcpu",
        "memory",
        "disk",
        "egress",
        "mac",
    }  # the entries of the migration
    # refusals: no source, a past valid-from, an unreadable time
    wrong = [*source[:-2], "--url", "ftp://x", "--read-on", "2026-11-21"]
    code, out, err = run("add", "--resource", "disk", "--usd", "0.1", *wrong)
    assert (code, out) == (1, [])
    assert "url must be the https address" in err
    past = format_time(now - timedelta(days=1))
    code, _out, err = run("add", "--resource", "disk", "--usd", "0.1", *disk, "--valid-from", past)
    assert code == 1
    assert "must not lie in the past" in err
    code, _out, err = run("add", "--resource", "disk", "--usd", "0.1", *disk, "--valid-from", "soon")
    assert code == 1
    assert "--valid-from must be a time with a zone" in err


def test_configuration_and_database_errors(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_HUB_BILLING_START_CREDIT_USD", "-1")
    code, _out, err = run("show")
    assert code == cli.EXIT_USAGE
    assert "AGENT_HUB_BILLING_START_CREDIT_USD" in err
    monkeypatch.setenv("AGENT_HUB_BILLING_START_CREDIT_USD", "1")
    monkeypatch.setenv("AGENT_HUB_DATABASE", "postgresql://writer:" + "0" * 64 + "@127.0.0.1:9/hub?sslmode=disable")
    monkeypatch.setattr(cli, "CONNECT_TIMEOUT_SECONDS", 0.5)
    code, _out, err = run("show")
    assert (code, err) == (cli.EXIT_UNAVAILABLE, "agent-hub: the hub database is not reachable\n")
