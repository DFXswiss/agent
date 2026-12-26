"""U-HUB-billing (the market prices page by page, 03-api.md section 4.11a, contracts/changes/LISTS-BILLING.md):
`GET /v1/orgs/{org}/market-prices` with `before` or `limit` answers one page in the order of the whole list, the total
and the prices in force of the whole list; without a parameter it answers every price as before. The pages stay within
100 ms at the volume of the timing test (ADR-1191)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.consumption import prices, routes
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.events import paging
from tests.platform.hub import statement_budget
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.quiet import quiet

BOUND_MS = 100.0
ENTRIES = 12_000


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
    [
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "9" * 5000}, None),
        ({"before": ""}, "/before"),
        ({"before": "x"}, "/before"),
        ({"before": b64u_encode(b'{"at":' + b"9" * 400 + b',"id":"vcpu"}')}, "/before"),
        ({"before": b64u_encode(canonical({"at": 1, "id": "other"}))}, "/before"),
        ({"before": "A" * (routes.CURSOR_MAX + 1)}, "/before"),
        ({"before": b64u_encode(b"[" * 12_000)}, "/before"),
    ],
)
def test_other_values_are_refused(bill: Bill, params: dict[str, str], pointer: str | None) -> None:
    """The last one is nested too deep to read: its length refuses it before it is decoded."""
    response = bill.scene.admin.browser.get(
        f"/v1/orgs/{bill.org}/market-prices", params=params, extensions={"contract": False}
    )
    named: dict[str, Any] = {} if pointer is None else {"detail": {"pointers": [pointer]}}
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid", **named})


def test_a_page_is_the_admins(bill: Bill) -> None:
    path = f"/v1/orgs/{bill.org}/market-prices"
    response = bill.scene.reader.browser.get(path, params={"limit": "10"})
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@pytest.fixture
def many(bill: Bill, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Bill:
    """`ENTRIES` prices more than the platform has, one per minute from the start of 2026 on."""
    with statement_budget.fixture_setup("many"):
        owner.execute(
            "INSERT INTO hub.market_price (id, resource, unit, price_pico_usd, provider, product, region, price_page,"
            " read_on, valid_from, created_at)"
            " SELECT 1000 + n, 'vcpu', 'vcpu_hour', n, 'Example', 'VM', 'Test', 'https://cloud.example/pricing',"
            " '2026-01-01', '2026-01-01T00:00:00Z'::timestamptz + n * interval '1 minute', '2026-01-01T00:00:00Z'"
            " FROM generate_series(1, %s::int) AS n",
            (ENTRIES,),
        )
    quiet(migrated_db, "hub.market_price")
    return bill


@pytest.mark.timing
def test_every_page_of_many_prices_stays_within_100_ms(many: Bill) -> None:
    """The first page, the page after it and the last rows, each single request held to the bound, and with it each of
    its statements. The client's contract checks run after the time."""
    first = _get(many, limit="10")
    assert (len(first["prices"]), first["total"]) == (10, prices.TOTAL_MAX + 1)
    last = paging.encode_cursor(datetime(2026, 1, 1, 1, tzinfo=UTC), "vcpu")
    pages: list[tuple[dict[str, str], int]] = [
        ({"limit": "10"}, 10),
        ({"limit": "10", "before": first["next_before"]}, 10),
        ({"limit": "200"}, 200),
        ({"limit": "200", "before": last}, 59),
    ]
    worst: dict[str, float] = {}
    for params, rows in pages:
        spent = []
        for _ in range(10):
            with contracts_after():
                started = time.perf_counter()
                page = _get(many, **params)
                spent.append((time.perf_counter() - started) * 1000)
        assert len(page["prices"]) == rows
        worst[str(params)] = max(spent)
    print(worst)
    assert max(worst.values()) <= BOUND_MS, worst
