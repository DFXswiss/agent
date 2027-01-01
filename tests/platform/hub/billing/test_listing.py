"""U-HUB-billing (short lists and pages, 12-billing.md section 6, contracts/changes/LISTS-BILLING.md):
`GET /v1/orgs/{org}/billing` with `limit` answers at most that many rows of every list beside the totals of the whole
lists, with `part` one page of one list. The figures, orders and rights are those of the whole answer, and every
request of the timing test stays within the maximum at its volume (ADR-1191)."""

from __future__ import annotations

import time
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.billing import credit, listing
from agent_hub.http import maximum
from agent_hub.usage.budget import utc_day
from tests.platform.hub import statement_budget
from tests.platform.hub.billing.support import Bill, price_list
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.orders import both_orders
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.walking import refused

ZERO = str(UUID(int=0))
BOUND_MS = maximum.of_ms("GET /v1/orgs/{org}/billing")
WGS, PEOPLE, ENTRIES = 100, 300, 12_000


def _wg(number: int) -> str:
    return f"00000000-0000-7000-8000-{number:012x}"


def _spent(bill: Bill, group: str, day: int, tokens: int, runtime: int) -> None:
    """Consumption of `day` days ago, in both daily tables as a booking writes it; `group` is the workgroup in one and
    the person in the other."""
    at = utc_day(bill.hub.clock()) - timedelta(days=day)
    device = str(UUID(int=1))
    for kind, amount in (("tokens", tokens), ("runtime", runtime)):
        bill.execute(
            "INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
            " VALUES (%s, %s, %s, %s, %s, %s, 7)",
            *(bill.org, at, group, device, kind, amount),
        )
        bill.execute(
            "INSERT INTO hub.charge_person_daily (org_id, day, user_id, kind, amount_micro_usd, quantity)"
            " VALUES (%s, %s, %s, %s, %s, 7)",
            *(bill.org, at, group, kind, amount),
        )


@pytest.fixture
def spent(bill: Bill) -> Bill:
    """Four days, workgroups and people, two of them with the same amount; a share without a workgroup and a person,
    and one day before the window."""
    bill.add_prices()
    for number, (day, tokens, runtime) in enumerate([(0, 100, 5), (1, 300, 0), (2, 200, 100), (3, 1, 1)], start=1):
        _spent(bill, _wg(number), day, tokens, runtime)
    _spent(bill, ZERO, 4, 2, 0)
    _spent(bill, _wg(9), listing.DAYS, 999, 999)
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


def test_the_credits_and_the_days_come_in_both_orders(spent: Bill) -> None:
    """LISTS-VIEWS-TIMES: the two lists that stand by a time; a cursor belongs to its list."""
    _credits(spent, 2)
    whole, browser, path = _get(spent), spent.scene.reader.browser, f"/v1/orgs/{spent.org}/billing"
    days = {"part": "days"}
    assert both_orders(browser, path, "credits", beside=days, part="credits") == whole["credits"]
    assert both_orders(browser, path, "days", beside={"part": "credits"}, part="days") == whole["days"][::-1]
    page = _get(spent, part="days", sort="oldest", limit="1")
    assert (page["days"], page["total"]) == (whole["days"][:1], len(whole["days"]))


@pytest.mark.parametrize("beside", [{}, *({"part": part} for part in ("workgroups", "people", "token_prices"))])
def test_a_list_without_a_time_has_no_order_to_name(spent: Bill, beside: dict[str, str]) -> None:
    for sort in ("newest", "oldest"):
        assert refused(spent.scene.reader.browser, f"/v1/orgs/{spent.org}/billing", **beside, sort=sort) == ["/sort"]


def test_the_pages_of_the_prices_stay_in_their_price_list(spent: Bill) -> None:
    first = _get(spent, part="token_prices", limit="4")
    models = price_list()["tokens"]["models"]
    only = dict(list(models.items())[:1])
    spent.add_prices(price_list(tokens={**price_list()["tokens"], "models": only}), spent.hub.clock(), version=2)
    rest = _get(spent, part="token_prices", limit="4", before=first["next_before"])
    assert (len(rest["token_prices"]), rest["total"], rest["next_before"]) == (2, 6, None)
    assert _get(spent, part="token_prices")["total"] == 1


