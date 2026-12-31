"""U-HUB-billing (the market prices page by page, 03-api.md section 4.11a, contracts/changes/LISTS-BILLING.md):
`GET /v1/orgs/{org}/market-prices` with `before` or `limit` answers one page in the order of the whole list, the total
and the prices in force of the whole list; without a parameter it answers every price as before. The pages stay within
the maximum at the volume of the timing test (ADR-1191)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.consumption import prices, routes
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.orders import both_orders
from tests.platform.hub.quiet import quiet

BOUND_MS = maximum.of_ms("GET /v1/orgs/{org}/market-prices")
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


def test_the_prices_come_in_both_orders(priced: Bill) -> None:
    """LISTS-VIEWS-TIMES: the oldest valid-from first with `sort=oldest`, the resources of one time by their names in
    both orders; an order alone asks for a page."""
    whole = _get(priced)["prices"]
    turned = sorted(whole, key=lambda row: (row["valid_from"], row["resource"]))
    path = f"/v1/orgs/{priced.org}/market-prices"
    assert both_orders(priced.scene.admin.browser, path, "prices", turned=turned) == whole
    page = _get(priced, sort="oldest")
    assert (page["prices"], page["next_before"], page["total"]) == (turned, None, len(whole))
    assert page["in_force"] == _get(priced)["in_force"]


def test_the_price_in_force_is_the_newest_that_has_begun(priced: Bill) -> None:
    started = {entry["resource"]: entry["price_id"] for entry in _get(priced)["prices"][-2:]}
    assert set(started) == {"disk", "vcpu"}
    assert _get(priced, limit="1")["in_force"] == {"memory": None, "egress": None, "mac": None, **started}


def _starting(bill: Bill, *entries: tuple[str, datetime]) -> list[int]:
    """Prices of these resources valid from these times; their IDs."""
    source = {"provider": "Example", "product": "VM", "region": "Test", "url": "https://cloud.example/pricing"}
    now = bill.hub.clock()
    with bill.hub.pool.connection() as connection, connection.transaction():
        return [
            prices.add(connection, prices.checked(resource, "0.5", source, "2026-11-20", at), now)
            for resource, at in entries
        ]


@pytest.mark.parametrize("params", [{}, {"limit": "1"}])
def test_two_prices_within_one_millisecond(bill: Bill, params: dict[str, str]) -> None:
    """The answers with and without a page name the same price in force: the newest that has begun to the microsecond,
    also when the answer's times, cut to milliseconds, are equal."""
    begin = bill.hub.clock().replace(microsecond=0) + timedelta(seconds=60)
    first, second, third = _starting(
        bill,
        ("vcpu", begin + timedelta(microseconds=100)),
        ("vcpu", begin + timedelta(microseconds=200)),
        ("vcpu", begin + timedelta(microseconds=900)),
    )
    for micros, expected in ((100, first), (199, first), (200, second), (500, second), (900, third)):
        with bill.hub.pool.connection() as connection:
            now = begin + timedelta(microseconds=micros)
            window = routes._window(None, params.get("limit"))
            found = routes.market_prices(connection, now) if window is None else prices.page(connection, now, window)
        assert found["in_force"]["vcpu"] == expected, micros


def test_the_pages_go_past_a_price_of_a_late_year(bill: Bill) -> None:
    """A valid-from after the year 2255 is more microseconds than canonical JSON has integers for."""
    late = datetime(2300, 1, 1, tzinfo=UTC) + timedelta(microseconds=1)
    last = datetime(9999, 6, 1, tzinfo=UTC)
    _starting(bill, ("vcpu", late), ("disk", late), ("mac", last))
    whole = _get(bill)["prices"]
    assert [(row["resource"], row["valid_from"][:4]) for row in whole[:3]] == [
        ("mac", "9999"),
        ("disk", "2300"),
        ("vcpu", "2300"),
    ]
    rows: list[dict[str, Any]] = []
    before: dict[str, str] = {}
    while True:
        page = _get(bill, limit="1", **before)
        rows += page["prices"]
        if page["next_before"] is None:
            break
        before = {"before": page["next_before"]}
    assert rows == whole
    turned = sorted(whole, key=lambda row: (row["valid_from"], row["resource"]))
    path = f"/v1/orgs/{bill.org}/market-prices"
    assert both_orders(bill.scene.admin.browser, path, "prices", turned=turned) == whole


@pytest.mark.parametrize(("statement", "way"), [(prices._PAGE, "Scan Backward"), (prices._OLDEST_PAGE, "Scan")])
def test_a_page_reads_its_rows_in_the_order_of_the_index(many: Bill, statement: str, way: str) -> None:
    """The rows of a page come from the unique index, not from a read of the whole table that is sorted after it."""
    values = {"at": None, "resource": None, "resources": list(prices.UNITS), "limit": 11, "bound": 1}
    with many.hub.pool.connection() as connection:
        lines = [row[0] for row in connection.execute(f"EXPLAIN (COSTS OFF) {statement}", values).fetchall()]
    assert not [line for line in lines if "Seq Scan" in line], lines
    assert [line for line in lines if f"Index {way} using market_price_resource_valid_from_key" in line], lines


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
        ({"before": b64u_encode(canonical({"at": "1", "id": "vcpu"}))}, "/before"),
        ({"before": b64u_encode(canonical({"at": str(10**20), "id": "vcpu"}))}, "/before"),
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
def test_every_page_of_many_prices_stays_within_the_maximum(many: Bill) -> None:
    """The first page, the page after it and the last rows, each single request held to the bound, and with it each of
    its statements. The client's contract checks run after the time."""
    first = _get(many, limit="10")
    assert (len(first["prices"]), first["total"]) == (10, prices.TOTAL_MAX + 1)
    last = prices.encode_cursor(datetime(2026, 1, 1, 1, tzinfo=UTC), "vcpu")
    pages: list[tuple[dict[str, str], int]] = [
        ({"limit": "10"}, 10),
        ({"limit": "10", "before": first["next_before"]}, 10),
        ({"limit": "200"}, 200),
        ({"limit": "200", "before": last}, 59),
    ]
    turned = _get(many, sort="oldest", limit="10")
    pages += [
        ({"sort": "oldest", "limit": "10"}, 10),
        ({"sort": "oldest", "limit": "10", "before": turned["next_before"]}, 10),
        ({"sort": "oldest", "limit": "200"}, 200),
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
