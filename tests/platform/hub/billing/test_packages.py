"""U-HUB-billing (VM packages): the package form of a price list - its checks, the charge of a Lima VM as packages x
hours x the package price, the Mac at its hourly price, the size form still charged as before, the bookings of
`runtime` items without a size name and the list of 2026-12-14, which no hub puts in force (12-billing.md section 2,
owner rule of 2026-12-14)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub import vm_size
from agent_hub.billing import cli, prices
from agent_hub.config import HubConfig, parse_model_catalog
from tests.platform.hub.billing.support import Bill, package_list, price_list
from tests.platform.hub.orgs.support import new_id

HOUR_MS = 3_600_000
REPO = Path(__file__).resolve().parents[4]
PRICE = Decimal("0.072")
"""USD per package hour of `package_list` and of the list of 2026-12-14 (ADR-1085 D11)."""
PER = 72_000
"""micro-USD of one package hour."""


def _held(cpus: int | None, *, kind: str = "work", size: str | None = None, memory: int | None = None) -> prices.Held:
    return prices.Held(vm_kind=kind, size=size, cpus=cpus, memory_mib=memory)


@pytest.mark.parametrize("cpus", [1, 4, 12])
def test_a_lima_vm_costs_packages_times_hours_times_the_package_price(cpus: int) -> None:
    parsed = prices.parse(package_list())
    price = parsed.per_package_hour
    assert price == PRICE
    for hours in (1, 3):
        expected = int(Decimal(cpus) * hours * price * 1_000_000)
        assert prices.runtime_charge(parsed, _held(cpus, memory=vm_size.memory_mib(cpus)), hours * HOUR_MS) == expected
        # every kind of Lima VM is priced alike: session, work, test and CI VMs
        for kind in ("session", "ci"):
            assert prices.runtime_charge(parsed, _held(cpus, kind=kind), hours * HOUR_MS) == expected
    # 1, 4 and 12 packages for one hour: 0.072, 0.288 and 0.864 USD
    assert prices.runtime_charge(parsed, _held(cpus), HOUR_MS) == {1: 72_000, 4: 288_000, 12: 864_000}[cpus]


def test_older_items_and_the_mac_under_the_package_form() -> None:
    parsed = prices.parse(package_list())
    # a VM of an old size with more RAM than twice its cores counts its RAM in whole packages
    assert prices.held_packages(_held(4, memory=8193)) == 5
    # an item of an older runner names only its size: the capacity that size really had (xlarge: 16 cores)
    assert prices.held_packages(_held(None, size="standard")) == 4
    assert prices.held_packages(_held(None, size="large")) == 8
    assert prices.held_packages(_held(None, size="xlarge")) == 16
    assert prices.held_packages(_held(None, size="unknown")) == 16
    assert prices.held_packages(_held(None, kind="session", size="session")) == vm_size.DEFAULT_SESSION_CPUS
    # a whole Mac mini costs what a VM of 12 packages costs (`mac_packages`), whatever the item names
    assert prices.runtime_charge(parsed, _held(None, kind="mac", size="mac"), HOUR_MS) == 12 * PER
    assert prices.runtime_charge(parsed, _held(12, kind="mac"), HOUR_MS) == prices.runtime_charge(
        parsed, _held(12), HOUR_MS
    )
    assert prices.hourly_price(parsed, _held(None, size="large")) == 8 * PRICE


def test_the_size_form_is_charged_as_before() -> None:
    parsed = prices.parse(price_list())
    assert parsed.per_package_hour is None
    assert prices.runtime_charge(parsed, _held(None, kind="session", size="session"), HOUR_MS) == 360_000
    assert prices.runtime_charge(parsed, _held(None, size="large"), HOUR_MS) == 720_000
    assert prices.runtime_charge(parsed, _held(None, kind="mac", size="mac"), HOUR_MS) == 1_440_000
    # an item of a runner of the packages names no size: the smallest old size with at least its cores
    assert prices.size_of(_held(2)) == "standard"
    assert prices.size_of(_held(4)) == "standard"
    assert prices.size_of(_held(5)) == "large"
    assert prices.size_of(_held(12)) == "xlarge"
    assert prices.size_of(_held(16)) == prices.DEFAULT
    assert prices.size_of(_held(None)) == "standard"
    assert prices.runtime_charge(parsed, _held(6), HOUR_MS) == 720_000


def _runtime(**runtime: Any) -> dict[str, Any]:
    return price_list(runtime=runtime)


@pytest.mark.parametrize(
    ("document", "message"),
    [
        # both forms: a key of the package form next to the hourly prices of the size form
        (_runtime(per_package_hour=0.072, mac_packages=12, per_hour={"default": 1.44}), "both the package form"),
        (_runtime(per_package_hour=0.072, per_hour={"default": 1.44}), "both the package form"),
        (_runtime(mac_packages=12, per_hour={"mac": 1.44, "default": 1.44}), "both the package form"),
        # neither form
        (_runtime(), "neither the package form nor the size form"),
        # one key of the package form without the other
        (_runtime(per_package_hour=0.072), "runtime.mac_packages is missing"),
        (_runtime(mac_packages=12), "runtime.per_package_hour is missing"),
        # a broken package price or Mac, an unknown key, a size form without its default
        (_runtime(per_package_hour=-1, mac_packages=12), "runtime.per_package_hour must be a number from 0"),
        (_runtime(per_package_hour="x", mac_packages=12), "runtime.per_package_hour must be a number"),
        (_runtime(per_package_hour=0.072, mac_packages=0), "runtime.mac_packages must be an integer from 1"),
        (_runtime(per_package_hour=0.072, mac_packages=1001), "runtime.mac_packages must be an integer from 1"),
        (_runtime(per_package_hour=0.072, mac_packages=1.5), "runtime.mac_packages must be an integer from 1"),
        (_runtime(per_package_hour=0.072, mac_packages=True), "runtime.mac_packages must be an integer from 1"),
        (_runtime(per_package_hour=0.072, mac_packages=12, x=1), "runtime has the unknown key x"),
        # the Mac's minimum hours: only with the package form, a whole number from 0 to 744
        (_runtime(mac_minimum_hours=24, per_hour={"default": 1.44}), "both the package form"),
        (_runtime(mac_minimum_hours=24), "runtime.per_package_hour is missing"),
        (_runtime(per_package_hour=0.072, mac_packages=12, mac_minimum_hours=-1), "mac_minimum_hours must be an"),
        (_runtime(per_package_hour=0.072, mac_packages=12, mac_minimum_hours=745), "mac_minimum_hours must be an"),
        (_runtime(per_package_hour=0.072, mac_packages=12, mac_minimum_hours=1.5), "mac_minimum_hours must be an"),
        (_runtime(per_package_hour=0.072, mac_packages=12, mac_minimum_hours=True), "mac_minimum_hours must be an"),
        # keyed by class (ADR-1085 D16): only a class sold has a price, the class sold is required
        (_runtime(per_package_hour={"M5": 0.01}, mac_packages=12), "runtime.per_package_hour has the unknown key M5"),
        (_runtime(per_package_hour={}, mac_packages=12), "runtime.per_package_hour.M6 is missing"),
        (_runtime(per_package_hour={"M6": -1}, mac_packages=12), "runtime.per_package_hour.M6 must be a number"),
        (_runtime(per_hour={}), "runtime.per_hour.default is missing"),
        (_runtime(per_hour=[]), "runtime.per_hour must be an object"),
        (price_list(runtime=[]), "runtime must be an object"),
    ],
)
def test_a_list_with_both_or_neither_form_is_refused(document: dict[str, Any], message: str) -> None:
    with pytest.raises(prices.PriceListInvalid, match=message):
        prices.parse(document)


def test_the_package_price_is_keyed_by_the_class_sold() -> None:
    """ADR-1085 D16: `per_package_hour` keyed by class; a bare number is the price of M6 (a list before the classes)."""
    keyed = prices.parse(_runtime(per_package_hour={"M6": 0.072}, mac_packages=12))
    bare = prices.parse(_runtime(per_package_hour=0.072, mac_packages=12))
    assert keyed.per_package_hour == bare.per_package_hour == PRICE
    assert prices.SOLD_CLASSES == ("M6",)


def test_customer_prices_of_the_package_form() -> None:
    found = prices.customer_prices(prices.parse(package_list()))
    # the Mac hour is derived by the hub: 12 x 0.072 = 0.864 USD (ADR-1085 D11)
    assert (found["per_package_hour"], found["mac_packages"], found["mac_usd_per_hour"]) == (0.072, 12, 0.864)
    assert found["hourly"] == []
    # the size form keeps its hourly rows and names none of the package fields
    sized = prices.customer_prices(prices.parse(price_list()))
    assert not {"per_package_hour", "mac_usd_per_hour", "mac_packages"} & set(sized)
    assert {"size": "large", "usd_per_hour": 0.72} in sized["hourly"]


def test_the_list_of_2026_12_14_is_valid_and_names_no_start() -> None:
    new = json.loads((REPO / "docs/platform/billing/price-list-2026-12-14.json").read_text(encoding="utf-8"))
    old = json.loads((REPO / "docs/platform/billing/price-list-2026-11-24.json").read_text(encoding="utf-8"))
    parsed = prices.parse(new)
    # no start of its own: putting it in force is a separate order (`agent-hub billing price-list add --valid-from`)
    assert parsed.valid_from is None
    # ADR-1085 D11: a device and its electricity for a year over the package-hours of a year at 25 % utilisation,
    # divided by 0.9 for the 10 % referral and rounded up
    assert parsed.per_package_hour == PRICE
    cost = Decimal("1700.89") / (12 * 8760 * Decimal("0.25"))
    assert cost / Decimal("0.9") <= PRICE < cost / Decimal("0.9") + Decimal("0.001")
    # a whole Mac mini costs what a VM of 12 packages costs, derived, no hourly price of its own
    assert (parsed.mac_packages, parsed.per_hour, parsed.mac_minimum_hours) == (12, {}, 24)
    assert prices.runtime_charge(parsed, _held(None, kind="mac", size="mac"), HOUR_MS) == 864_000
    # the Mac's minimum: 24 hours at 0.864 USD = 20.736 USD
    assert prices.runtime_charge(parsed, _held(None, kind="mac", size="mac"), 24 * HOUR_MS) == 20_736_000
    # the origin of the price: Mac mini CHF 1299 and 613.2 kWh at CHF 0.265, at 1.1638 USD per CHF
    assert round((Decimal(1299) + Decimal("613.2") * Decimal("0.265")) * Decimal("1.1638"), 2) == Decimal("1700.89")
    # token prices and factors as in the list of 2026-11-24
    assert new["tokens"] == old["tokens"]
    assert prices.runtime_charge(parsed, _held(12), HOUR_MS) == 12 * PER


FLASH_1214 = "deepseek/deepseek-v4.1-flash-1214"
"""The model the example catalog gained through DFX access on 2026-12-31, after the list of 2026-12-22."""


def test_the_list_of_2026_12_22_lacks_no_dfx_model_of_its_day_and_prices_the_added_ones_as_the_catalog() -> None:
    """The list of 2026-12-14 with every model the example catalog (the hub's catalog of a release) offered through DFX
    access on 2026-12-22 and that list lacked - `claude-opus-5-6`, `claude-sonnet-5-6` and ten older models: the list
    lacks no DFX model the catalog had then (`cli.missing_models` finds only the model of 2026-12-31, which the list of
    that day adds), and each of the twelve added models stands at its catalog price. The models kept from 2026-12-14
    keep their prices, also where the catalog names another price; no start of its own, everything else unchanged."""
    new = json.loads((REPO / "docs/platform/billing/price-list-2026-12-22.json").read_text(encoding="utf-8"))
    before = json.loads((REPO / "docs/platform/billing/price-list-2026-12-14.json").read_text(encoding="utf-8"))
    catalog = json.loads((REPO / "contracts/model-catalog.example.json").read_text(encoding="utf-8"))
    parsed = prices.parse(new)
    assert parsed.valid_from is None
    config = cast(HubConfig, SimpleNamespace(model_catalog=parse_model_catalog(catalog)))
    assert cli.missing_models(config, parsed) == [FLASH_1214]
    added = [model for model in cli.missing_models(config, prices.parse(before)) if model != FLASH_1214]
    assert added == sorted(
        [
            "claude-opus-5-6",
            "claude-sonnet-5-6",
            "claude-fable-5-1",
            "claude-fable-5",
            "claude-opus-5",
            "claude-opus-4-8",
            "claude-opus-4-7",
            "claude-opus-4-6",
            "claude-opus-4-5",
            "claude-sonnet-5",
            "claude-sonnet-4-6",
            "claude-haiku-4-5",
        ]
    )
    assert set(parsed.models) == set(prices.parse(before).models) | set(added)
    for model in added:
        assert new["tokens"]["models"][model] == catalog["models"][model]["price_per_mtok"]
    kept = {key: value for key, value in new["tokens"]["models"].items() if key not in added}
    assert {**new["tokens"], "models": kept} == before["tokens"]
    assert {key: value for key, value in new.items() if key not in ("tokens", "note")} == {
        key: value for key, value in before.items() if key not in ("tokens", "note")
    }


def test_the_list_of_2026_12_31_lacks_no_dfx_model_and_prices_the_added_one_as_the_catalog() -> None:
    """The list of 2026-12-22 with the one model the example catalog gained through DFX access on 2026-12-31: it lacks
    no DFX model of the catalog (`cli.missing_models` finds none, so `agent-hub billing price-list add` takes it), the
    added model stands at its catalog price, every other price and everything else is as 2026-12-22, and it names no
    start of its own."""
    new = json.loads((REPO / "docs/platform/billing/price-list-2026-12-31.json").read_text(encoding="utf-8"))
    before = json.loads((REPO / "docs/platform/billing/price-list-2026-12-22.json").read_text(encoding="utf-8"))
    catalog = json.loads((REPO / "contracts/model-catalog.example.json").read_text(encoding="utf-8"))
    parsed = prices.parse(new)
    assert parsed.valid_from is None
    config = cast(HubConfig, SimpleNamespace(model_catalog=parse_model_catalog(catalog)))
    assert cli.missing_models(config, parsed) == []
    assert cli.missing_models(config, prices.parse(before)) == [FLASH_1214]
    assert new["tokens"]["models"][FLASH_1214] == catalog["models"][FLASH_1214]["price_per_mtok"]
    kept = {key: value for key, value in new["tokens"]["models"].items() if key != FLASH_1214}
    assert {**new["tokens"], "models": kept} == before["tokens"]
    assert {key: value for key, value in new.items() if key not in ("tokens", "note")} == {
        key: value for key, value in before.items() if key not in ("tokens", "note")
    }


def _scene(bill: Bill, document: dict[str, Any]) -> str:
    bill.platform()
    bill.add_prices(document)
    _task, session = bill.meter.session("platform")
    return session


@pytest.mark.parametrize("cpus", [1, 4, 12])
def test_a_runtime_item_of_the_packages_is_booked_by_its_packages(bill: Bill, cpus: int) -> None:
    session = _scene(bill, package_list())
    capacity = {"cpus": cpus, "memory_mib": vm_size.memory_mib(cpus), "disk_gib": vm_size.disk_gib(cpus)}
    body = {"vm_kind": "work", "vm_id": "wvm-0a1b2c3d", **capacity}
    assert bill.runtime(session, HOUR_MS, size=None, extra=body, valid=False) == ("ok", None)
    [(kind, amount, version, quantity)] = bill.charges()
    assert (kind, amount, version) == ("runtime", cpus * PER, 1)
    assert quantity == {"runtime_ms": HOUR_MS, "vm_kind": "work", "vm_id": "wvm-0a1b2c3d", "packages": cpus}


def test_runtime_items_of_older_runners_and_the_mac_under_the_package_form(bill: Bill) -> None:
    session = _scene(bill, package_list())
    assert bill.runtime(session, HOUR_MS, vm_kind="work", size="large") == ("ok", None)
    assert bill.runtime(session, HOUR_MS, vm_kind="mac", vm_id="mac-0a1b2c3d", size="mac") == ("ok", None)
    assert bill.runtime(session, HOUR_MS) == ("ok", None)  # a session VM of an older runner: 4 packages
    charges = bill.charges()
    assert [amount for _k, amount, _v, _q in charges] == [8 * PER, 12 * PER, 4 * PER]
    assert charges[1][3] == {"runtime_ms": HOUR_MS, "vm_kind": "mac", "vm_id": "mac-0a1b2c3d"}


def test_a_runtime_item_without_size_under_the_size_form(bill: Bill) -> None:
    session = _scene(bill, price_list())
    body = {"vm_kind": "work", "cpus": 6, "memory_mib": 12_288, "disk_gib": 100}
    assert bill.runtime(session, HOUR_MS, size=None, extra=body, valid=False) == ("ok", None)
    [(_kind, amount, _version, quantity)] = bill.charges()
    assert amount == 720_000
    assert quantity["size"] == "large"


@pytest.mark.parametrize("cpus", [1, 4, 12])
def test_a_vm_of_an_m5_device_is_never_charged(bill: Bill, cpus: int) -> None:
    """Owner decision of 2026-12-14: the M5 devices are the operator's own workspace devices, never charged; their
    usage is still recorded for the USD equivalent, and a dedicated Mac is charged as before."""
    session = _scene(bill, package_list())
    bill.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", bill.device.id)
    capacity = {"cpus": cpus, "memory_mib": vm_size.memory_mib(cpus, "M5"), "disk_gib": vm_size.disk_gib(cpus, "M5")}
    body = {"vm_kind": "work", "vm_id": "wvm-0a1b2c3d", **capacity}
    assert bill.runtime(session, HOUR_MS, size=None, extra=body, valid=False) == ("ok", None)
    assert bill.runtime(session, HOUR_MS, extra={"vm_kind": "session", "cpus": cpus}, valid=False) == ("ok", None)
    assert bill.charges() == []
    held = bill.rows("SELECT resource, quantity FROM hub.reservation_counter WHERE vm_id = 'wvm-0a1b2c3d'")
    assert {resource for resource, _quantity in held} >= {"held", "vcpu", "memory"}
    assert bill.runtime(session, HOUR_MS, vm_kind="mac", vm_id="mac-0a1b2c3d", size="mac") == ("ok", None)
    assert [amount for _k, amount, _v, _q in bill.charges()] == [12 * PER]


def test_the_stored_class_decides_the_charge_never_the_hardware_name(bill: Bill) -> None:
    """ADR-1085 D15 (Review 1): a platform device is charged unless its stored class is not sold. A device without a
    class is charged as before the classes, and a hardware name that names an M5 chip changes nothing while the stored
    class is M6 - only the operator's class counts."""
    session = _scene(bill, package_list())
    body = {"vm_kind": "session", "cpus": 4}
    m5_name = "Mac Studio M5 Ultra"
    bill.execute("UPDATE hub.device SET vm_class = NULL, name_hint = %s WHERE id = %s", m5_name, bill.device.id)
    assert bill.runtime(session, HOUR_MS, extra=body, valid=False) == ("ok", None)
    bill.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", bill.device.id)
    assert bill.runtime(session, HOUR_MS, extra=body, valid=False) == ("ok", None)
    assert [amount for _k, amount, _v, _q in bill.charges()] == [4 * PER, 4 * PER]


def _mac_request(bill: Bill, session: str, assigned: datetime) -> str:
    """A succeeded `mac.request` of the session's task, assigned (finished) at `assigned`."""
    operation = new_id()
    bill.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, finished_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'mac.request',"
        " 'succeeded', %s, %s FROM hub.session WHERE id = %s",
        operation,
        assigned,
        assigned,
        session,
    )
    return operation


