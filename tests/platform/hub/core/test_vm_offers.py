"""U-HUB-core (public offers): `GET /v1/public/vm-offers` without sign-in - the five offers of class M6 only, the
Mac with its minimum, the estimate of the calculator and its refusals; the prices are those of the price list of
2026-12-14 while no list of packages is in force, else those of the list in force (rule E-84 point 8, rule E-58,
ADR-1085 D11 and D14, owner decision of 2026-12-14 on the device classes)."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agent_hub.billing import prices
from agent_hub.crypto.encoding import format_time
from agent_hub.offers import routes as offers
from tests.platform.hub.conftest import SWITCHED_OFF, HubHarness, switched_off
from tests.platform.hub.device.support import CAPACITY, Fleet
from tests.platform.hub.orgs.support import World

PRICE_LIST = Path(__file__).resolve().parents[4] / "docs/platform/billing/price-list-2026-12-14.json"


def _get(hub: HubHarness, *, contract: bool = True, **query: str) -> Any:
    return hub.anon.get("/v1/public/vm-offers", params=query, extensions={"contract": contract})


def _store(hub: HubHarness, version: int, document: dict[str, Any], valid_from: Any) -> None:
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (%s, %s, %s, %s)",
            (version, valid_from, json.dumps(document), hub.clock()),
        )


BUDGET = 28_672
"""The VM memory budget a Mac mini M6 reports today (28 GiB)."""


def _device(fleet: Fleet, budget: int, *, vm_class: str = "M6", online: bool = True) -> None:
    """A platform device of the class that reports `budget` MiB of VM memory, online (a live channel and a fresh
    heartbeat) or not."""
    device, _ = fleet.platform_device()
    capacity = {**CAPACITY, "vm_memory_budget_mib": budget}
    fleet.execute(
        "UPDATE hub.device SET capacity = %s, vm_class = %s WHERE id = %s", json.dumps(capacity), vm_class, device.id
    )
    seen = fleet.hub.clock() - (timedelta(seconds=0) if online else timedelta(days=1))
    fleet.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'test', %s, %s) ON CONFLICT (device_id) DO UPDATE SET connected_at = EXCLUDED.connected_at,"
        " last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL",
        device.id,
        seen,
        seen,
    )


def test_twelve_cores_state_24_gib_until_a_vm_gets_the_whole_device(hub: HubHarness) -> None:
    """ADR-1085 "What stays open": the 12-core VM does not get all the VM memory of its device yet (the runner gives it
    2 GiB per core), so the route states 24 GiB for 12 cores, whatever VM memory budget an online M6 platform device
    reports; the price stays 12 packages, the disk 180 GiB."""
    fleet = Fleet(World(hub))
    _device(fleet, BUDGET)
    _device(fleet, 8_192, vm_class="M5")
    body = _get(hub, agent_ram_gib="24", agents="2").json()
    top = body["offers"][-1]
    assert top == {"cores": 12, "memory_gib": 24, "disk_gib": 180, "price_per_hour_usd": 0.864}
    assert [offer["memory_gib"] for offer in body["offers"]] == [2, 4, 8, 16, 24]
    estimate = body["estimate"]
    assert (estimate["packages_per_agent"], estimate["memory_gib"], estimate["packages_total"]) == (12, 24, 24)
    assert estimate["cost_per_hour_usd"] == pytest.approx(24 * 0.072)
    assert offers.memory_gib(12) == 24
    assert _get(hub, contract=False, agent_ram_gib="25", agents="1").status_code == 400  # more than any offer states


def test_the_offers_are_the_five_offered_sizes_of_class_m6_only(hub: HubHarness) -> None:
    """Owner decision of 2026-12-14: only 1, 2, 4, 8 and 12 cores are offered (`sizes` of the catalogue)."""
    response = _get(hub)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["vm_class"], body["currency"], body["per_package_hour_usd"]) == ("M6", "USD", 0.072)
    assert body["offers"] == [
        {
            "cores": cores,
            "memory_gib": 2 * cores,  # 12 cores included: 24 GiB until a VM gets the whole device
            "disk_gib": 15 * cores,
            "price_per_hour_usd": float(Decimal("0.072") * cores),
        }
        for cores in (1, 2, 4, 8, 12)
    ]
    # class M5 never appears
    assert "M5" not in json.dumps(body)
    assert (body["mac_per_hour_usd"], body["mac_minimum_hours"], body["mac_minimum_charge_usd"]) == (0.864, 24, 20.736)
    # the test hub has every switch on, `mac_booking` included (rule E-86)
    assert body["mac_booking"] is True
    assert (body["vm_billing_granularity"], body["charged"], body["price_list_valid_from"]) == (
        "millisecond",
        False,
        None,
    )
    assert "estimate" not in body


@switched_off
def test_mac_booking_follows_the_hub_switch(hub: HubHarness) -> None:
    """Rule E-86 lives behind the hub switch `mac_booking` (`src/agent_hub/features.json`): while it is off the route
    says so; the figures of the Mac stay those of the price list, its minimum included, because while it is off the hub
    charges the list's minimum once per assignment (`agent_hub.billing.outbox.mac_minimum`)."""
    body = _get(hub, agent_ram_gib="8", agents="1").json()
    assert body["mac_booking"] is False
    assert (body["mac_per_hour_usd"], body["mac_minimum_hours"], body["mac_minimum_charge_usd"]) == (0.864, 24, 20.736)