def _first_models(count: int) -> dict[str, Any]:
    """The test's price list with its first `count` models alone, so that the total names the list."""
    tokens = price_list()["tokens"]
    return price_list(tokens={**tokens, "models": dict(list(tokens["models"].items())[:count])})


def _of_version(bill: Bill, version: int) -> int | None:
    """The total of the token prices behind a cursor written by hand for the version; None when it is refused, which
    is the answer to an unknown version."""
    params = {"part": "token_prices", "before": f"{version}_0"}
    response = bill.scene.reader.browser.get(f"/v1/orgs/{bill.org}/billing", params=params)
    if response.status_code == 200:
        return int(response.json()["total"])
    unknown = (400, {"error": "request_invalid", "detail": {"pointers": ["/before"]}})
    assert (response.status_code, response.json()) == unknown
    return None


def test_a_price_list_that_has_not_begun_is_as_unknown(spent: Bill) -> None:
    """A version scheduled for later answers as an unknown one until it begins. The version in force before it stays
    readable."""
    models = len(price_list()["tokens"]["models"])
    spent.add_prices(_first_models(1), spent.hub.clock() + timedelta(seconds=60), version=2)
    assert [_of_version(spent, version) for version in (1, 2, 9)] == [models, None, None]
    spent.hub.clock.advance(60)
    assert [_of_version(spent, version) for version in (1, 2, 9)] == [models, 1, None]


def test_a_price_list_replaced_before_it_began_stays_as_unknown(spent: Bill) -> None:
    """Version 2 is corrected by version 3 with the same `valid_from`: 3 is in force from then on and 2 never was, also
    after a later version follows."""
    models = len(price_list()["tokens"]["models"])
    begins = spent.hub.clock() + timedelta(seconds=60)
    spent.add_prices(_first_models(1), begins, version=2)
    spent.add_prices(_first_models(2), begins, version=3)
    spent.add_prices(_first_models(3), begins + timedelta(seconds=60), version=4)
    assert [_of_version(spent, version) for version in (1, 2, 3, 4)] == [models, None, None, None]
    spent.hub.clock.advance(60)
    assert _get(spent, part="token_prices")["total"] == 2
    assert [_of_version(spent, version) for version in (1, 2, 3, 4)] == [models, None, 2, None]
    spent.hub.clock.advance(60)
    assert _get(spent, part="token_prices")["total"] == 3
    assert [_of_version(spent, version) for version in (1, 2, 3, 4)] == [models, None, 2, 3]


def test_a_price_list_overtaken_by_an_earlier_one_is_readable_once_it_is_in_force(spent: Bill) -> None:
    """Version 3 begins before version 2: each is readable from the moment the hub charges by it, not before."""
    models = len(price_list()["tokens"]["models"])
    now = spent.hub.clock()
    spent.add_prices(_first_models(1), now + timedelta(seconds=120), version=2)
    spent.add_prices(_first_models(2), now + timedelta(seconds=60), version=3)
    assert [_of_version(spent, version) for version in (1, 2, 3)] == [models, None, None]
    spent.hub.clock.advance(60)
    assert _get(spent, part="token_prices")["total"] == 2
    assert [_of_version(spent, version) for version in (1, 2, 3)] == [models, None, 2]
    spent.hub.clock.advance(60)
    assert _get(spent, part="token_prices")["total"] == 1
    assert [_of_version(spent, version) for version in (1, 2, 3)] == [models, 1, 2]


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
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "9" * 5000}, None),
        ({"part": "days", "limit": ""}, None),
        ({"part": "days", "limit": "201"}, None),
        ({"part": "days", "limit": "9" * 5000}, None),
        ({"before": ""}, "/before"),
        ({"before": "17"}, "/before"),
        ({"part": "credits", "before": ""}, "/before"),
        ({"part": "credits", "before": "x"}, "/before"),
        ({"part": "days", "before": "2026-13-01"}, "/before"),
        ({"part": "people", "before": "17"}, "/before"),
        ({"part": "token_prices", "before": "77_0"}, "/before"),
        ({"part": "credits", "before": "9" * 400}, "/before"),
        ({"part": "people", "before": f"{'9' * 400}_{ZERO}"}, "/before"),
        ({"part": "token_prices", "before": f"{'9' * 400}_0"}, "/before"),
    ],
)
def test_other_values_are_refused(bill: Bill, params: dict[str, str], pointer: str | None) -> None:
    """A `limit` out of bounds is refused without a pointer, as everywhere (`events.routes.parse_count`)."""
    bill.add_prices()
    response = bill.scene.reader.browser.get(
        f"/v1/orgs/{bill.org}/billing", params=params, extensions={"contract": False}
    )
    named: dict[str, Any] = {} if pointer is None else {"detail": {"pointers": [pointer]}}
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid", **named})