@pytest.mark.parametrize(
    ("assigned_ago", "charged_ms"),
    [
        (timedelta(hours=2), 0),  # the whole hour lies within the 24 h the minimum paid
        (timedelta(hours=24, minutes=30), HOUR_MS // 2),  # half of it after them
        (timedelta(hours=25), HOUR_MS),  # all of it after them
    ],
)
def test_a_dedicated_mac_costs_its_minimum_hours_once(bill: Bill, assigned_ago: timedelta, charged_ms: int) -> None:
    """A dedicated Mac costs at least `mac_minimum_hours` (24 h at 12 packages x 0.072 = 20.736 USD): the first item of
    its assignment (a succeeded `mac.request`) books the minimum once, and only Mac time beyond those hours is charged
    on top."""
    document = package_list()
    document["runtime"]["mac_minimum_hours"] = 24
    session = _scene(bill, document)
    now = bill.hub.clock()
    request = _mac_request(bill, session, now - assigned_ago)
    mac: dict[str, Any] = {"vm_kind": "mac", "vm_id": "mac-0a1b2c3d", "size": "mac"}
    assert bill.runtime(session, HOUR_MS, **mac) == ("ok", None)
    assert bill.runtime(session, 1000, **mac) == ("ok", None)  # a later item never books the minimum again
    charges = bill.charges()
    minimum = [quantity for _k, _a, _v, quantity in charges if "mac_request" in quantity]
    assert minimum == [
        {
            "runtime_ms": 24 * HOUR_MS,
            "vm_kind": "mac",
            "vm_id": "mac-0a1b2c3d",
            "mac_minimum_hours": 24,
            "mac_request": request,
        }
    ]
    assert [amount for _k, amount, _v, quantity in charges if "mac_request" in quantity] == [20_736_000]
    rest = sum(quantity["runtime_ms"] for _k, _a, _v, quantity in charges if "mac_request" not in quantity)
    assert rest == charged_ms + (0 if assigned_ago < timedelta(hours=24) else 1000)


def test_a_price_that_begins_within_a_macs_item_leaves_its_minimum_alone(bill: Bill) -> None:
    """The minimum ends 90 s and the price doubles 30 s before the end of an item of 120 s: 60 s at the old price, 30 s
    at the new one, and the minimum once at the price of the item's begin."""
    first, second = package_list(), package_list()
    first["runtime"]["mac_minimum_hours"] = second["runtime"]["mac_minimum_hours"] = 24
    second["runtime"]["per_package_hour"] = 0.144
    session = _scene(bill, first)
    now = bill.hub.clock()
    bill.add_prices(second, now - timedelta(seconds=30), version=2)
    _mac_request(bill, session, now - timedelta(hours=24, seconds=90))
    assert bill.runtime(session, 120_000, vm_kind="mac", vm_id="mac-0a1b2c3d", size="mac") == ("ok", None)
    found = bill.rows("SELECT part, amount_micro_usd, price_version FROM hub.charge ORDER BY part")
    assert found == [(0, 14_400, 1), (1, 20_736_000, 1), (2, 14_400, 2)]


@pytest.mark.parametrize(
    ("later_minimum", "held", "charged_ms"),
    [
        (0, timedelta(hours=2), 0),  # a later list without a minimum: the 24 hours are paid, so they cover the hour
        (0, timedelta(hours=24, minutes=30), HOUR_MS // 2),
        (48, timedelta(hours=24, minutes=30), HOUR_MS // 2),  # one with a longer minimum: 24 hours were paid, not 48
        (48, timedelta(hours=25), HOUR_MS),
    ],
)
def test_a_later_list_leaves_the_minimum_an_assignment_paid(
    bill: Bill, later_minimum: int, held: timedelta, charged_ms: int
) -> None:
    first, later = package_list(), package_list()
    first["runtime"]["mac_minimum_hours"] = 24
    later["runtime"]["mac_minimum_hours"] = later_minimum
    session = _scene(bill, first)
    assigned = bill.hub.clock()
    _mac_request(bill, session, assigned)
    mac: dict[str, Any] = {"vm_kind": "mac", "vm_id": "mac-0a1b2c3d", "size": "mac"}
    bill.meter.until(assigned + timedelta(seconds=1))
    assert bill.runtime(session, 1000, **mac) == ("ok", None)
    bill.add_prices(later, bill.hub.clock(), version=2)
    bill.meter.until(assigned + held)
    assert bill.runtime(session, HOUR_MS, **mac) == ("ok", None)
    found = bill.rows(
        "SELECT price_version, quantity ? 'mac_request', (quantity->>'runtime_ms')::int, amount_micro_usd"
        " FROM hub.charge ORDER BY origin_seq, part"
    )
    minimum = (1, True, 24 * HOUR_MS, 20_736_000)
    assert found == [minimum, *([(2, False, charged_ms, charged_ms * 12 * PER // HOUR_MS)] if charged_ms else [])]


def test_a_mac_without_a_minimum_or_a_request_is_charged_by_its_hours(bill: Bill) -> None:
    session = _scene(bill, package_list())  # no mac_minimum_hours
    _mac_request(bill, session, bill.hub.clock() - timedelta(hours=2))
    assert bill.runtime(session, HOUR_MS, vm_kind="mac", vm_id="mac-0a1b2c3d", size="mac") == ("ok", None)
    assert [amount for _k, amount, _v, _q in bill.charges()] == [12 * PER]


def test_a_runtime_item_with_neither_size_nor_capacity_is_refused(bill: Bill) -> None:
    session = _scene(bill, package_list())
    assert bill.runtime(session, HOUR_MS, size=None, extra={"vm_kind": "work"}, valid=False) == (
        "rejected",
        "request_invalid",
    )
    assert bill.runtime(session, HOUR_MS, size=None, extra={"vm_kind": "work", "cpus": None}, valid=False) == (
        "rejected",
        "request_invalid",
    )
    assert bill.charges() == []
