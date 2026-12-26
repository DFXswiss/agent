"""U-HUB-billing (the market prices page by page, 03-api.md section 4.11a, contracts/changes/LISTS-BILLING.md):
`GET /v1/orgs/{org}/market-prices` with `before` or `limit` answers one page in the order of the whole list, the total
and the prices in force of the whole list; without a parameter it answers every price as before."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.consumption import prices
from tests.platform.hub.billing.support import Bill


def _get(bill: Bill, **params: str) -> dict[str, Any]:
    response = bill.scene.admin.browser.get(f"/v1/orgs/{bill.org}/market-prices", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture
def priced(bill: Bill) -> Bill:
    """The prices of the migration (one valid-from for all of them), two more of `vcpu` and one more of `disk`."""
    now = bill.hub.clock()
    source = {"provider": "Example", "product": "VM", "region": "Test", "url": "https://cloud.example/pricing"}
    with bill.hub.pool.connection() as connection, connection.transaction():
        for resource, hours in (("vcpu", 0), ("disk", 0), ("vcpu", 5)):
            entry = prices.checked(resource, "0.5", source, "2026-11-20", now + timedelta(hours=hours))
            prices.add(connection, entry, now)
    return bill


@pytest.mark.parametrize("limit", ["1", "3", "200"])
def test_the_pages_are_the_whole_list(priced: Bill, limit: str) -> None:
    whole = _get(priced)
    assert set(whole) == {"currency", "prices", "in_force"}
    rows: list[dict[str, Any]] = []
    before: dict[str, str] = {}
    while True:
        page = _get(priced, limit=limit, **before)
        # the prices in force are those of the whole list, whatever the page holds
        assert (page["currency"], page["in_force"], page["total"]) == ("USD", whole["in_force"], len(whole["prices"]))
        rows += page["prices"]
        if page["next_before"] is None:
            break
        before = {"before": page["next_before"]}
    assert rows == whole["prices"]


def test_the_price_in_force_is_the_newest_that_has_begun(priced: Bill) -> None:
    started = {entry["resource"]: entry["price_id"] for entry in _get(priced)["prices"][-2:]}
    assert set(started) == {"disk", "vcpu"}
    assert _get(priced, limit="1")["in_force"] == {"memory": None, "egress": None, "mac": None, **started}


def test_the_total_stops_at_the_bound(priced: Bill, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = len(_get(priced)["prices"])
    monkeypatch.setattr(prices, "TOTAL_MAX", whole)
    assert _get(priced, limit="1")["total"] == whole
    monkeypatch.setattr(prices, "TOTAL_MAX", whole - 2)
    assert _get(priced, limit="1")["total"] == whole - 1


@pytest.mark.parametrize(
    ("params", "pointer"),
    [({"limit": ""}, "/limit"), ({"limit": "0"}, "/limit"), ({"before": ""}, "/before"), ({"before": "x"}, "/before")],
)
def test_other_values_are_refused(bill: Bill, params: dict[str, str], pointer: str) -> None:
    response = bill.scene.admin.browser.get(
        f"/v1/orgs/{bill.org}/market-prices", params=params, extensions={"contract": False}
    )
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert response.json()["detail"]["pointers"] == [pointer]


def test_a_page_is_the_admins(bill: Bill) -> None:
    path = f"/v1/orgs/{bill.org}/market-prices"
    response = bill.scene.reader.browser.get(path, params={"limit": "10"})
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
