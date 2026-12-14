"""U-HUB-billing (VM packages): the package form of a price list - its checks, the charge of a Lima VM as packages x
hours x the package price, the Mac at its hourly price, the size form still charged as before, the bookings of
`runtime` items without a size name and the list of 2026-12-14, which no hub puts in force (12-billing.md section 2,
owner rule of 2026-12-14)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agent_hub import vm_size
from agent_hub.billing import prices
from tests.platform.hub.billing.support import Bill, package_list, price_list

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
    # the dedicated Mac is no package product: its hourly price
    assert prices.runtime_charge(parsed, _held(None, kind="mac", size="mac"), HOUR_MS) == 1_440_000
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
        # both forms: a package price next to a size other than the Mac
        (_runtime(per_package_hour=0.072, per_hour={"mac": 1.44, "standard": 0.36}), "both the package form"),
        (_runtime(per_package_hour=0.072, per_hour={"mac": 1.44, "default": 1.44}), "both the package form"),
        # neither form
        (_runtime(), "neither the package form nor the size form"),
        (_runtime(per_hour={}), "neither the package form nor the size form"),
        (_runtime(per_hour={"mac": 1.44}), "neither the package form nor the size form"),
        # the package form without the Mac, with a broken package price, an unknown key
        (_runtime(per_package_hour=0.09), "runtime.per_hour.mac is missing"),
        (_runtime(per_package_hour=0.09, per_hour={}), "runtime.per_hour.mac is missing"),
        (_runtime(per_package_hour=-1, per_hour={"mac": 1}), "runtime.per_package_hour must be a number from 0"),
        (_runtime(per_package_hour="x", per_hour={"mac": 1}), "runtime.per_package_hour must be a number"),
        (_runtime(per_package_hour=0.09, per_hour={"mac": 1}, per_size=1), "runtime has the unknown key per_size"),
        (price_list(runtime=[]), "runtime must be an object"),
    ],
)
def test_a_list_with_both_or_neither_form_is_refused(document: dict[str, Any], message: str) -> None:
    with pytest.raises(prices.PriceListInvalid, match=message):
        prices.parse(document)


def test_customer_prices_of_the_package_form() -> None:
    found = prices.customer_prices(prices.parse(package_list()))
    assert (found["per_package_hour"], found["mac_usd_per_hour"], found["mac_packages"]) == (0.072, 1.44, 20)
    assert found["hourly"] == []
    # a Mac hour that is no whole number of package hours names no number of packages
    odd = prices.customer_prices(prices.parse(_runtime(per_package_hour=0.07, per_hour={"mac": 1.44})))
    assert (odd["mac_usd_per_hour"], "mac_packages" in odd) == (1.44, False)
    free = prices.customer_prices(prices.parse(_runtime(per_package_hour=0, per_hour={"mac": 1.44})))
    assert (free["per_package_hour"], "mac_packages" in free) == (0.0, False)
    free_mac = prices.customer_prices(prices.parse(_runtime(per_package_hour=0.072, per_hour={"mac": 0})))
    assert "mac_packages" not in free_mac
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
    assert parsed.per_hour == {"mac": Decimal("1.44")}
    # token prices and factors as in the list of 2026-11-24, whose `default` hour the Mac keeps
    assert new["tokens"] == old["tokens"]
    assert prices.parse(old).hourly("mac") == parsed.per_hour["mac"]
    assert prices.runtime_charge(parsed, _held(12), HOUR_MS) == 12 * PER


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
    assert [amount for _k, amount, _v, _q in charges] == [8 * PER, 1_440_000, 4 * PER]
    assert charges[1][3] == {"runtime_ms": HOUR_MS, "vm_kind": "mac", "vm_id": "mac-0a1b2c3d"}


def test_a_runtime_item_without_size_under_the_size_form(bill: Bill) -> None:
    session = _scene(bill, price_list())
    body = {"vm_kind": "work", "cpus": 6, "memory_mib": 12_288, "disk_gib": 100}
    assert bill.runtime(session, HOUR_MS, size=None, extra=body, valid=False) == ("ok", None)
    [(_kind, amount, _version, quantity)] = bill.charges()
    assert amount == 720_000
    assert quantity["size"] == "large"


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