@pytest.mark.parametrize("switches", [None, SWITCHED_OFF], ids=["switched-on", "switched-off"])
@pytest.mark.parametrize("hours", [0, 12])
def test_the_mac_minimum_is_the_one_the_hub_charges(hub: HubHarness, switches: object, hours: int) -> None:
    """While `mac_booking` is on, a Mac is charged the minimum of its booking, never fewer than the 24 hours of the
    macOS licence (`agent_hub.billing.mac.minimum_hours`), so the route answers 24 hours under a list of 0 or 12; while
    it is off the hub charges the list's own minimum once per assignment (`agent_hub.billing.outbox.mac_minimum`), so
    the route answers the list's figure."""
    document = json.loads(PRICE_LIST.read_text(encoding="utf-8"))
    runtime = {"per_package_hour": 0.072, "mac_packages": 12, "mac_minimum_hours": hours}
    _store(hub, 1, {**document, "runtime": runtime}, hub.clock() - timedelta(days=1))
    body = _get(hub).json()
    booking = switches is None  # the test hub's own state: every switch on
    expected = 24 if booking else hours
    assert (body["mac_booking"], body["charged"], body["mac_per_hour_usd"]) == (booking, True, 0.864)
    assert (body["mac_minimum_hours"], body["mac_minimum_charge_usd"]) == (expected, round(expected * 0.864, 6))


