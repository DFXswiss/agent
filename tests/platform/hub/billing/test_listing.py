"""U-HUB-billing (short lists and pages, 12-billing.md section 6, contracts/changes/LISTS-BILLING.md):
`GET /v1/orgs/{org}/billing` with `limit` answers at most that many rows of every list beside the totals of the whole
lists, with `part` one page of one list. The figures, orders and rights are those of the whole answer, and every
request stays within 100 ms at volume (ADR-1191)."""

from __future__ import annotations

import time
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.billing import credit, listing
from agent_hub.usage.budget import utc_day
from tests.platform.hub import statement_budget
from tests.platform.hub.billing.support import Bill, price_list
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

ZERO = str(UUID(int=0))
BOUND_MS = 100.0
WGS, PEOPLE, ENTRIES = 100, 300, 12_000


def _wg(number: int) -> str:
    return str(UUID(int=(1 << 100) + number))


def _spent(bill: Bill, wg: str, user: str, day: int, tokens: int, runtime: int) -> None:
    """Consumption of `day` days ago, in both daily tables as a booking writes it."""
    at = utc_day(bill.hub.clock()) - timedelta(days=day)
    device = str(UUID(int=1))
    for kind, amount in (("tokens", tokens), ("runtime", runtime)):
        bill.execute(
            "INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
            " VALUES (%s, %s, %s, %s, %s, %s, 7)",
            *(bill.org, at, wg, device, kind, amount),
        )
        bill.execute(
            "INSERT INTO hub.charge_person_daily (org_id, day, user_id, kind, amount_micro_usd, quantity)"
            " VALUES (%s, %s, %s, %s, %s, 7)",
            *(bill.org, at, user, kind, amount),
        )


@pytest.fixture
def spent(bill: Bill) -> Bill:
    """Four days, workgroups and people, two of them with the same amount; a share without a workgroup and a person,
    and one day before the window."""
    bill.add_prices()
    for number, (day, tokens, runtime) in enumerate([(0, 100, 5), (1, 300, 0), (2, 200, 100), (3, 1, 1)], start=1):
        _spent(bill, _wg(number), _wg(number), day, tokens, runtime)
    _spent(bill, ZERO, ZERO, 4, 2, 0)
    _spent(bill, _wg(9), _wg(9), listing.DAYS, 999, 999)
    return bill