def test_a_foreign_organization_is_not_found(bill: Bill) -> None:
    for caller, org in ((bill.scene.stranger, bill.org), (bill.scene.reader, new_id())):
        for params in ({"limit": "10"}, {"part": "people"}):
            response = caller.browser.get(f"/v1/orgs/{org}/billing", params=params)
            assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@pytest.fixture
def many(bill: Bill, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Bill:
    """`WGS` workgroups and `PEOPLE` people with consumption on each of 60 days, and `ENTRIES` credit entries, each of
    them a referral credit that booked the earnings of one invitation."""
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
            " SELECT %(org)s, n, now(), 'referral', 1, n, 'seed', 'hub'"
            " FROM generate_series(1, %(entries)s::int) AS n",
            values,
        )
        owner.execute(
            "INSERT INTO hub.referral_earning (org_id, invite_id, day, earning_micro_usd, sources, booked_entry_n,"
            " booked_at, updated_at)"
            " SELECT %(org)s, lpad(n::text, 21, 'a') || 'A', %(day)s::date - 1, 1, 1, n, now(), now()"
            " FROM generate_series(1, %(entries)s::int) AS n",
            values,
        )
    quiet(migrated_db, "hub.charge_daily", "hub.charge_person_daily", "hub.credit_entry", "hub.referral_earning")
    return bill


def _slowest(bill: Bill, **params: str) -> tuple[float, dict[str, Any]]:
    """The slowest of ten requests in ms, and the answer; the client's contract checks run after the time."""
    spent = []
    for _ in range(10):
        with contracts_after():
            started = time.perf_counter()
            answer = _get(bill, **params)
            spent.append((time.perf_counter() - started) * 1000)
    return max(spent), answer


@pytest.mark.timing
def test_every_kind_of_answer_at_volume_stays_within_the_maximum(many: Bill) -> None:
    """The short answer, and of each list the first page of 10 rows, the page after it and the first page of 200 rows;
    of the credits also the last rows, which lie behind all others. Each single request is held to the bound, and with
    it each of its statements."""
    worst: dict[str, float] = {}
    worst["short"], answer = _slowest(many, limit="10")
    totals = answer["totals"]
    assert (totals["credits"], totals["workgroups"], totals["people"]) == (listing.TOTAL_MAX + 1, WGS, PEOPLE)
    assert all("referral" in entry for entry in answer["credits"])
    for part in listing.PARTS:
        first = "2" if part == "token_prices" else "10"
        worst[f"{part}, first page"], page = _slowest(many, part=part, limit=first)
        worst[f"{part}, next page"], after = _slowest(many, part=part, limit=first, before=page["next_before"])
        assert len(page[part]) == int(first)
        assert after[part]
        worst[f"{part}, 200 rows"], page = _slowest(many, part=part, limit="200")
        assert page[part]
    worst["credits, last rows"], page = _slowest(many, part="credits", limit="200", before="101")
    assert (len(page["credits"]), page["next_before"]) == (100, None)
    for part in listing.TIMED:
        turned = {"part": part, "sort": "oldest"}
        worst[f"{part}, oldest first"], page = _slowest(many, **turned, limit="10")
        worst[f"{part}, oldest, next page"], after = _slowest(many, **turned, limit="10", before=page["next_before"])
        assert (len(page[part]), len(after[part])) == (10, 10)
        worst[f"{part}, oldest, 200 rows"], page = _slowest(many, **turned, limit="200")
        assert page[part]
    print(worst)
    assert max(worst.values()) <= BOUND_MS, worst
