"""U-HUB-core (public offers): `GET /v1/public/vm-offers` without sign-in - the twelve offers of class M6 only, the
Mac, the estimate of the calculator and its refusals; the prices are those of the price list of 2026-12-14 (rule E-83
point 8, ADR-1085 D11 and D14, owner decision of 2026-12-14 on the device classes)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agent_hub.billing import prices
from agent_hub.offers import routes as offers
from tests.platform.hub.conftest import HubHarness

PRICE_LIST = Path(__file__).resolve().parents[4] / "docs/platform/billing/price-list-2026-12-14.json"


def _get(hub: HubHarness, *, contract: bool = True, **query: str) -> Any:
    return hub.anon.get("/v1/public/vm-offers", params=query, extensions={"contract": contract})


def test_the_offers_are_the_twelve_sizes_of_class_m6_only(hub: HubHarness) -> None:
    response = _get(hub)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["vm_class"], body["currency"], body["per_package_hour"]) == ("M6", "USD", 0.072)
    assert body["offers"] == [
        {"cpus": cpus, "memory_mib": 2048 * cpus, "disk_gib": 15 * cpus, "usd_per_hour": float(Decimal("0.072") * cpus)}
        for cpus in range(1, 13)
    ]
    # class M5 never appears: no 6 GiB per core
    assert all(item["memory_mib"] == 2048 * item["cpus"] for item in body["offers"])
    assert "M5" not in json.dumps(body)
    assert body["mac"] == {"packages": 12, "usd_per_hour": 0.864}
    assert (body["billed_per"], body["billing_active"], "estimate" in body) == ("millisecond", False, False)


def test_the_prices_are_those_of_the_list_of_2026_12_14() -> None:
    parsed = prices.parse(json.loads(PRICE_LIST.read_text(encoding="utf-8")))
    assert (parsed.per_package_hour, parsed.mac_packages) == (offers.PER_PACKAGE_HOUR, offers.MAC_PACKAGES)


@pytest.mark.parametrize(
    ("query", "per_agent", "packages", "hourly"),
    [
        (("1", "1"), 1, 1, 0.072),
        (("2", "10"), 1, 10, 0.72),
        (("6", "20"), 3, 60, 4.32),
        (("24", "100"), 12, 1200, 86.4),
    ],
)
def test_the_estimate_of_the_calculator(
    hub: HubHarness, query: tuple[str, str], per_agent: int, packages: int, hourly: float
) -> None:
    memory, agents = query
    estimate = _get(hub, agent_memory_gib=memory, agents=agents).json()["estimate"]
    assert estimate == {
        "agent_memory_gib": int(memory),
        "agents": int(agents),
        "cpus_per_agent": per_agent,
        "packages": packages,
        "usd_per_hour": hourly,
        "usd_per_month": round(hourly * 730, 6),
        "hours_per_month": 730,
    }


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"agent_memory_gib": "4"}, "/agents"),
        ({"agents": "4"}, "/agent_memory_gib"),
        ({"agent_memory_gib": "0", "agents": "1"}, "/agent_memory_gib"),
        ({"agent_memory_gib": "25", "agents": "1"}, "/agent_memory_gib"),
        ({"agent_memory_gib": "4", "agents": "10001"}, "/agents"),
        ({"agent_memory_gib": "four", "agents": "1"}, "/agent_memory_gib"),
        ({"agent_memory_gib": "4", "agents": "-1"}, "/agents"),
        ({"agent_memory_gib": "4", "agents": "1234567"}, "/agents"),
        ({"agent_memory_gib": "٤", "agents": "1"}, "/agent_memory_gib"),
    ],
)
def test_a_broken_estimate_is_refused(hub: HubHarness, query: dict[str, str], pointer: str) -> None:
    response = _get(hub, contract=False, **query)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [pointer]}},
    )


def test_the_answer_says_whether_billing_is_active(hub: HubHarness) -> None:
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
            (hub.clock(), json.dumps(json.loads(PRICE_LIST.read_text(encoding="utf-8"))), hub.clock()),
        )
    assert _get(hub).json()["billing_active"] is True