def _get(bill: Bill, **params: str) -> dict[str, Any]:
    response = bill.scene.reader.browser.get(f"/v1/orgs/{bill.org}/billing", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _credits(bill: Bill, count: int) -> None:
    for number in range(count):
        with bill.hub.pool.connection() as connection, connection.transaction():
            credit.grant(connection, bill.org, Decimal(1), f"grant {number}", bill.hub.clock())


def _pages(bill: Bill, part: str, limit: int) -> list[dict[str, Any]]:
    """Every row of a list read page by page; each page names the same total, the number of the rows."""
    rows: list[dict[str, Any]] = []
    totals: set[int] = set()
    before: dict[str, str] = {}
    while True:
        page = _get(bill, part=part, limit=str(limit), **before)
        assert set(page) == {"currency", "part", part, "next_before", "total"}
        assert (page["currency"], page["part"]) == ("USD", part)
        rows += page[part]
        totals.add(page["total"])
        if page["next_before"] is None:
            break
        assert len(page[part]) == limit
        before = {"before": page["next_before"]}
    assert totals == {len(rows)}
    return rows


def test_a_limit_shortens_every_list_and_names_its_total(spent: Bill) -> None:
    _credits(spent, 3)
    whole, short = _get(spent), _get(spent, limit="2")
    assert short["totals"] == {"credits": 4, "days": 5, "workgroups": 4, "people": 5, "token_prices": 6}
    assert short["credits"] == whole["credits"][:2]
    assert short["days"] == whole["days"][:-3:-1]
    assert short["people"] == whole["people"][:2]
    # the largest amounts, the smaller ID first when they are the same
    assert [row["wg_id"] for row in short["workgroups"]] == [_wg(2), _wg(3)]
    assert [row["total_micro_usd"] for row in short["workgroups"]] == [300, 300]
    # the figures are those of the organization, the prices those of the customer without the operator's document
    for name in ("currency", "balance_micro_usd", "exhausted", "billing_active"):
        assert short[name] == whole[name]
    customer = whole["price_list"]["customer"]
    assert short["price_list"] == {
        "version": 1,
        "valid_from": whole["price_list"]["valid_from"],
        "customer": {**customer, "tokens": customer["tokens"][:2]},
    }


def test_the_chart_keeps_every_day(spent: Bill) -> None:
    whole, short = _get(spent), _get(spent, limit="1")
    assert len(short["days"]) == 1
    assert short["series"] == {
        "days": [row["day"] for row in whole["days"]],
        "tokens_micro_usd": [row["tokens_micro_usd"] for row in whole["days"]],
        "runtime_micro_usd": [row["runtime_micro_usd"] for row in whole["days"]],
    }


def test_a_limit_without_anything_billed(bill: Bill) -> None:
    assert _get(bill, limit="10") == {
        "currency": "USD",
        "balance_micro_usd": 5_000_000,
        "exhausted": False,
        "billing_active": False,
        "price_list": None,
        "credits": [],
        "days": [],
        "workgroups": [],
        "people": [],
        "series": {"days": [], "tokens_micro_usd": [], "runtime_micro_usd": []},
        "totals": {"credits": 0, "days": 0, "workgroups": 0, "people": 0, "token_prices": 0},
    }
    for part in listing.PARTS:
        assert _get(bill, part=part) == {"currency": "USD", "part": part, part: [], "next_before": None, "total": 0}


@pytest.mark.parametrize("limit", [1, 2, 200])
def test_every_list_is_read_page_by_page(spent: Bill, limit: int) -> None:
    _credits(spent, 2)
    whole = _get(spent)
    assert _pages(spent, "credits", limit) == whole["credits"]
    assert _pages(spent, "days", limit) == whole["days"][::-1]
    assert _pages(spent, "people", limit) == whole["people"]
    assert _pages(spent, "token_prices", limit) == whole["price_list"]["customer"]["tokens"]
    workgroups = _pages(spent, "workgroups", limit)
    assert sorted(workgroups, key=lambda row: row["wg_id"]) == whole["workgroups"]
    assert [row["wg_id"] for row in workgroups] == [_wg(number) for number in (2, 3, 1, 4)]


def test_the_pages_of_the_prices_stay_in_their_price_list(spent: Bill) -> None:
    first = _get(spent, part="token_prices", limit="4")
    models = price_list()["tokens"]["models"]
    only = dict(list(models.items())[:1])
    spent.add_prices(price_list(tokens={**price_list()["tokens"], "models": only}), spent.hub.clock(), version=2)
    rest = _get(spent, part="token_prices", limit="4", before=first["next_before"])
    assert (len(rest["token_prices"]), rest["total"], rest["next_before"]) == (2, 6, None)
    assert _get(spent, part="token_prices")["total"] == 1


def test_the_totals_stop_at_the_bound(spent: Bill, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound itself is exact, every count above it is the bound + 1."""
    _credits(spent, 4)
    monkeypatch.setattr(listing, "TOTAL_MAX", 4)
    totals = _get(spent, limit="1")["totals"]
    assert (totals["credits"], totals["workgroups"], totals["people"]) == (5, 4, 5)
    monkeypatch.setattr(listing, "TOTAL_MAX", 2)
    totals = _get(spent, limit="1")["totals"]
    assert (totals["credits"], totals["workgroups"], totals["people"]) == (3, 3, 3)


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"part": ""}, "/part"),
        ({"part": "balance"}, "/part"),
        ({"limit": ""}, "/limit"),
        ({"limit": "0"}, "/limit"),
        ({"part": "days", "limit": ""}, "/limit"),
        ({"part": "days", "limit": "201"}, "/limit"),
        ({"before": ""}, "/before"),
        ({"before": "17"}, "/before"),
        ({"part": "credits", "before": ""}, "/before"),
        ({"part": "credits", "before": "x"}, "/before"),
        ({"part": "days", "before": "2026-13-01"}, "/before"),
        ({"part": "people", "before": "17"}, "/before"),
        ({"part": "token_prices", "before": "77_0"}, "/before"),
    ],
)
def test_other_values_are_refused(bill: Bill, params: dict[str, str], pointer: str) -> None:
    bill.add_prices()
    response = bill.scene.reader.browser.get(
        f"/v1/orgs/{bill.org}/billing", params=params, extensions={"contract": False}
    )
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert response.json()["detail"]["pointers"] == [pointer]


def test_a_foreign_organization_is_not_found(bill: Bill) -> None:
    for caller, org in ((bill.scene.stranger, bill.org), (bill.scene.reader, new_id())):
        for params in ({"limit": "10"}, {"part": "people"}):
            response = caller.browser.get(f"/v1/orgs/{org}/billing", params=params)
            assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@pytest.fixture
def many(bill: Bill, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Bill:
    """`WGS` workgroups and `PEOPLE` people with consumption on each of 60 days, and `ENTRIES` credit entries."""
    bill.add_prices()
    values = {"org": bill.org, "day": utc_day(bill.hub.clock()), "wgs": WGS, "people": PEOPLE, "entries": ENTRIES}
    named = "('00000000-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid"
    kinds = "unnest(array['tokens', 'runtime']) AS kind"
    with statement_budget.fixture_setup("many"):
        owner.execute(
            "INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
            f" SELECT %(org)s, %(day)s::date - d, {named}, {named}, kind, n * 1000 + d, 7"
            f" FROM generate_series(0, 59) AS d, generate_series(1, %(wgs)s::int) AS n, {kinds}",
            values,
        )
        owner.execute(
            "INSERT INTO hub.charge_person_daily (org_id, day, user_id, kind, amount_micro_usd, quantity)"
            f" SELECT %(org)s, %(day)s::date - d, {named}, kind, n * 1000 + d, 7"
            f" FROM generate_series(0, 59) AS d, generate_series(1, %(people)s::int) AS n, {kinds}",
            values,
        )
        owner.execute(
            "INSERT INTO hub.credit_entry (org_id, n, at, kind, amount_micro_usd, balance_micro_usd, reason, actor)"
            " SELECT %(org)s, n, now(), 'grant', 1, n, 'seed', 'operator'"
            " FROM generate_series(1, %(entries)s::int) AS n",
            values,
        )
    quiet(migrated_db, "hub.charge_daily", "hub.charge_person_daily", "hub.credit_entry")
    return bill


@pytest.mark.timing
def test_every_answer_at_volume_stays_within_100_ms(many: Bill) -> None:
    asked: list[dict[str, str]] = [{"limit": "10"}, *({"part": part, "limit": "200"} for part in listing.PARTS)]
    worst = {}
    for params in asked:
        spent = []
        for _ in range(10):
            started = time.perf_counter()
            answer = _get(many, **params)
            spent.append((time.perf_counter() - started) * 1000)
        worst[str(params)] = max(spent)
        if "part" not in params:
            totals = answer["totals"]
            assert (totals["credits"], totals["workgroups"], totals["people"]) == (listing.TOTAL_MAX + 1, WGS, PEOPLE)
    print(worst)
    assert max(worst.values()) <= BOUND_MS, worst