def test_the_prices_are_those_of_the_list_of_2026_12_14() -> None:
    parsed = prices.parse(json.loads(PRICE_LIST.read_text(encoding="utf-8")))
    assert (parsed.per_package_hour, parsed.mac_packages, parsed.mac_minimum_hours) == (
        offers.PER_PACKAGE_HOUR,
        offers.MAC_PACKAGES,
        offers.MAC_MINIMUM_HOURS,
    )
    # the origin of the price (rule E-84): a Mac mini M6 and a year of electricity over the package-hours of a year at
    # 25 % utilisation, after the 10 % referral, rounded up; the price recovers the cost
    cost = Decimal("1700.89")
    package_hours = 12 * 8760 // 4
    assert package_hours == 26_280
    assert round(cost / package_hours, 4) == Decimal("0.0647")
    assert round(cost / package_hours / Decimal("0.9"), 4) == Decimal("0.0719")
    assert package_hours * offers.PER_PACKAGE_HOUR * Decimal("0.9") == Decimal("1702.944")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (("1", "1"), (1, 1, 1, 0.072)),
        (("2", "10"), (1, 1, 10, 0.72)),
        (("3", "1"), (2, 2, 2, 0.144)),  # 3 GiB -> 2 cores
        (("6", "20"), (3, 4, 80, 5.76)),  # 3 packages are no offered size: 4
        (("10", "1"), (5, 8, 8, 0.576)),  # 10 GiB -> 8 cores
        (("20", "1"), (10, 12, 12, 0.864)),  # 20 GiB -> 12 cores
        (("24", "1000"), (12, 12, 12000, 864.0)),
    ],
)
def test_the_estimate_rounds_up_to_the_next_offered_size(
    hub: HubHarness, query: tuple[str, str], expected: tuple[int, int, int, float]
) -> None:
    """Owner decision of 2026-12-14: the estimate puts each agent into the next offered size (1, 2, 4, 8 or 12 cores)
    and says when that is more than its RAM needs. `expected`: requested packages, offered size, total, USD/hour."""
    memory, agents = query
    requested, per_agent, total, hourly = expected
    estimate = _get(hub, agent_ram_gib=memory, agents=agents).json()["estimate"]
    assert estimate == {
        "requested_packages": requested,
        "rounded_up": per_agent != requested,
        "packages_per_agent": per_agent,
        "cores": per_agent,
        "memory_gib": 2 * per_agent,
        "disk_gib": 15 * per_agent,
        "packages_total": total,
        "cost_per_hour_usd": hourly,
        "cost_per_day_usd": round(hourly * 24, 6),
        "cost_per_month_usd": round(hourly * 730, 6),
        "hours_per_month": 730,
    }
    assert 2 * requested >= int(memory) > 2 * (requested - 1)  # the smallest N with 2N GiB >= the agent's RAM


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"agent_ram_gib": "4"}, "/agents"),
        ({"agents": "4"}, "/agent_ram_gib"),
        ({"agent_ram_gib": "0", "agents": "1"}, "/agent_ram_gib"),
        ({"agent_ram_gib": "25", "agents": "1"}, "/agent_ram_gib"),
        ({"agent_ram_gib": "4", "agents": "0"}, "/agents"),
        ({"agent_ram_gib": "4", "agents": "1001"}, "/agents"),
        ({"agent_ram_gib": "four", "agents": "1"}, "/agent_ram_gib"),
        ({"agent_ram_gib": "4", "agents": "-1"}, "/agents"),
        ({"agent_ram_gib": "4", "agents": "1234567"}, "/agents"),
        ({"agent_ram_gib": "٤", "agents": "1"}, "/agent_ram_gib"),
    ],
)
def test_a_broken_estimate_is_refused(hub: HubHarness, query: dict[str, str], pointer: str) -> None:
    response = _get(hub, contract=False, **query)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [pointer]}},
    )


def test_charged_only_under_a_list_of_packages_in_force(hub: HubHarness) -> None:
    document = json.loads(PRICE_LIST.read_text(encoding="utf-8"))
    # a list of the size form in force charges VMs by size: the page still advertises the packages, not charged
    sized = {**document, "runtime": {"per_hour": {"default": 0.5}}}
    _store(hub, 1, sized, hub.clock() - timedelta(days=2))
    assert (_get(hub).json()["charged"], _get(hub).json()["price_list_valid_from"]) == (False, None)
    # a list of packages in force: its own figures, charged since its valid_from
    since = hub.clock() - timedelta(days=1)
    priced = {**document, "runtime": {"per_package_hour": 0.1, "mac_packages": 10, "mac_minimum_hours": 2}}
    _store(hub, 2, priced, since)
    body = _get(hub, agent_ram_gib="4", agents="2").json()
    assert (body["charged"], body["price_list_valid_from"]) == (True, format_time(since))
    assert (body["per_package_hour_usd"], body["offers"][-1]["price_per_hour_usd"]) == (0.1, 1.2)
    # the test hub has `mac_booking` on: a booking costs at least the 24 hours of the macOS licence, not the list's 2
    assert (body["mac_per_hour_usd"], body["mac_minimum_hours"], body["mac_minimum_charge_usd"]) == (1.0, 24, 24.0)
    assert (body["estimate"]["packages_total"], body["estimate"]["cost_per_hour_usd"]) == (4, 0.4)
